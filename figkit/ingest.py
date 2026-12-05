"""Input inventory, sentence-ID evidence unit extraction, target-figure stratified retrieval (DF1),
and runtime tool/font probing (W2 / T13, AC2, D6, D12).

Pure Python standard library core with runtime-probed optional tools:
  PyMuPDF (fitz), pdftotext, pypdf, tesseract/pytesseract, fc-list, playwright, matplotlib, PIL.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .contract import CaseContract, load_case_contract, write_result_json
from .ledger import write_starter

_ABBREVS = ("Fig.", "Figs.", "Supp.", "Ref.", "Refs.", "e.g.", "i.e.", "et al.", "vs.", "adj.", "ca.", "No.", "Vol.")

_STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "not", "into", "over", "each",
    "scale", "panel", "layer", "layers", "exact", "values", "table", "figure", "data",
    "plot", "bar", "chart", "group", "container", "target", "element", "elements",
    "source", "preserving", "edit", "edits", "label", "labels", "highlight", "rename",
    "specify", "clarify", "verify", "single", "cell", "update", "change", "per", "under",
    "all", "only", "new", "old", "svg", "pdf", "png", "using", "based", "between",
    "show", "shows", "shown", "draw", "include", "required", "schematic", "diagram",
}

_REL_CUES = (
    "activat", "inhibit", "suppress", "repress", "silenc", "phosphorylat", "demethylat",
    "bind", "interact", "promot", "enhanc", "reduc", "decreas", "increas", "aggravat",
    "abolish", "knockout", "knockdown", "deletion", "deficienc", "transfer", "captur",
    "coupl", "extract", "collect", "serial", "flow-through", "concatenat", "diges",
    "enrich", "label", "may ", "might ", "suggest", "block", "negative regulator",
    "stimulat", "loss of", "leads to", "produced on", "induc", "trigger", "modulat",
    "激活", "抑制", "结合", "磷酸化", "促进", "降低", "敲除", "敲低", "缺失", "可能", "提示",
)

_PERTURB_CUES = (
    "knockout", "knockdown", "deletion", "deficienc", "loss of", "inhibitor", "agonist",
    "overexpress", "mutant", "aggravat", "abolish", "rescue", "deplet", "shrna", "sirna",
    "敲除", "敲低", "缺失", "过表达", "突变",
)


@dataclass
class EvidenceUnit:
    id: str
    source_file: str
    kind: str  # "pdf", "text", "table", "workorder", "svg", "task"
    locator: str
    text: str
    page: int = 0
    is_caption: bool = False
    fig_ref: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_file": self.source_file,
            "kind": self.kind,
            "locator": self.locator,
            "text": self.text,
            "page": self.page,
            "is_caption": self.is_caption,
            "fig_ref": self.fig_ref,
        }


@dataclass
class ScanResult:
    contract: CaseContract
    inventory: dict[str, list[str]]
    units: list[EvidenceUnit]
    ranked_units: list[EvidenceUnit]
    tools: dict[str, Any]
    missing_material: list[dict[str, Any]]
    brief_path: Path
    units_path: Path
    tools_path: Path
    starter_path: Path
    result_path: Path
    elapsed_s: float
    case_mode: str = "schematic_generate"
    table_metas: list[dict[str, Any]] = field(default_factory=list)
    svg_inventory_path: Optional[Path] = None
    patch_starter_path: Optional[Path] = None


# ---------------------------------------------------------------------------
# Text cleaning and sentence splitting
# ---------------------------------------------------------------------------

def clean_extracted_text(raw: str) -> str:
    t = (
        raw.replace("\u00ad", "")
        .replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\ufb00", "ff")
        .replace("\ufb03", "ffi")
        .replace("\ufb04", "ffl")
        .replace("\u00a0", " ")
        .replace("\u2009", " ")
        .replace("\u2002", " ")
        .replace("\u2003", " ")
    )
    t = re.sub(r"([A-Za-z])-\r?\n([a-z])", r"\1\2", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def split_sentences(text: str) -> list[str]:
    cleaned = clean_extracted_text(text)
    if not cleaned:
        return []
    masked = cleaned
    for ab in _ABBREVS:
        masked = masked.replace(ab, ab.replace(".", "<D>"))
    # Protect decimal points (e.g. "0.5 M", "31.93 W m-2", "1.2e-5") so citation-digit regex never eats decimals
    masked = re.sub(r"(?<=\d)\.(?=\d)", "<D>", masked)
    # Handle Nature/Springer superscript citation digits AND Chinese full-width sentence punctuation (no space after 。！？)
    parts = re.split(
        r"(?:(?<=[.!?])(?:\d+(?:[–,\-]\d+)*)?\s+(?=[A-Z0-9(\u4e00-\u9fff])|(?<=[。！？])\s*)",
        masked,
    )
    # Re-attach standalone caption headers (e.g. "Figure 1.", "Fig. 3a.", "Figs. 1-2.", "Supp. Fig. 1.", "图 1.")
    # plus chained single-letter subpanel markers ("A.") to their following title/body sentence.
    _cap_hdr_only_re = re.compile(
        r"^(?:(?:(?:extended\s+data|supplementary|supp\.?)\s+)?(?:figs?(?:ure)?\.?|scheme)\s*s?\d+(?:\s*[–\-]\s*s?\d+)?(?:[a-z](?:\s*[,–\-]\s*[a-z])*)?|(?:补充|附)?图\s*s?\d+(?:[a-z](?:\s*[,–\-]\s*[a-z])*)?)\.$",
        re.IGNORECASE,
    )
    _subpanel_tok_re = re.compile(r"^[A-Za-z]\.$")
    merged_parts: list[str] = []
    i_p = 0
    while i_p < len(parts):
        cur_p = parts[i_p].replace("<D>", ".").strip()
        if _cap_hdr_only_re.match(cur_p) and (i_p + 1) < len(parts):
            i_p += 1
            acc = cur_p
            while i_p < len(parts):
                nxt_p = parts[i_p].replace("<D>", ".").strip()
                acc = f"{acc} {nxt_p}".strip()
                i_p += 1
                if not _subpanel_tok_re.match(nxt_p):
                    break
            merged_parts.append(acc)
            continue
        merged_parts.append(cur_p)
        i_p += 1
    out: list[str] = []
    for ps in merged_parts:
        min_len = 5 if re.search(r"[\u4e00-\u9fff]", ps) else 12
        if len(ps) >= min_len:
            out.append(ps)
    if not out and len(cleaned) >= 4:
        out = [cleaned]
    return out


# ---------------------------------------------------------------------------
# Tool & font probing
# ---------------------------------------------------------------------------

def _run_cmd_version(cmd: list[str], timeout: float = 5.0) -> Optional[str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return out.splitlines()[0][:120] if out else f"exit={proc.returncode}"
    except Exception:
        return None


def probe_environment() -> dict[str, Any]:
    """Probe Python modules, CLI tools, and installed fonts with short timeouts."""
    py_mods: dict[str, Any] = {}
    for mod in ("fitz", "pypdf", "matplotlib", "PIL", "playwright", "pytesseract", "cairosvg"):
        spec = importlib.util.find_spec(mod)
        if spec is not None:
            ver = "installed"
            try:
                m = __import__(mod)
                ver = str(getattr(m, "__version__", getattr(m, "VersionBind", "installed")))
            except Exception:
                ver = "import_error"
            py_mods[mod] = {"available": ver != "import_error", "version": ver}
        else:
            py_mods[mod] = {"available": False, "version": None}

    cli_bins: dict[str, Any] = {}
    for name, ver_flag in (
        ("pdftotext", "-v"),
        ("pdffonts", "-v"),
        ("pdftoppm", "-v"),
        ("tesseract", "--version"),
        ("chromium", "--version"),
        ("chromium-browser", "--version"),
        ("google-chrome", "--version"),
        ("fc-list", "--version"),
        ("fc-match", "--version"),
        ("magick", "-version"),
    ):
        found = shutil.which(name)
        if found:
            cli_bins[name] = {"available": True, "path": found, "version": _run_cmd_version([found, ver_flag])}
        else:
            cli_bins[name] = {"available": False, "path": None, "version": None}

    fonts: list[str] = []
    if cli_bins["fc-list"]["available"]:
        try:
            proc = subprocess.run(
                [cli_bins["fc-list"]["path"], ":", "family"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6.0,
                check=False,
            )
            seen = set()
            for ln in proc.stdout.splitlines():
                for fam in ln.split(","):
                    f = fam.strip()
                    if f and f not in seen:
                        seen.add(f)
                        fonts.append(f)
            fonts.sort()
        except Exception:
            pass
    elif py_mods["matplotlib"]["available"]:
        try:
            from matplotlib import font_manager  # type: ignore

            fonts = sorted({f.name for f in font_manager.fontManager.ttflist if f.name})
        except Exception:
            pass

    fonts_lower = sorted({f.lower() for f in fonts})
    cjk_markers = ("noto sans cjk", "noto serif cjk", "wenquanyi", "source han", "simhei", "microsoft yahei", "pingfang", "droid sans fallback", "cjk")
    return {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "python_modules": py_mods,
        "cli_tools": cli_bins,
        "fonts_count": len(fonts),
        "has_arial": any(f == "arial" for f in fonts_lower),
        "has_helvetica": any("helvetica" in f for f in fonts_lower),
        "has_dejavu_sans": any("dejavu sans" in f for f in fonts_lower),
        "has_liberation_sans": any("liberation sans" in f for f in fonts_lower),
        "has_cjk_font": any(any(m in f for m in cjk_markers) for f in fonts_lower),
        "fonts_all_lower": fonts_lower,
        "fonts_sample": fonts[:25],
    }


# ---------------------------------------------------------------------------
# Source extractors (PDF, text/HTML, CSV/TSV, JSON workorder, SVG)
# ---------------------------------------------------------------------------

_SUBSCRIPT_NUM_RE = re.compile(r"^[1-9]\d?$")
_CHEM_TRAIL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9()+\-−]{0,12}$")


def _extract_pymupdf_page_text(page: Any) -> str:
    """Extract PyMuPDF page text with span-geometry chemical subscript joining and triggered 2-column reading order.

    Preserves native block order on well-ordered PDFs (0 sentence-ID drift) while repairing genuinely
    row-interleaved 2-column PDFs and line-broken subscripts (e.g. CO\\n2 -> CO2, H\\n2\\nO -> H2O).
    """
    try:
        _fitz_mod = sys.modules.get("fitz")
        _dict_flags = getattr(_fitz_mod, "TEXTFLAGS_TEXT", 195) if _fitz_mod is not None else 195
        try:
            pdict = page.get_text("dict", flags=_dict_flags)
        except TypeError:
            pdict = page.get_text("dict")
        pw = float(pdict.get("width") or (page.rect.width if page.rect else 0.0))
    except Exception:
        return page.get_text("text") or ""

    raw_blocks = pdict.get("blocks") or []
    t_blocks: list[tuple[float, float, float, float, str]] = []

    for blk in raw_blocks:
        if blk.get("type") != 0:
            continue
        bb = blk.get("bbox") or (0.0, 0.0, 0.0, 0.0)
        lines_out: list[str] = []
        # Flatten spans per line while recording bbox/size to join lowered lone subscript digits cleanly
        line_items: list[tuple[str, float, float, float, float, float, float]] = []
        for ln in blk.get("lines") or []:
            spans = [sp for sp in (ln.get("spans") or []) if str(sp.get("text") or "")]
            if not spans:
                continue
            buf = ""
            prev_sp: Optional[dict[str, Any]] = None
            for sp in spans:
                stxt = str(sp.get("text") or "")
                s_sz = float(sp.get("size") or 0.0)
                s_bb = sp.get("bbox") or (0.0, 0.0, 0.0, 0.0)
                if prev_sp is not None:
                    p_sz = float(prev_sp.get("size") or 0.0)
                    p_bb = prev_sp.get("bbox") or (0.0, 0.0, 0.0, 0.0)
                    st_strip = stxt.strip()
                    is_sub_num = (
                        bool(_SUBSCRIPT_NUM_RE.match(st_strip))
                        and p_sz > 0.0
                        and s_sz < p_sz * 0.92
                        and abs(float(s_bb[0]) - float(p_bb[2])) <= 6.0
                        and (float(p_bb[1]) - 2.0) <= float(s_bb[1]) <= (float(p_bb[3]) + 4.0)
                        and bool(buf)
                        and buf[-1] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz)"
                    )
                    if is_sub_num:
                        buf = buf.rstrip() + st_strip + (" " if stxt != stxt.rstrip() else "")
                        prev_sp = sp
                        continue
                buf += stxt
                prev_sp = sp
            lbb = ln.get("bbox") or (0.0, 0.0, 0.0, 0.0)
            sz_max = max((float(sp.get("size") or 0.0) for sp in spans), default=0.0)
            sz_min = min((float(sp.get("size") or 0.0) for sp in spans if str(sp.get("text") or "").strip()), default=sz_max)
            line_items.append((buf, float(lbb[0]), float(lbb[1]), float(lbb[2]), float(lbb[3]), sz_max, sz_min))

        # Join cross-line chemical/gene subscripts when PyMuPDF placed the lone subscript digit on its own line
        i_l = 0
        while i_l < len(line_items):
            ltxt, lx0, ly0, lx1, ly1, lsz_max, _ = line_items[i_l]
            cur_txt = ltxt
            cur_x1, cur_y0, cur_y1, cur_sz = lx1, ly0, ly1, lsz_max
            while (i_l + 1) < len(line_items):
                ntxt, nx0, ny0, nx1, ny1, nsz_max, _ = line_items[i_l + 1]
                ns = ntxt.strip()
                if (
                    _SUBSCRIPT_NUM_RE.match(ns)
                    and cur_sz > 0.0
                    and nsz_max < cur_sz * 0.92
                    and abs(nx0 - cur_x1) <= 6.0
                    and (cur_y0 - 2.0) <= ny0 <= (cur_y1 + 4.0)
                    and cur_txt.rstrip()
                    and cur_txt.rstrip()[-1] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz)"
                ):
                    cur_txt = cur_txt.rstrip() + ns
                    cur_x1 = nx1
                    i_l += 1
                    # Also re-attach immediate trailing element/ion span on the next line (e.g. H2 + O -> H2O)
                    if (i_l + 1) < len(line_items):
                        ttxt, tx0, ty0, tx1, ty1, tsz_max, _ = line_items[i_l + 1]
                        ts = ttxt.strip()
                        if (
                            ts
                            and ts[0] in "ABCDEFGHIJKLMNOPQRSTUVWXYZ()+-−"
                            and _CHEM_TRAIL_RE.match(ts)
                            and abs(tx0 - cur_x1) <= 2.2
                            and abs(ty0 - cur_y0) <= max(4.0, 0.45 * cur_sz)
                        ):
                            cur_txt = cur_txt + ts
                            cur_x1 = tx1
                            i_l += 1
                    continue
                break
            lines_out.append(cur_txt)
            i_l += 1

        btxt = "\n".join(lines_out).strip()
        if btxt:
            t_blocks.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]), btxt))

    if not t_blocks:
        return page.get_text("text") or ""

    # Trigger spanning-zone L->R column reorder ONLY when genuine row-interleaving is detected
    def _col_side(b: tuple[float, float, float, float, str]) -> int:
        if pw <= 100.0:
            return 0
        x0, _, x1, _, txt = b
        w = x1 - x0
        if len(txt) < 40 or w < 0.22 * pw or w > 0.56 * pw:
            return 0
        if x1 <= 0.56 * pw:
            return -1
        if x0 >= 0.44 * pw:
            return 1
        return 0

    sides = [_col_side(b) for b in t_blocks]
    n_left = sum(1 for s in sides if s == -1)
    n_right = sum(1 for s in sides if s == 1)
    switches = 0
    prev_side = 0
    prev_y = 0.0
    for b, sd in zip(t_blocks, sides):
        if sd == 0:
            continue
        if prev_side and sd != prev_side and abs(b[1] - prev_y) <= 24.0:
            switches += 1
        prev_side = sd
        prev_y = b[1]

    if n_left >= 3 and n_right >= 3 and switches >= 3:
        # Partition into spanning-block zones and order Left column then Right column within each zone
        ordered: list[tuple[float, float, float, float, str]] = []
        zone: list[tuple[float, float, float, float, str]] = []
        mid_x = 0.50 * pw
        for b in sorted(t_blocks, key=lambda r: (round(r[1], 1), round(r[0], 1))):
            is_span = (b[2] - b[0]) > 0.58 * pw or (b[0] < 0.42 * pw and b[2] > 0.58 * pw)
            if is_span:
                if zone:
                    left_z = sorted([z for z in zone if ((z[0] + z[2]) * 0.5) < mid_x], key=lambda r: (r[1], r[0]))
                    right_z = sorted([z for z in zone if ((z[0] + z[2]) * 0.5) >= mid_x], key=lambda r: (r[1], r[0]))
                    ordered.extend(left_z)
                    ordered.extend(right_z)
                    zone = []
                ordered.append(b)
            else:
                zone.append(b)
        if zone:
            left_z = sorted([z for z in zone if ((z[0] + z[2]) * 0.5) < mid_x], key=lambda r: (r[1], r[0]))
            right_z = sorted([z for z in zone if ((z[0] + z[2]) * 0.5) >= mid_x], key=lambda r: (r[1], r[0]))
            ordered.extend(left_z)
            ordered.extend(right_z)
        return "\n".join(b[4] for b in ordered)

    return "\n".join(b[4] for b in t_blocks)


def _extract_pdf_pages(pdf_path: Path, tools: dict[str, Any]) -> tuple[list[tuple[int, str]], str, list[int]]:
    """Return ([(page_no, text), ...], extractor_name, unread_pages)."""
    pages: list[tuple[int, str]] = []
    extractor = "none"
    unread: list[int] = []

    if tools["python_modules"]["fitz"]["available"]:
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(pdf_path))
            for idx, page in enumerate(doc, 1):
                pages.append((idx, _extract_pymupdf_page_text(page)))
            doc.close()
            extractor = "pymupdf"
        except Exception:
            pages = []

    if not pages and tools["cli_tools"]["pdftotext"]["available"]:
        try:
            proc = subprocess.run(
                [tools["cli_tools"]["pdftotext"]["path"], str(pdf_path), "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                raw_pages = proc.stdout.split("\f")
                pages = [(i + 1, p) for i, p in enumerate(raw_pages) if p.strip() or i < len(raw_pages) - 1]
                extractor = "pdftotext"
        except Exception:
            pages = []

    if not pages and tools["python_modules"]["pypdf"]["available"]:
        try:
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(str(pdf_path))
            for idx, page in enumerate(reader.pages, 1):
                pages.append((idx, page.extract_text() or ""))
            extractor = "pypdf"
        except Exception:
            pages = []

    # OCR fallback for scanned / low-text pages when tesseract + (fitz OR pdftoppm) exist
    has_fitz = bool(tools["python_modules"]["fitz"]["available"])
    pdftoppm_info = tools["cli_tools"].get("pdftoppm") or {}
    has_pdftoppm = bool(pdftoppm_info.get("available"))
    tess_info = tools["cli_tools"].get("tesseract") or {}
    ocr_ok = bool(tess_info.get("available")) and (has_fitz or has_pdftoppm)
    fixed_pages: list[tuple[int, str]] = []
    ocr_attempted = 0
    max_ocr_pages = 8
    for pno, txt in pages:
        if len(txt.strip()) < 20:
            if ocr_ok and ocr_attempted < max_ocr_pages:
                ocr_attempted += 1
                ocr_txt = _ocr_pdf_page(
                    pdf_path,
                    pno,
                    str(tess_info.get("path") or "tesseract"),
                    pdftoppm_bin=str(pdftoppm_info.get("path") or "") if has_pdftoppm else None,
                    use_fitz=has_fitz,
                )
                if ocr_txt.strip():
                    fixed_pages.append((pno, ocr_txt))
                    continue
            unread.append(pno)
        fixed_pages.append((pno, txt))
    return fixed_pages, extractor, unread


def _ocr_pdf_page(
    pdf_path: Path,
    page_no: int,
    tesseract_bin: str,
    pdftoppm_bin: Optional[str] = None,
    use_fitz: bool = True,
) -> str:
    try:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            img_p: Optional[Path] = None
            if use_fitz:
                try:
                    import fitz  # type: ignore

                    doc = fitz.open(str(pdf_path))
                    page = doc[page_no - 1]
                    pix = page.get_pixmap(dpi=200, alpha=False)
                    cand = Path(td) / "page.png"
                    pix.save(str(cand))
                    doc.close()
                    if cand.is_file() and cand.stat().st_size > 0:
                        img_p = cand
                except Exception:
                    img_p = None

            if img_p is None and pdftoppm_bin:
                prefix = Path(td) / "page"
                p_ren = subprocess.run(
                    [pdftoppm_bin, "-png", "-r", "200", "-f", str(page_no), "-l", str(page_no), str(pdf_path), str(prefix)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20.0,
                    check=False,
                )
                if p_ren.returncode == 0:
                    pngs = sorted(Path(td).glob("page*.png"))
                    if pngs:
                        img_p = pngs[0]

            if img_p is None:
                return ""

            proc = subprocess.run(
                [tesseract_bin, str(img_p), "stdout"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20.0,
                check=False,
            )
            return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


_FIG_REF_RE = re.compile(
    r"(?:\b(?:(?:Extended\s+Data|Supplementary)\s+)?(?:Figs?\.?|Figure|Scheme)\s*S?\d+[a-z]?\b"
    r"|(?:补充|附)?图\s*S?\d+[a-z]?)",
    re.IGNORECASE,
)

_CAPTION_RE = re.compile(
    r"(?:^\s*(?:(?:Extended\s+Data|Supplementary)\s+)?(?:Figs?\.?|Figure|Scheme)\s*S?\d+[a-z]?\s*(?:[\|:.\u2014\u2013\u2022\xb7]|-(?!\s*(?:[a-z]\b|\d))|[A-Z](?![a-z]*\s+(?:shows?|depicts?|illustrates?|summarizes?|presents?|demonstrates?|compares?|indicates?|reveals?|confirms?|plots?|lists?)\b))"
    r"|^\s*(?:补充|附)?图\s*S?\d+[a-z]?\s*(?:[\|:：.\u2014\u2013\u2022\xb7]|-(?!\s*(?:[a-z]\b|\d))|[\u4e00-\u9fffA-Z])"
    r"|\b(?:(?:Extended\s+Data|Supplementary)\s+)?(?:Fig\.?\s*S?\d+\s*[\|\u2014\u2013\u2022\xb7]|Figure\s*S?\d+\s*(?:[\|:.\u2014\u2013\u2022\xb7]|-(?!\s*(?:[a-z]\b|\d)))|Scheme\s*\d+\s*(?:[\|:.\u2014\u2013\u2022\xb7]|-(?!\s*(?:[a-z]\b|\d)))|Fig\.\s*S?\d+\s+[A-Z]))"
)

_RAW_CAP_LINE_RE = re.compile(
    r"(?m)^\s*((?:(?:Extended\s+Data|Supplementary)\s+)?(?:Figs?\.?|Figure|Scheme)\s*S?\d+[a-z]?|(?:补充|附)?图\s*S?\d+[a-z]?)\s*(?:[\|:：.\u2013\u2014\u2022\xb7]|-(?!\s*(?:[a-z]\b|\d))|$)",
    re.IGNORECASE,
)

_PROSE_AFTER_FIG_RE = re.compile(
    r"^(?:shows?|depicts?|illustrates?|summarizes?|presents?|demonstrates?|compares?|indicates?|reveals?|confirms?|plots?|lists?|is|was|are|were|has|have|had)\b",
    re.IGNORECASE,
)


def _detect_figure_bbox(
    page: Any,
    fig_re: Optional[re.Pattern[str]] = None,
) -> Optional[tuple[float, float, float, float]]:
    """Detect the tight bounding box (in rotated display PDF points) of the main graphic/figure on a PyMuPDF page."""
    try:
        pr = page.rect
        pw = float(pr.width)
        ph = float(pr.height)
    except Exception:
        return None
    if pw <= 40.0 or ph <= 40.0:
        return None

    rot_deg = int(getattr(page, "rotation", 0) or 0) % 360
    rot_mat = getattr(page, "rotation_matrix", None) if rot_deg else None

    def _to_display(r_obj: Any) -> tuple[float, float, float, float]:
        if rot_mat is not None:
            try:
                import fitz  # type: ignore

                rr = (r_obj if isinstance(r_obj, fitz.Rect) else fitz.Rect(*r_obj)) * rot_mat
                return (float(rr.x0), float(rr.y0), float(rr.x1), float(rr.y1))
            except Exception:
                pass
        if isinstance(r_obj, (tuple, list)):
            return (float(r_obj[0]), float(r_obj[1]), float(r_obj[2]), float(r_obj[3]))
        return (float(r_obj.x0), float(r_obj.y0), float(r_obj.x1), float(r_obj.y1))

    page_area = pw * ph
    raw_rects: list[tuple[float, float, float, float]] = []

    try:
        for im in page.get_images(full=True) or []:
            try:
                for r in page.get_image_rects(im[0]) or []:
                    x0, y0, x1, y1 = _to_display(r)
                    rw, rh = x1 - x0, y1 - y0
                    if rw >= 18.0 and rh >= 18.0 and (rw * rh) < 0.96 * page_area:
                        raw_rects.append((x0, y0, x1, y1))
            except Exception:
                continue
    except Exception:
        pass

    try:
        for dr in page.get_drawings() or []:
            r = dr.get("rect")
            if r is None:
                continue
            x0, y0, x1, y1 = _to_display(r)
            rw, rh = x1 - x0, y1 - y0
            if rw < 2.0 and rh < 2.0:
                continue
            if rw >= 0.95 * pw and rh >= 0.95 * ph:
                continue
            if (rh <= 2.5 and rw >= 0.65 * pw) or (rw <= 2.5 and rh >= 0.65 * ph):
                continue
            raw_rects.append((x0, y0, x1, y1))
    except Exception:
        pass

    if not raw_rects:
        return None

    non_margin = [r for r in raw_rects if r[3] >= 36.0 and r[1] <= ph - 36.0]
    g_rects = non_margin if non_margin else raw_rects

    text_blocks: list[tuple[float, float, float, float, str]] = []
    cap_blocks: list[tuple[float, float, float, float, str, bool]] = []
    body_prose_blocks: list[tuple[float, float, float, float]] = []
    try:
        for blk in page.get_text("blocks") or []:
            if len(blk) >= 7 and blk[6] == 0:
                bx0, by0, bx1, by1 = _to_display((blk[0], blk[1], blk[2], blk[3]))
                btxt = str(blk[4] or "").strip()
                if not btxt:
                    continue
                text_blocks.append((bx0, by0, bx1, by1, btxt))
                is_cb = bool(_CAPTION_RE.search(btxt) or _RAW_CAP_LINE_RE.search(btxt))
                if is_cb:
                    hit_target = bool(fig_re is not None and fig_re.search(btxt))
                    cap_blocks.append((bx0, by0, bx1, by1, btxt, hit_target))
                elif len(btxt) >= 120 and (bx1 - bx0) >= 0.35 * pw:
                    body_prose_blocks.append((bx0, by0, bx1, by1))
    except Exception:
        pass

    # Cluster graphic rects into vertical bands (24 pt tight merge, then prose-aware <= 60 pt multi-panel merge)
    g_rects.sort(key=lambda r: (r[1], r[0]))
    raw_bands: list[list[float]] = []
    for x0, y0, x1, y1 in g_rects:
        if raw_bands and y0 <= raw_bands[-1][3] + 24.0:
            b = raw_bands[-1]
            b[0] = min(b[0], x0)
            b[1] = min(b[1], y0)
            b[2] = max(b[2], x1)
            b[3] = max(b[3], y1)
        else:
            raw_bands.append([x0, y0, x1, y1])

    bands: list[list[float]] = []
    for rb in raw_bands:
        if bands and (rb[1] - bands[-1][3]) <= 60.0:
            prev_b = bands[-1]
            prev_margin_thin = (prev_b[1] < 36.0 and (prev_b[3] - prev_b[1]) < 32.0)
            rb_margin_thin = (rb[3] > ph - 36.0 and (rb[3] - rb[1]) < 32.0)
            prose_between = any(
                (py1 > prev_b[3] + 2.0 and py0 < rb[1] - 2.0)
                for _px0, py0, _px1, py1 in body_prose_blocks
            )
            cap_between = any(
                (cy1 > prev_b[3] + 2.0 and cy0 < rb[1] - 2.0)
                for _cx0, cy0, _cx1, cy1, _, _ in cap_blocks
            )
            if not prev_margin_thin and not rb_margin_thin and not prose_between and not cap_between:
                prev_b[0] = min(prev_b[0], rb[0])
                prev_b[1] = min(prev_b[1], rb[1])
                prev_b[2] = max(prev_b[2], rb[2])
                prev_b[3] = max(prev_b[3], rb[3])
                continue
        bands.append(list(rb))

    valid_bands = [b for b in bands if (b[2] - b[0]) >= 40.0 and (b[3] - b[1]) >= 40.0]
    if not valid_bands:
        return None

    target_caps = [c for c in cap_blocks if c[5]] or cap_blocks
    cap_spans = {(round(c[0], 1), round(c[1], 1), round(c[2], 1), round(c[3], 1)) for c in cap_blocks}

    def _band_area(b: list[float]) -> float:
        return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])

    max_area = max(_band_area(b) for b in valid_bands)
    chosen = max(valid_bands, key=_band_area)
    if target_caps:
        best_score = -1.0
        for b in valid_bands:
            area = _band_area(b)
            if area < 0.12 * max_area:
                continue
            for _cx0, cy0, _cx1, cy1, _, _ in target_caps:
                if b[3] <= cy0 + 36.0:
                    dist = max(0.0, cy0 - b[3])
                    sc = area * (1.6 if dist <= 80.0 else 1.1) - dist * 120.0
                elif abs(b[1] - cy1) <= 48.0:
                    sc = area * 1.15 - abs(b[1] - cy1) * 100.0
                else:
                    sc = area * 0.5
                if sc > best_score:
                    best_score = sc
                    chosen = b

    bx0, by0, bx1, by1 = chosen[0], chosen[1], chosen[2], chosen[3]
    for tx0, ty0, tx1, ty1, ttxt in text_blocks:
        if (round(tx0, 1), round(ty0, 1), round(tx1, 1), round(ty1, 1)) in cap_spans:
            continue
        if len(ttxt) > 80 or ty1 < 36.0 or ty0 > ph - 36.0:
            continue
        if (tx1 >= bx0 - 18.0 and tx0 <= bx1 + 18.0) and (ty1 >= by0 - 18.0 and ty0 <= by1 + 18.0):
            bx0 = min(bx0, tx0)
            by0 = min(by0, ty0)
            bx1 = max(bx1, tx1)
            by1 = max(by1, ty1)

    pad = 10.0
    fx0 = max(0.0, bx0 - pad)
    fy0 = max(0.0, by0 - pad)
    fx1 = min(pw, bx1 + pad)
    fy1 = min(ph, by1 + pad)
    if (fx1 - fx0) < 40.0 or (fy1 - fy0) < 40.0:
        return None
    return (round(fx0, 1), round(fy0, 1), round(fx1, 1), round(fy1, 1))


def extract_pdf_units(
    pdf_path: Path,
    prefix: str,
    rel_name: str,
    tools: dict[str, Any],
) -> tuple[list[EvidenceUnit], list[dict[str, Any]]]:
    pages, extractor, unread = _extract_pdf_pages(pdf_path, tools)
    units: list[EvidenceUnit] = []
    missing: list[dict[str, Any]] = []
    if not pages:
        missing.append({
            "source": rel_name,
            "reason": f"Could not extract text from PDF (extractor={extractor})",
            "impact": "No text units from this PDF; claims must rely on other sources or become gaps",
        })
        return units, missing

    if unread:
        missing.append({
            "source": rel_name,
            "reason": f"Pages with <20 readable characters (scanned/image-only): {unread}",
            "impact": "Unread pages cannot ground claims unless OCR succeeds",
        })

    for pno, ptxt in pages:
        raw_cap_heads: set[str] = set()
        for cm in _RAW_CAP_LINE_RE.finditer(ptxt or ""):
            raw_cap_heads.add(re.sub(r"\s+", " ", cm.group(1)).strip().lower())
        sents = split_sentences(ptxt)
        for s_idx, sent in enumerate(sents, 1):
            uid = f"{prefix}:p{pno}.s{s_idx}"
            m_fig = _FIG_REF_RE.search(sent)
            is_cap = bool(_CAPTION_RE.search(sent))
            if not is_cap and raw_cap_heads:
                s_norm = re.sub(r"\s+", " ", sent.strip()).lower()
                for hd in raw_cap_heads:
                    m_hd = re.match(rf"^(?:(?:panel\s+)?[a-h]\s+){{0,2}}{re.escape(hd)}(?=$|\W)", s_norm)
                    if m_hd:
                        tail = s_norm[m_hd.end():].lstrip(" \t|:：.-–—•·")
                        if not _PROSE_AFTER_FIG_RE.match(tail):
                            is_cap = True
                            break
            units.append(
                EvidenceUnit(
                    id=uid,
                    source_file=rel_name,
                    kind="pdf",
                    locator=f"p{pno}.s{s_idx}",
                    text=sent,
                    page=pno,
                    is_caption=is_cap,
                    fig_ref=m_fig.group(0) if m_fig else "",
                )
            )
    return units, missing


def extract_text_units(path: Path, prefix: str, rel_name: str, kind: str = "text") -> list[EvidenceUnit]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() in (".html", ".htm"):
        raw = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
        raw = re.sub(r"<[^>]+>", " ", raw)
    units: list[EvidenceUnit] = []
    for idx, sent in enumerate(split_sentences(raw), 1):
        uid = f"{prefix}:s{idx}" if kind == "task" else f"{prefix}:p1.s{idx}"
        units.append(
            EvidenceUnit(
                id=uid,
                source_file=rel_name,
                kind=kind,
                locator=f"s{idx}",
                text=sent,
                page=1,
            )
        )
    return units


def extract_docx_units(path: Path, prefix: str, rel_name: str) -> list[EvidenceUnit]:
    """Extract paragraph & table text from a .docx file using only Python stdlib (zipfile + ElementTree)."""
    import zipfile

    units: list[EvidenceUnit] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
    except Exception:
        return units
    paras: list[str] = []
    for el in root.iter():
        if el.tag.endswith("}p") or el.tag == "p":
            txt = "".join(t.text or "" for t in el.iter() if (t.tag.endswith("}t") or t.tag == "t")).strip()
            if txt:
                paras.append(txt)
    full_txt = "\n".join(paras)
    for idx, sent in enumerate(split_sentences(full_txt), 1):
        units.append(
            EvidenceUnit(
                id=f"{prefix}:p1.s{idx}",
                source_file=rel_name,
                kind="text",
                locator=f"p1.s{idx}",
                text=sent,
                page=1,
            )
        )
    return units


def extract_table_units(path: Path, prefix: str, rel_name: str) -> tuple[list[EvidenceUnit], dict[str, Any]]:
    """Extract row & cell evidence units from CSV, TSV, or multi-sheet/multi-block XLSX tables with cell coordinates."""
    from .data import extract_xlsx_blocks, list_xlsx_sheets, load_table

    units: list[EvidenceUnit] = []
    meta: dict[str, Any] = {
        "id": prefix,
        "file": rel_name,
        "sheets": [],
        "sheet_details": [],
        "blocks": [],
        "columns": [],
        "row_count": 0,
        "preview": [],
    }
    try:
        if path.suffix.lower() == ".xlsx":
            sheets = list_xlsx_sheets(path)
            meta["sheets"] = sheets
            first_blk_set = False
            for s_idx, sname in enumerate(sheets[:24], 1):
                blocks = extract_xlsx_blocks(path, sheet_name=sname, max_rows=120)
                for b_idx, blk in enumerate(blocks[:12], 1):
                    # Preserve backward-compatible `B:r1` IDs for sheet 1 / block 1
                    if s_idx == 1 and b_idx == 1:
                        upref = prefix
                    elif len(blocks) == 1:
                        upref = f"{prefix}s{s_idx}"
                    else:
                        upref = f"{prefix}s{s_idx}b{b_idx}"

                    hdr_desc = [f"{c}({blk.col_letters.get(c, '')})" for c in blk.columns[:8]]
                    sample_keys = [r.get(blk.columns[0], "") for r in blk.rows[:5] if blk.columns and r.get(blk.columns[0], "")]
                    # Detect >= 2.5 decades positive numeric span for log-scale hint
                    pos_vals: list[float] = []
                    for vc in blk.columns[1:]:
                        if re.search(r"(?:^|\b)(?:err|error|sd|sem|std|stdev|se)(?:\b|\.)", vc, re.IGNORECASE):
                            continue
                        for rr in blk.rows[:40]:
                            raw_v = str(rr.get(vc, "")).strip()
                            if not raw_v:
                                continue
                            try:
                                fv = float(raw_v.replace(",", ""))
                                if fv > 0.0 and fv < 1e300:
                                    pos_vals.append(fv)
                            except ValueError:
                                pass
                    suggest_log = len(pos_vals) >= 3 and (max(pos_vals) / min(pos_vals)) >= 300.0
                    meta["blocks"].append({
                        "prefix": upref,
                        "sheet": sname,
                        "cols": blk.block_id,
                        "title": blk.title,
                        "shared_y_label": blk.shared_y_label,
                        "rows": len(blk.rows),
                        "headers": hdr_desc,
                        "col_letters": dict(blk.col_letters),
                        "sample_keys": sample_keys,
                        "suggest_log": suggest_log,
                    })
                    meta["sheet_details"].append({
                        "sheet": f"{sname}!{blk.block_id}" + (f" ({blk.title})" if blk.title else ""),
                        "prefix": upref,
                        "rows": len(blk.rows),
                        "columns": hdr_desc,
                    })
                    if not first_blk_set:
                        meta["columns"] = list(blk.columns)
                        meta["row_count"] = len(blk.rows)
                        first_blk_set = True

                    blk_preview: list[str] = []
                    for r_pos, row in enumerate(blk.rows[:40]):
                        r_idx = int(row.get("_row_idx", "0") or 0)
                        ex_row = row.get("_excel_row", str(r_idx))
                        refs = blk.cell_refs[r_pos] if r_pos < len(blk.cell_refs) else {}
                        pairs = []
                        for c in blk.columns:
                            v = row.get(c, "").strip()
                            if v:
                                cref = refs.get(c, "")
                                pairs.append(f"{cref}[{c}]={v}" if cref else f"{c}={v}")
                        if not pairs:
                            continue
                        if len(blk_preview) < 4:
                            blk_preview.append("; ".join(pairs[:6]))
                        if s_idx == 1 and b_idx == 1 and len(meta["preview"]) < 5:
                            meta["preview"].append("; ".join(pairs[:6]))
                        ttl_tag = f"{blk.title} | " if blk.title else ""
                        loc = f"{sname}!{blk.block_id} (row {ex_row})"
                        units.append(
                            EvidenceUnit(
                                id=f"{upref}:r{r_idx}",
                                source_file=rel_name,
                                kind="table",
                                locator=loc,
                                text=ttl_tag + "; ".join(pairs),
                                page=0,
                            )
                        )
                        if r_pos < 25:
                            for c_idx, c in enumerate(blk.columns, 1):
                                val = row.get(c, "").strip()
                                if val:
                                    cref = refs.get(c, f"r{r_idx}.c{c_idx}")
                                    units.append(
                                        EvidenceUnit(
                                            id=f"{upref}:r{r_idx}.c{c_idx}",
                                            source_file=rel_name,
                                            kind="table_cell",
                                            locator=f"{sname}!{cref}",
                                            text=f"{cref}[{c}]={val}",
                                            page=0,
                                        )
                                    )
                    meta["blocks"][-1]["columns_raw"] = list(blk.columns)
                    meta["blocks"][-1]["preview"] = blk_preview
            return units, meta

        tbl = load_table(path, data_id=prefix)
    except Exception as exc:
        meta["error"] = str(exc)
        return units, meta

    meta["columns"] = list(tbl.columns)
    meta["row_count"] = len(tbl.rows)
    for r_pos, row in enumerate(tbl.rows[:200]):
        r_idx = int(row.get("_row_idx", "0") or 0)
        pairs = [f"{c}={row.get(c, '').strip()}" for c in tbl.columns if row.get(c, "").strip()]
        if not pairs:
            continue
        if len(meta["preview"]) < 5:
            meta["preview"].append("; ".join(pairs[:6]))
        units.append(
            EvidenceUnit(
                id=f"{prefix}:r{r_idx}",
                source_file=rel_name,
                kind="table",
                locator=f"row {r_idx}",
                text="; ".join(pairs),
                page=0,
            )
        )
        if r_pos < 40:
            for c_idx, c in enumerate(tbl.columns, 1):
                val = row.get(c, "").strip()
                if val:
                    units.append(
                        EvidenceUnit(
                            id=f"{prefix}:r{r_idx}.c{c_idx}",
                            source_file=rel_name,
                            kind="table_cell",
                            locator=f"r{r_idx}.{c}",
                            text=f"{c}={val}",
                            page=0,
                        )
                    )
    return units, meta


def _flatten_json(obj: Any, pointer: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        if pointer and obj and all(not isinstance(v, (dict, list)) for v in obj.values()):
            summary = "; ".join(f"{k}={v}" for k, v in obj.items() if v is not None and v != "")
            out.append((pointer, summary))
        for k, v in obj.items():
            sub_ptr = f"{pointer}/{k}"
            if isinstance(v, (dict, list)):
                out.extend(_flatten_json(v, sub_ptr))
            elif v is not None and str(v).strip():
                out.append((sub_ptr, f"{k}: {v}"))
    elif isinstance(obj, list):
        if pointer and obj and all(not isinstance(v, (dict, list)) for v in obj):
            out.append((pointer, ", ".join(str(v) for v in obj)))
        for idx, item in enumerate(obj):
            sub_ptr = f"{pointer}/{idx}"
            if isinstance(item, (dict, list)):
                out.extend(_flatten_json(item, sub_ptr))
            elif item is not None and str(item).strip():
                out.append((sub_ptr, str(item)))
    return out


def extract_json_units(obj: dict[str, Any], prefix: str, rel_name: str) -> list[EvidenceUnit]:
    units: list[EvidenceUnit] = []
    seen = set()
    for ptr, text in _flatten_json(obj):
        uid = f"{prefix}:{ptr}"
        if uid in seen:
            continue
        seen.add(uid)
        units.append(
            EvidenceUnit(
                id=uid,
                source_file=rel_name,
                kind="workorder",
                locator=ptr,
                text=text,
                page=0,
            )
        )
    return units


def extract_svg_units(svg_path: Path, prefix: str, rel_name: str) -> list[EvidenceUnit]:
    """Extract searchable SVG evidence units for <text>, <marker>, named <g>, connectors, and shapes."""
    from .svgin import inspect_svg

    units: list[EvidenceUnit] = []
    try:
        inv = inspect_svg(svg_path)
    except Exception:
        return units

    seen_ids: set[str] = set()

    for t in inv.get("texts") or []:
        eid = str(t.get("id") or "").strip()
        txt = str(t.get("text") or "").strip()
        if not eid or not txt or eid in seen_ids:
            continue
        seen_ids.add(eid)
        units.append(
            EvidenceUnit(
                id=f"{prefix}:#{eid}",
                source_file=rel_name,
                kind="svg",
                locator=f"#{eid}",
                text=f'<text id="{eid}"> {txt}',
                page=0,
            )
        )

    for m in (inv.get("markers") or [])[:150]:
        mid = str(m.get("id") or "").strip()
        if not mid or mid in seen_ids:
            continue
        seen_ids.add(mid)
        units.append(
            EvidenceUnit(
                id=f"{prefix}:#{mid}",
                source_file=rel_name,
                kind="svg",
                locator=f"#{mid}",
                text=f'<marker id="{mid}" orient="{m.get("orient", "")}" refX="{m.get("refX", "")}" refY="{m.get("refY", "")}">',
                page=0,
            )
        )

    for g in (inv.get("groups") or [])[:150]:
        gid = str(g.get("id") or "").strip()
        if not gid or gid in seen_ids:
            continue
        seen_ids.add(gid)
        units.append(
            EvidenceUnit(
                id=f"{prefix}:#{gid}",
                source_file=rel_name,
                kind="svg",
                locator=f"#{gid}",
                text=f'<g id="{gid}" label="{g.get("label", gid)}" children={g.get("children", 0)}>',
                page=0,
            )
        )

    conns_sorted = sorted(
        [c for c in (inv.get("connectors") or []) if str(c.get("id") or "").strip()],
        key=lambda c: (0 if (c.get("marker_start") or c.get("marker_end")) else 1, str(c.get("id") or "")),
    )
    for c in conns_sorted[:200]:
        cid = str(c["id"]).strip()
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        parts = [f'<{c.get("tag", "path")} id="{cid}" start={c.get("start")} end={c.get("end")}']
        if c.get("marker_start"):
            parts.append(f'marker-start="{c["marker_start"]}"')
        if c.get("marker_end"):
            parts.append(f'marker-end="{c["marker_end"]}"')
        if c.get("stroke"):
            parts.append(f'stroke="{c["stroke"]}"')
        if c.get("group"):
            parts.append(f'group="{c["group"]}"')
        units.append(
            EvidenceUnit(
                id=f"{prefix}:#{cid}",
                source_file=rel_name,
                kind="svg",
                locator=f"#{cid}",
                text=" ".join(parts) + ">",
                page=0,
            )
        )

    shapes_sorted = sorted(
        [s for s in (inv.get("shapes") or []) if str(s.get("id") or "").strip()],
        key=lambda s: (0 if s.get("data-value") else 1, str(s.get("id") or "")),
    )
    for s in shapes_sorted[:200]:
        sid = str(s["id"]).strip()
        if sid in seen_ids:
            continue
        seen_ids.add(sid)
        parts = [f'<{s.get("tag", "rect")} id="{sid}" x={s.get("x", 0)} y={s.get("y", 0)} w={s.get("w", 0)} h={s.get("h", 0)}']
        if s.get("fill"):
            parts.append(f'fill="{s["fill"]}"')
        if s.get("data-value"):
            parts.append(f'data-value="{s["data-value"]}"')
        if s.get("group"):
            parts.append(f'group="{s["group"]}"')
        units.append(
            EvidenceUnit(
                id=f"{prefix}:#{sid}",
                source_file=rel_name,
                kind="svg",
                locator=f"#{sid}",
                text=" ".join(parts) + ">",
                page=0,
            )
        )

    return units


# ---------------------------------------------------------------------------
# Stratified target-figure retrieval (DF1)
# ---------------------------------------------------------------------------

def _tokenize_query(text: str) -> list[str]:
    toks = re.findall(r"[A-Za-z0-9αβγμ\-/]{2,}|[\u4e00-\u9fff]{2,}", text)
    out: list[str] = []
    for t in toks:
        tl = t.lower().strip("-/")
        if len(tl) < 2 or tl in _STOP_WORDS:
            continue
        if tl not in out:
            out.append(tl)
        # Split long unspaced CJK phrases into overlapping bigrams so Chinese retrieval hits matching PDF text
        if len(tl) >= 3 and all("\u4e00" <= ch <= "\u9fff" for ch in tl):
            for bi_i in range(min(len(tl) - 1, 14)):
                bg = tl[bi_i : bi_i + 2]
                if bg not in _STOP_WORDS and bg not in out:
                    out.append(bg)
    return out


_TASK_BOILERPLATE_RE = re.compile(
    r"(?:deliver\s+editable\s+svg|editable\s+svg,\s*png,\s*pdf|/app/output/result\.json|output_contract|do\s+not\s+modify\s+/input|source-preserving\s+edit\s*\(v1\s+kept\)|before_after\.png|typography\s+and\s+alignment|cite\s+sentence\s+ids|^requirements?:?$|^deliverables?:?$)",
    re.IGNORECASE,
)


def _extract_task_items(task_text: str, limit: int) -> list[str]:
    """Extract substantive requirement lines/sentences from task.md, deprioritizing pure deliverable boilerplate."""
    if not task_text or limit <= 0:
        return []
    substantive: list[str] = []
    fallback: list[str] = []
    seen: set[str] = set()
    for raw_ln in task_text.splitlines():
        ln = re.sub(r"^\s*(?:#+\s*|[-*•]\s*|\d+[.)、]\s*)", "", raw_ln).strip()
        if len(ln) < 10:
            continue
        chunks = split_sentences(ln) if len(ln) > 220 else [ln]
        for ch in chunks:
            ch_s = ch.strip()
            if len(ch_s) < 10:
                continue
            key = ch_s.lower()
            if key in seen:
                continue
            seen.add(key)
            if _TASK_BOILERPLATE_RE.search(ch_s) and len(ch_s) < 160:
                fallback.append(ch_s)
            else:
                substantive.append(ch_s)
    return (substantive + fallback)[:limit]


def _workorder_items(wo: dict[str, Any], task_text: str) -> list[str]:
    items: list[str] = []
    if wo.get("title"):
        items.append(str(wo["title"]))
    _req_elems = wo.get("required_elements")
    has_req = bool(isinstance(_req_elems, list) and _req_elems)
    if has_req:
        for e in _req_elems:
            items.append(str(e))
    _req_edits = wo.get("required_edits")
    if isinstance(_req_edits, list):
        for ed in _req_edits:
            if isinstance(ed, dict):
                items.append(" ".join(str(ed.get(k, "")) for k in ("old", "new", "reason")))
    if isinstance(wo.get("edit_request"), dict):
        er = wo["edit_request"]
        items.append(" ".join(str(er.get(k, "")) for k in ("target", "new_label", "reason")))
    if task_text:
        seen_low = {i.strip().lower() for i in items if i.strip()}
        for t_it in _extract_task_items(task_text, limit=4 if has_req else 28):
            if t_it.lower() not in seen_low:
                seen_low.add(t_it.lower())
                items.append(t_it)
    return [i for i in items if i.strip()]


def _compile_fig_ref_regex(wo: dict[str, Any], contract: CaseContract) -> Optional[re.Pattern[str]]:
    """Build a normalized target-figure regex so `figure03`, `Fig. S2`, `Scheme 1`, `Figure 3`, `图3`, and `附图1` match."""
    raw_fig = str(wo.get("figure_id") or wo.get("target_figure") or wo.get("figure") or "").strip()
    if raw_fig.lower().endswith(".svg"):
        raw_fig = ""
    title_s = str(wo.get("title") or "").strip()
    task_head = contract.task_text[:1800]
    _fig_num_re = re.compile(r"(?:\b(?:figs?\.?|figure|scheme)|(?:补充|附)?图)[\s_\-]*S?0*(\d+)", re.IGNORECASE)
    _supp_re = re.compile(
        r"(?:\b(?:supplementary|extended\s+data)\s+(?:figs?\.?|figure|scheme)"
        r"|(?:\b(?:figs?\.?|figure|scheme)|(?:补充|附)?图)[\s_\-]*S\d+[a-z]?(?![A-Za-z])"
        r"|附图|补充图)",
        re.IGNORECASE,
    )
    nums: list[str] = []
    if raw_fig:
        for m in _fig_num_re.finditer(raw_fig):
            n = str(int(m.group(1)))
            if n not in nums:
                nums.append(n)
        if not nums:
            m_bare = re.fullmatch(r"(S?)0*(\d+)[a-z]?", raw_fig.strip(), re.IGNORECASE)
            if m_bare:
                nums.append(str(int(m_bare.group(2))))
    # When explicit figure_id provides figure number(s), isolate from task.md prose ("Do not confuse with Figure 1")!
    if nums:
        want_supp = bool(
            re.search(r"\b(?:supp(?:lementary)?|extended\s+data|s\d+[a-z]?)\b", raw_fig, re.IGNORECASE)
            or _supp_re.search(raw_fig)
        )
    else:
        search_blob = " ".join(x for x in (raw_fig, title_s, contract.case_id, task_head) if x)
        supp_blob = " ".join(x for x in (raw_fig, title_s, task_head) if x)
        want_supp = bool(
            re.search(r"\b(?:supp(?:lementary)?|extended\s+data|s\d+[a-z]?)\b", raw_fig, re.IGNORECASE)
            or _supp_re.search(supp_blob)
        )
        for m in _fig_num_re.finditer(search_blob):
            n = str(int(m.group(1)))
            if n not in nums:
                nums.append(n)
    if not nums:
        return None
    n_alt = "|".join(re.escape(n) for n in nums[:3])
    if want_supp:
        pat = (
            rf"(?:\b(?:supplementary\s+figs?\.?|supplementary\s+figure|extended\s+data\s+figs?\.?"
            rf"|figs?\.?|figure|scheme)\s*S?0*(?:{n_alt})[a-z]?\b"
            rf"|(?:补充|附)?图\s*S?0*(?:{n_alt})[a-z]?)"
        )
    else:
        pat = (
            rf"(?:(?<!supplementary\s)(?<!extended\sdata\s)\b(?:figs?\.?|figure|scheme)\s*0*(?:{n_alt})[a-z]?\b"
            rf"|(?<!附)(?<!补充)图\s*0*(?:{n_alt})[a-z]?)"
        )
    return re.compile(pat, re.IGNORECASE)


def _compile_subpanel_regex(wo: dict[str, Any], contract: CaseContract) -> Optional[re.Pattern[str]]:
    """Build an exact sub-panel regex (e.g. Fig. 2b, 图1a) when a specific panel letter is requested."""
    raw_fig = str(wo.get("figure_id") or wo.get("target_figure") or wo.get("figure") or "").strip()
    if raw_fig.lower().endswith(".svg"):
        raw_fig = ""
    search_blob = " ".join(x for x in (raw_fig, str(wo.get("title") or ""), contract.task_text[:1200]) if x)
    hits: list[tuple[str, str]] = []
    for m in re.finditer(r"(?:\b(?:figs?\.?|figure|scheme)|(?:补充|附)?图)[\s_\-]*S?0*(\d+)\s*([a-h])(?![A-Za-z])", search_blob, re.IGNORECASE):
        pair = (str(int(m.group(1))), m.group(2).lower())
        if pair not in hits:
            hits.append(pair)
    if not hits:
        return None
    alts = [
        rf"(?:\b(?:figs?\.?|figure|scheme)\s*S?0*{re.escape(n)}\s*{re.escape(l)}\b|(?:补充|附)?图\s*S?0*{re.escape(n)}\s*{re.escape(l)}(?![A-Za-z]))"
        for n, l in hits[:4]
    ]
    return re.compile("|".join(alts), re.IGNORECASE)


def _score_unit(
    u: EvidenceUnit,
    terms: list[str],
    fig_id: str,
    fig_re: Optional[re.Pattern[str]] = None,
    subpanel_re: Optional[re.Pattern[str]] = None,
) -> float:
    low = u.text.lower()
    sc = 0.0
    if subpanel_re is not None and subpanel_re.search(u.text):
        sc += 26.0
    elif (fig_re is not None and fig_re.search(u.text)) or (fig_id and fig_id in low):
        sc += 18.0
    if u.is_caption:
        sc += 6.0
    hits = sum(1 for t in terms if t in low)
    if hits == 0:
        return 0.0
    sc += hits * 6.5
    if any(rw in low for rw in _REL_CUES):
        sc += 5.5
        if len(u.text) <= 280:
            sc += 4.0
    if u.page and u.page <= 5:
        sc += 3.0
    if "references" in low or low.count("et al.") >= 2:
        sc -= 16.0
    return sc


def retrieve_target_evidence(
    units: list[EvidenceUnit],
    contract: CaseContract,
    top_k: int = 65,
) -> list[EvidenceUnit]:
    """Stratified per-requirement retrieval + abstract + perturbation quota + neighbor expansion (DF1)."""
    wo = contract.workorder
    fig_id = str(wo.get("figure_id") or "").lower().strip()
    if fig_id.endswith(".svg"):
        fig_id = ""
    fig_re = _compile_fig_ref_regex(wo, contract)
    subpanel_re = _compile_subpanel_regex(wo, contract)
    items = _workorder_items(wo, contract.task_text)
    all_terms = _tokenize_query(" ".join(items))

    doc_units = [u for u in units if u.kind in ("pdf", "text")]
    # Index sequential order per (source_file, page) for adjacent-sentence neighbor expansion
    page_order: dict[tuple[str, int], list[EvidenceUnit]] = {}
    for u in doc_units:
        page_order.setdefault((u.source_file, u.page), []).append(u)

    selected: dict[str, EvidenceUnit] = {}

    def add(u: EvidenceUnit) -> bool:
        if u.id not in selected and len(selected) < top_k:
            selected[u.id] = u
            return True
        return False

    # 1. Target figure captions, direct mentions (preferring exact sub-panel), and concise relation prose on target figure page
    fig_pages: set[tuple[str, int]] = set()
    if fig_re is not None or fig_id:
        fig_hits = [
            u for u in doc_units
            if (fig_re is not None and fig_re.search(u.text)) or (fig_id and fig_id in u.text.lower())
        ]
        fig_hits.sort(
            key=lambda u: (
                0 if (subpanel_re is not None and subpanel_re.search(u.text)) else 1,
                0 if u.is_caption else 1,
                u.page,
                u.id,
            )
        )
        for u in fig_hits[:6]:
            add(u)
            if u.is_caption and u.page:
                fig_pages.add((u.source_file, u.page))
        if not fig_pages and fig_hits:
            fig_pages.add((fig_hits[0].source_file, fig_hits[0].page))
    if fig_pages:
        fp_scored = []
        for u in doc_units:
            if (u.source_file, u.page) in fig_pages and u.id not in selected and len(u.text) <= 320:
                low = u.text.lower()
                if any(rw in low for rw in _REL_CUES):
                    hits = sum(1 for t in all_terms if t in low)
                    if hits >= 1:
                        fp_scored.append((hits, u.id, u))
        fp_scored.sort(key=lambda x: (-x[0], x[1]))
        for _, _, u in fp_scored[:6]:
            add(u)

    # 2. Abstract / Page-1 opening summary sentences in reading order (concise, >=1 term + relation cue, up to 10)
    p1_abstract = [
        u for u in doc_units
        if u.page == 1
        and len(u.text) <= 380
        and any(t in u.text.lower() for t in all_terms)
        and any(rw in u.text.lower() for rw in _REL_CUES)
    ]
    for u in p1_abstract[:10]:
        add(u)

    # 3. Stratified per-requirement quota: top 3 units per workorder item
    for item in items:
        iterms = _tokenize_query(item)
        if not iterms:
            continue
        ranked = []
        for u in doc_units:
            sc = _score_unit(u, iterms, fig_id, fig_re, subpanel_re)
            if sc > 0:
                ranked.append((sc, u.page, u.id, u))
        ranked.sort(key=lambda x: (-x[0], x[1], x[2]))
        picked = 0
        for _, _, _, u in ranked:
            if u.id not in selected:
                add(u)
                picked += 1
            if picked >= 3:
                break

    # 4. Perturbation / intervention quota (catches loss-of-function / knockout Results sentences)
    pert_scored = []
    for u in doc_units:
        if u.id in selected:
            continue
        low = u.text.lower()
        if any(pc in low for pc in _PERTURB_CUES):
            hits = sum(1 for t in all_terms if t in low)
            if hits >= 2 and "references" not in low and low.count("et al.") < 2:
                sc = hits * 8.0 + (8.0 if len(u.text) <= 260 else 0.0) + (5.0 if u.page <= 5 else 0.0)
                pert_scored.append((sc, u.page, u.id, u))
    pert_scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    for _, _, _, u in pert_scored[:10]:
        add(u)

    # 5. Neighbor-sentence expansion around top selected units (when neighbor shares a workorder term + rel cue)
    seeds = list(selected.values())[:18]
    for u in seeds:
        if len(selected) >= top_k:
            break
        seq = page_order.get((u.source_file, u.page), [])
        try:
            pos = seq.index(u)
        except ValueError:
            continue
        for nb_idx in (pos - 1, pos + 1):
            if 0 <= nb_idx < len(seq):
                nb = seq[nb_idx]
                if nb.id not in selected and _score_unit(nb, all_terms, fig_id, fig_re, subpanel_re) >= 11.0:
                    add(nb)

    # 6. Fill remaining slots by global relation-cue score
    glob = []
    for u in doc_units:
        if u.id in selected:
            continue
        sc = _score_unit(u, all_terms, fig_id, fig_re, subpanel_re)
        if sc > 0:
            glob.append((sc, u.page, u.id, u))
    glob.sort(key=lambda x: (-x[0], x[1], x[2]))
    for _, _, _, u in glob:
        if len(selected) >= top_k:
            break
        add(u)

    # Always append concise table row summaries (up to 24 total, capped <= 10 rows per block so multi-block sheets stay balanced)
    all_trows = [u for u in units if u.kind == "table"]
    if len(all_trows) > 24:
        t_terms = all_terms or _tokenize_query(" ".join(u.text for u in doc_units[:10]))
        all_trows.sort(
            key=lambda u: (
                0 if (subpanel_re is not None and subpanel_re.search(u.locator + " " + u.text)) else 1,
                0 if (fig_re is not None and fig_re.search(u.locator + " " + u.text)) else 1,
                -sum(1 for t in t_terms if t in (u.locator + " " + u.text).lower()),
                u.id,
            )
        )
        table_rows: list[EvidenceUnit] = []
        per_blk: dict[str, int] = {}
        for u in all_trows:
            blk_pref = u.id.split(":", 1)[0]
            if per_blk.get(blk_pref, 0) >= 10:
                continue
            per_blk[blk_pref] = per_blk.get(blk_pref, 0) + 1
            table_rows.append(u)
            if len(table_rows) >= 24:
                break
    else:
        table_rows = all_trows
    return list(selected.values()) + table_rows


def _build_candidate_lines(ranked_units: list[EvidenceUnit], limit: int = 8) -> list[str]:
    """Emit UNVERIFIED starter candidate comments from top relation-bearing sentences."""
    cands: list[str] = []
    for u in ranked_units:
        if u.kind not in ("pdf", "text"):
            continue
        low = u.text.lower()
        if any(rw in low for rw in _REL_CUES):
            snippet = u.text[:140].replace('"', "'")
            cands.append(f'# UNVERIFIED candidate @{u.id}: "{snippet}"')
            if len(cands) >= limit:
                break
    return cands


# ---------------------------------------------------------------------------
# Main scan entrypoint
# ---------------------------------------------------------------------------

def run_scan(input_dir: Path, work_dir: Path, out_dir: Path) -> ScanResult:
    """Execute `fig.py scan` end-to-end: inventory, evidence units, probe, brief, starter, partial result.json."""
    t0 = time.time()
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / ".scan_start_ts").write_text(f"{t0:.3f}\n", encoding="utf-8")

    contract = load_case_contract(input_dir)
    tools = probe_environment()

    # Inventory /input
    inventory: dict[str, list[str]] = {
        "pdfs": [],
        "texts": [],
        "tables": [],
        "svgs": [],
        "rasters": [],
        "jsons": [],
        "other": [],
    }
    all_files = sorted(p for p in input_dir.rglob("*") if p.is_file()) if input_dir.is_dir() else []
    for p in all_files:
        rel = str(p.relative_to(input_dir)).replace("\\", "/")
        suf = p.suffix.lower()
        if suf == ".pdf":
            inventory["pdfs"].append(rel)
        elif suf in (".txt", ".md", ".html", ".htm", ".docx"):
            inventory["texts"].append(rel)
        elif suf in (".csv", ".tsv", ".xlsx"):
            inventory["tables"].append(rel)
        elif suf == ".svg":
            inventory["svgs"].append(rel)
        elif suf in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"):
            inventory["rasters"].append(rel)
        elif suf == ".json":
            inventory["jsons"].append(rel)
        else:
            inventory["other"].append(rel)

    units: list[EvidenceUnit] = []
    missing_material: list[dict[str, Any]] = []

    # Extract PDFs (A, A2, ...) — put primary workorder source_files first when named
    wo_sources = [str(s).replace("\\", "/") for s in (contract.workorder.get("source_files") or [])]
    pdfs_ordered = sorted(inventory["pdfs"], key=lambda r: (wo_sources.index(r) if r in wo_sources else 999, r))
    for idx, rel in enumerate(pdfs_ordered):
        pref = "A" if idx == 0 else f"A{idx + 1}"
        u_list, miss = extract_pdf_units(input_dir / rel, pref, rel, tools)
        units.extend(u_list)
        missing_material.extend(miss)

    # Extract plain text / markdown (excluding task.md which gets prefix T, and example ref files)
    txt_idx = len(pdfs_ordered)
    for rel in inventory["texts"]:
        p = input_dir / rel
        if p.name.lower() in ("expected.md", "ledger.txt", "patch.txt"):
            continue
        if contract.task_path is not None and p.resolve() == contract.task_path.resolve():
            units.extend(extract_text_units(p, "T", rel, kind="task"))
        elif p.suffix.lower() == ".docx":
            pref = "A" if txt_idx == 0 else f"A{txt_idx + 1}"
            txt_idx += 1
            units.extend(extract_docx_units(p, pref, rel))
        else:
            pref = "A" if txt_idx == 0 else f"A{txt_idx + 1}"
            txt_idx += 1
            units.extend(extract_text_units(p, pref, rel, kind="text"))

    # OCR standalone raster images ONLY for raster-only / raster_rebuild cases (avoids +80s latency on PDF cases!)
    tess_info_r = (tools.get("cli_tools") or {}).get("tesseract") or {}
    provided_rasters = [r for r in inventory["rasters"] if r.lower().startswith("provided/") or "/provided/" in r.lower()]
    is_raster_case = (not inventory["svgs"]) and (bool(provided_rasters) or (not inventory["pdfs"] and not inventory["texts"]))
    if is_raster_case and inventory["rasters"] and tess_info_r.get("available"):
        tess_bin_r = str(tess_info_r.get("path") or "tesseract")
        ocr_targets = provided_rasters[:2] if provided_rasters else inventory["rasters"][:2]
        for r_idx, rel in enumerate(ocr_targets):
            r_pref = "R" if r_idx == 0 else f"R{r_idx + 1}"
            try:
                proc_r = subprocess.run(
                    [tess_bin_r, str(input_dir / rel), "stdout"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=10.0, check=False,
                )
                if proc_r.returncode == 0 and proc_r.stdout.strip():
                    for s_i, sent in enumerate(split_sentences(proc_r.stdout), 1):
                        units.append(
                            EvidenceUnit(
                                id=f"{r_pref}:p1.s{s_i}", source_file=rel, kind="text",
                                locator=f"p1.s{s_i}", text=sent, page=1,
                            )
                        )
            except Exception:
                pass

    # Extract CSV/TSV/XLSX tables (B, B2, ...) — put primary workorder table first when named
    tables_ordered = list(inventory["tables"])
    tables_ordered.sort(key=lambda r: (wo_sources.index(r) if r in wo_sources else 999, r))
    table_metas: list[dict[str, Any]] = []
    for idx, rel in enumerate(tables_ordered):
        pref = "B" if idx == 0 else f"B{idx + 1}"
        t_units, t_meta = extract_table_units(input_dir / rel, pref, rel)
        units.extend(t_units)
        table_metas.append(t_meta)
        if t_meta.get("error"):
            missing_material.append({
                "source": rel,
                "reason": f"Failed to parse table {rel}: {t_meta['error']}",
                "impact": "Table rows unavailable for data binding",
            })

    # Extract workorder JSON pointers (W:/...)
    if contract.workorder:
        wo_rel = (
            str(contract.workorder_path.relative_to(input_dir)).replace("\\", "/")
            if contract.workorder_path and input_dir in contract.workorder_path.parents
            else "figure-workorder.json"
        )
        units.extend(extract_json_units(contract.workorder, "W", wo_rel))

    # Extract provided SVG elements (S:#id) & inspect editability for smart auto-routing
    svg_inv: Optional[dict[str, Any]] = None
    svg_inv_path: Optional[Path] = None
    patch_starter_path: Optional[Path] = None
    for idx, rel in enumerate(inventory["svgs"]):
        pref = "S" if idx == 0 else f"S{idx + 1}"
        units.extend(extract_svg_units(input_dir / rel, pref, rel))

    if inventory["svgs"]:
        try:
            from .svgin import inspect_svg

            primary_svg_rel = str(contract.workorder.get("provided_svg") or inventory["svgs"][0])
            primary_svg = input_dir / primary_svg_rel
            if not primary_svg.is_file():
                primary_svg = input_dir / inventory["svgs"][0]
            svg_inv = inspect_svg(primary_svg)
            svg_inv_path = work_dir / "svg_inventory.json"
            svg_inv_path.write_text(json.dumps(svg_inv, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            svg_inv = None

    # Determine optimal workflow mode deterministically
    wo = contract.workorder
    has_editable_svg = bool(svg_inv and not svg_inv.get("is_raster_only"))
    has_raster_svg = bool(svg_inv and svg_inv.get("is_raster_only"))
    if has_editable_svg:
        case_mode = "provided_svg_patch"
        patch_starter_path = work_dir / "patch.txt"
        if not patch_starter_path.is_file():
            p_lines = [
                "# Byte-preserving SVG patch operations (one op per line; protect untouched IDs).",
                "# Exact syntax (do NOT inspect patch.py):",
                "#   protect <id1> <id2>",
                "#   set   <id> old=\"<exact_old>\" new=\"<new_text>\" @W:/required_edits",
                "#   style <id> fill=#HEX stroke=#HEX font-weight=bold @W:/required_edits",
                "#   move  <id> dx=10 dy=0 [reattach=true] @W:/required_edits",
                "#   attr  <id> name=<k> value=\"<v>\" @W:/required_edits",
                "#   remove <id> [old=\"...\"] @W:/required_edits",
                "#   swap-marker <conn_id> @W:/required_edits",
                "#   rebar <rect_id> baseline=<b0> old=<v0> new=<v1> [orientation=v|h] @W:/required_edits",
                "#   add   <new_id> tag=text text=\"...\" x=10 y=20 @W:/required_edits",
            ]
            prot = wo.get("protected_ids") or []
            if prot:
                p_lines.append("protect " + " ".join(str(x) for x in prot))
            # Pre-generate comment-guided stubs for workorder.required_edits using exact svg_inv text & shape geom
            inv_txt_map = {str(t.get("id") or ""): str(t.get("text") or "") for t in (svg_inv.get("texts") or [])}
            inv_shape_map = {str(s.get("id") or ""): s for s in (svg_inv.get("shapes") or []) if s.get("id")}
            req_eds = wo.get("required_edits")
            if isinstance(req_eds, list) and req_eds:
                p_lines.append("# Workorder required_edits stubs (verify values & uncomment or edit):")
                for r_i, item in enumerate(req_eds):
                    if not isinstance(item, dict):
                        continue
                    eid = str(item.get("id") or item.get("target") or item.get("element_id") or "").lstrip("#").strip()
                    op_s = str(item.get("op") or item.get("action") or "").strip().lower()
                    prop_s = str(item.get("property") or item.get("prop") or item.get("attr") or "").strip().lower()
                    def _esc_stub(val: Any) -> str:
                        s_v = re.sub(r"[\r\n]+", " ", str(val))
                        return s_v.replace("\\", "\\\\").replace('"', '\\"')

                    new_v = next((item[k] for k in ("new", "to", "after", "value", "new_text") if item.get(k) is not None), None)
                    old_v = next((item[k] for k in ("old", "from") if item.get(k) is not None), inv_txt_map.get(eid, ""))
                    if eid and op_s in ("swap-marker", "swap_marker", "flip-marker", "reverse-arrow", "reverse_arrow"):
                        p_lines.append(f"#   swap-marker {eid} @W:/required_edits/{r_i}")
                    elif eid and op_s in ("rebar", "rescale-bar", "rescale_bar", "resize-bar", "resize_bar", "scale-bar", "scale_bar"):
                        ori = str(item.get("orientation") or item.get("orient") or "v").strip().lower()
                        if item.get("baseline") is not None:
                            b0: Any = item["baseline"]
                        else:
                            sh_info = inv_shape_map.get(eid)
                            if isinstance(sh_info, dict) and sh_info.get("tag") == "rect":
                                if ori in ("h", "horizontal"):
                                    b0 = round(float(sh_info.get("x", 0.0)), 2)
                                else:
                                    b0 = round(float(sh_info.get("y", 0.0)) + float(sh_info.get("h", 0.0)), 2)
                            else:
                                b0 = "<svg_baseline_xy>"
                        ov_rb = old_v if (old_v is not None and str(old_v) != "") else 1
                        nv_rb = new_v if new_v is not None else 1
                        p_lines.append(f"#   rebar {eid} baseline={b0} old={ov_rb} new={nv_rb} orientation={ori} @W:/required_edits/{r_i}")
                    elif eid and op_s in ("move", "translate", "shift"):
                        dx_v = item["dx"] if item.get("dx") is not None else 0
                        dy_v = item["dy"] if item.get("dy") is not None else 0
                        ra = " reattach=true" if item.get("reattach") else ""
                        p_lines.append(f"#   move  {eid} dx={dx_v} dy={dy_v}{ra} @W:/required_edits/{r_i}")
                    elif eid and op_s in ("remove", "delete", "drop"):
                        p_lines.append(f"#   remove {eid} @W:/required_edits/{r_i}")
                    elif eid and (op_s in ("style", "set_style", "recolor") or prop_s in ("fill", "stroke", "stroke-width", "stroke_width", "font-weight", "font_weight", "font-size", "font_size", "opacity", "color", "font-family", "font_family")):
                        pk = "fill" if prop_s in ("", "color") else prop_s.replace("_", "-")
                        nv = new_v if new_v is not None else (item[pk] if item.get(pk) is not None else "")
                        nv_s = _esc_stub(nv)
                        if not nv_s or re.search(r"[\s(),;'\"]", str(nv)):
                            p_lines.append(f'#   style {eid} {pk}="{nv_s}" @W:/required_edits/{r_i}')
                        else:
                            p_lines.append(f"#   style {eid} {pk}={nv_s} @W:/required_edits/{r_i}")
                    elif eid and (op_s in ("attr", "set_attr") or (prop_s and prop_s not in ("text", "label"))):
                        ak = prop_s or str(item.get("name") or "data-value")
                        nv_esc = _esc_stub(new_v if new_v is not None else "")
                        p_lines.append(f'#   attr  {eid} name={ak} value="{nv_esc}" @W:/required_edits/{r_i}')
                    elif eid and (op_s in ("set", "set_text", "rename", "relabel", "replace", "") and prop_s in ("", "text", "label") and new_v is not None and not str(new_v).startswith("#")):
                        p_lines.append(f'#   set   {eid} old="{_esc_stub(old_v)}" new="{_esc_stub(new_v)}" @W:/required_edits/{r_i}')
            p_lines.append("# Detected live <text> IDs (workorder-mentioned first; full list in svg_inventory.json):")
            wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + contract.task_text).lower()
            named_texts_p = [t for t in (svg_inv.get("texts") or []) if str(t.get("id") or "").strip()]
            texts_sorted = sorted(
                named_texts_p,
                key=lambda t: (0 if (t["id"].lower() in wo_blob or (len(t["text"]) >= 2 and t["text"].lower() in wo_blob)) else 1, t["id"]),
            )
            for t in texts_sorted[:18]:
                p_lines.append(f"#   #{t['id']}: \"{t['text'][:70]}\"")
            inv_markers = svg_inv.get("markers") or []
            if inv_markers:
                m_list = ", ".join(m["id"] for m in inv_markers[:12])
                p_lines.append(f"# Detected <marker> IDs ({len(inv_markers)}): {m_list}")
            inv_conns = [c for c in (svg_inv.get("connectors") or []) if c.get("id")]
            if inv_conns:
                conns_sorted = sorted(
                    inv_conns,
                    key=lambda c: (
                        0 if str(c["id"]).lower() in wo_blob else 1,
                        0 if (c.get("marker_start") or c.get("marker_end")) else 1,
                        str(c["id"]),
                    ),
                )
                p_lines.append(f"# Detected connectors ({len(inv_conns)}, marked/mentioned first):")
                for cn in conns_sorted[:8]:
                    ms = f" ms={cn['marker_start']}" if cn.get("marker_start") else ""
                    me = f" me={cn['marker_end']}" if cn.get("marker_end") else ""
                    p_lines.append(f"#   #{cn['id']} ({cn['tag']}) {cn['start']}->{cn['end']}{ms}{me}")
            inv_shapes = [s for s in (svg_inv.get("shapes") or []) if s.get("id")]
            if inv_shapes:
                shapes_sorted = sorted(
                    inv_shapes,
                    key=lambda s: (
                        0 if str(s["id"]).lower() in wo_blob else 1,
                        0 if s.get("data-value") else 1,
                        str(s["id"]),
                    ),
                )
                p_lines.append(f"# Detected shapes ({len(inv_shapes)}, data-value/mentioned first):")
                for sh in shapes_sorted[:8]:
                    dv = f" data-value={sh['data-value']}" if sh.get("data-value") else ""
                    fl = f" fill={sh['fill']}" if sh.get("fill") else ""
                    p_lines.append(f"#   #{sh['id']} ({sh['tag']}) ({sh['x']},{sh['y']},{sh['w']}x{sh['h']}){fl}{dv}")
            patch_starter_path.write_text("\n".join(p_lines) + "\n", encoding="utf-8")
    elif (
        str(wo.get("mode", "")).lower() == "raster_rebuild"
        or bool(wo.get("source_raster"))
        or has_raster_svg
        or (inventory["rasters"] and (wo.get("required_edits") or wo.get("edit_request")))
    ):
        case_mode = "raster_rebuild"
    elif table_metas and any(m.get("row_count", 0) > 0 for m in table_metas):
        case_mode = "schematic_plus_data"
    elif wo.get("edit_request"):
        case_mode = "locked_edit_v2"
    else:
        case_mode = "schematic_generate"

    if not any(u.kind in ("pdf", "text", "table", "svg") for u in units):
        missing_material.append({
            "source": str(input_dir),
            "reason": "No readable text, table, or SVG source units found in /input",
            "impact": "Cannot ground claims from primary material; mark missing items as gap lines",
        })

    ranked = retrieve_target_evidence(units, contract, top_k=65)

    # Render up to 6 target-figure PDF page previews (150 DPI) + 200 DPI tight figure crops across ALL PDFs
    source_page_entries: list[dict[str, Any]] = []
    if tools["python_modules"]["fitz"]["available"] and pdfs_ordered:
        try:
            fig_re_pg = _compile_fig_ref_regex(wo, contract)
            per_pdf_pages: dict[str, list[int]] = {rel: [] for rel in pdfs_ordered}
            for pool in (ranked[:40], units):
                for u in pool:
                    if u.kind == "pdf" and u.source_file in per_pdf_pages and u.page > 0 and u.is_caption:
                        if fig_re_pg is None or fig_re_pg.search(u.text) or fig_re_pg.search(u.fig_ref):
                            if u.page not in per_pdf_pages[u.source_file]:
                                per_pdf_pages[u.source_file].append(u.page)
            # Round-robin across all PDFs in pdfs_ordered so secondary/supplementary PDFs are never starved
            max_sp_pages = 2 if (case_mode == "provided_svg_patch" and fig_re_pg is None) else 6
            cand_pairs: list[tuple[str, int]] = []
            max_len = max((len(v) for v in per_pdf_pages.values()), default=0)
            for idx_p in range(max_len):
                for rel in pdfs_ordered:
                    plist = per_pdf_pages[rel]
                    if idx_p < len(plist):
                        cand_pairs.append((rel, plist[idx_p]))
                        if len(cand_pairs) >= max_sp_pages:
                            break
                if len(cand_pairs) >= max_sp_pages:
                    break
            if not cand_pairs and fig_re_pg is not None:
                # Fallback: top ranked PDF pages mentioning target figure when caption formatting was unusual
                seen_fb: set[tuple[str, int]] = set()
                for u in ranked[:12]:
                    if u.kind == "pdf" and u.source_file in per_pdf_pages and u.page > 0:
                        if fig_re_pg.search(u.text) or fig_re_pg.search(u.fig_ref):
                            pair = (u.source_file, u.page)
                            if pair not in seen_fb:
                                seen_fb.add(pair)
                                cand_pairs.append(pair)
                                if len(cand_pairs) >= 2:
                                    break
            if cand_pairs:
                import fitz  # type: ignore

                sp_dir = work_dir / "source_pages"
                sp_dir.mkdir(parents=True, exist_ok=True)
                t_sp0 = time.time()
                stem_map: dict[str, str] = {}
                used_stems: set[str] = set()
                for rel in pdfs_ordered:
                    base_st = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(rel).stem).strip("_")[:32] or "doc"
                    cand_st = base_st
                    suf_i = 2
                    while cand_st in used_stems:
                        cand_st = f"{base_st[:28]}_{suf_i}"
                        suf_i += 1
                    used_stems.add(cand_st)
                    stem_map[rel] = cand_st

                # Iterate in true round-robin order using a per-PDF open-doc cache & per-item error isolation
                docs_cache: dict[str, Any] = {}
                failed_pdfs: set[str] = set()
                try:
                    for rel, pno in cand_pairs[:max_sp_pages]:
                        if (time.time() - t_sp0) > 8.0:
                            break
                        if rel in failed_pdfs:
                            continue
                        doc_p = docs_cache.get(rel)
                        if doc_p is None:
                            try:
                                doc_p = fitz.open(str(input_dir / rel))
                                docs_cache[rel] = doc_p
                            except Exception:
                                failed_pdfs.add(rel)
                                continue
                        if not (1 <= pno <= len(doc_p)):
                            continue
                        try:
                            st_name = stem_map[rel]
                            page_obj = doc_p[pno - 1]
                            p_max_pt = max(float(page_obj.rect.width), float(page_obj.rect.height), 1.0)
                            page_dpi = min(150, max(36, int((2800.0 * 72.0) / p_max_pt)))
                            pix = page_obj.get_pixmap(dpi=page_dpi)
                            out_png = sp_dir / f"{st_name}_p{pno}.png"
                            pix.save(str(out_png))
                            ent: dict[str, Any] = {
                                "pdf": rel,
                                "page": pno,
                                "page_png": f"source_pages/{out_png.name}",
                            }
                            try:
                                bbox = _detect_figure_bbox(page_obj, fig_re_pg)
                                if bbox is not None:
                                    bw = max(1.0, bbox[2] - bbox[0])
                                    bh = max(1.0, bbox[3] - bbox[1])
                                    crop_dpi = min(200, max(36, int((3600.0 * 72.0) / max(bw, bh))))
                                    cpix = page_obj.get_pixmap(clip=fitz.Rect(*bbox), dpi=crop_dpi)
                                    crop_png = sp_dir / f"{st_name}_p{pno}_crop.png"
                                    cpix.save(str(crop_png))
                                    ent["crop_png"] = f"source_pages/{crop_png.name}"
                                    ent["box_display_pt"] = list(bbox)
                            except Exception:
                                pass
                            source_page_entries.append(ent)
                        except Exception:
                            continue
                finally:
                    for _d in docs_cache.values():
                        try:
                            _d.close()
                        except Exception:
                            pass
        except Exception:
            pass

    # Save machine artifacts in /app/work
    tools_path = work_dir / "tools.json"
    tools_path.write_text(json.dumps(tools, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    units_path = work_dir / "evidence_units.json"
    units_path.write_text(
        json.dumps([u.to_dict() for u in units], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Merge top-level workorder export fields with nested wo["export"] (nested takes precedence)
    wo_exp_brief: dict[str, Any] = {}
    for top_k, dst_k in (
        ("target_width_mm", "width_mm"),
        ("width_mm", "width_mm"),
        ("max_height_mm", "max_height_mm"),
        ("dpi", "dpi"),
        ("font_family", "font"),
        ("font", "font"),
        ("formats", "formats"),
        ("journal_preset", "journal_preset"),
        ("color_mode", "color_mode"),
    ):
        if wo.get(top_k) is not None and dst_k not in wo_exp_brief:
            wo_exp_brief[dst_k] = wo[top_k]
    if isinstance(wo.get("export"), dict):
        for ek, ev in wo["export"].items():
            if ev is not None:
                wo_exp_brief[ek] = ev

    _SI_SINGLE_LETTERS = frozenset({"C", "V", "K", "A", "W", "M", "S", "L", "J", "N", "F", "H", "P", "T", "G"})

    def _strip_excel_disambig(cname: str, col_letter: str = "", dup_stems: Optional[set[str]] = None) -> str:
        s = str(cname or "").strip()
        if col_letter:
            stripped = re.sub(rf"\s+\({re.escape(col_letter)}\)\s*$", "", s).strip()
            if stripped != s:
                if col_letter not in _SI_SINGLE_LETTERS or (dup_stems is not None and stripped.lower() in dup_stems):
                    return stripped
        return s

    def _is_err_col_name(cname: str, col_letter: str = "", dup_stems: Optional[set[str]] = None) -> bool:
        s = _strip_excel_disambig(cname, col_letter, dup_stems)
        if re.search(
            r"[A-Za-z0-9\u4e00-\u9fff%)）]\s*(?:±|\+/-|\+-)\s*(?:sd|sem|se|std\.?\s*dev\.?|std\.?\s*err\.?|standard\s+dev(?:iation)?|standard\s+err(?:or)?|err(?:or)?|(?:95%\s*)?ci|标准差|误差)",
            s,
            re.IGNORECASE,
        ):
            return False
        if re.search(r"(?:^|\b)(?:err|error|sem|std\.?\s*err|std\.?\s*dev|stdev|s\.d\.|s\.e\.)(?:\b|\.)", s, re.IGNORECASE):
            return True
        # Require uppercase SD / SE so chemical element "Se" (Selenium) is never misclassified as error
        return bool(re.search(r"(?:^|[\s_(\[/\-])(?:SD|SE)(?:$|[\s_)\]/.,\-])", s))

    def _extract_unit_tag(cname: str, col_letter: str = "", dup_stems: Optional[set[str]] = None) -> str:
        s = _strip_excel_disambig(cname, col_letter, dup_stems)
        ms = re.findall(r"\(([^()]{1,24})\)", s)
        return re.sub(r"\s+", "", ms[-1]).lower() if ms else ""

    def _safe_xlabel(col_name: str) -> str:
        s = str(col_name or "").replace('"', "'").strip()
        if re.match(r"^(?:col_[A-Z]{1,3}|col[_\s]+\d+|unnamed.*)$", s, re.IGNORECASE):
            return "Category"
        return s[:36]

    def _make_panel_snippet(
        tm_obj: dict[str, Any],
        blk_obj: dict[str, Any],
        data_id: str,
        panel_ltr: str,
        grid_at: str,
    ) -> tuple[str, str]:
        bcols = list(blk_obj.get("columns_raw") or [])
        cletters = blk_obj.get("col_letters") if isinstance(blk_obj.get("col_letters"), dict) else {}
        raw_stems = [
            re.sub(rf"\s+\({re.escape(str(cletters.get(c, '')))}\)\s*$", "", str(c or "").strip()).strip().lower()
            if cletters.get(c)
            else str(c or "").strip().lower()
            for c in bcols[1:]
        ]
        dup_stems = {st for st in raw_stems if raw_stems.count(st) >= 2}
        base_names = [_strip_excel_disambig(c, str(cletters.get(c, "")), dup_stems).lower() for c in bcols[1:]]
        has_dup_hdr = len(base_names) != len(set(base_names))
        use_letters = has_dup_hdr and all(cletters.get(c) for c in bcols[:6])
        x_tok = cletters.get(bcols[0], bcols[0]) if use_letters else bcols[0]
        # Pair each value column ONLY with its immediately adjacent error column; never mix distinct units on one Y axis
        paired: list[tuple[str, Optional[str]]] = []
        ci = 1
        base_unit = ""
        while ci < len(bcols):
            cn = bcols[ci]
            cl = str(cletters.get(cn, ""))
            if _is_err_col_name(cn, cl, dup_stems):
                ci += 1
                continue
            ut = _extract_unit_tag(cn, cl, dup_stems)
            if not base_unit and ut:
                base_unit = ut
            elif ut and base_unit and ut != base_unit:
                ci += 1
                continue
            adj_err = (
                bcols[ci + 1]
                if (ci + 1 < len(bcols) and _is_err_col_name(bcols[ci + 1], str(cletters.get(bcols[ci + 1], "")), dup_stems))
                else None
            )
            paired.append((cn, adj_err))
            ci += 2 if adj_err is not None else 1
            if len(paired) >= 4:
                break
        if not paired and len(bcols) >= 2:
            paired = [(bcols[1], None)]
        sel_vals = [v for v, _ in paired]
        all_have_err = bool(paired) and all(e is not None for _, e in paired)
        sel_errs = [e for _, e in paired if e is not None] if all_have_err else []
        y_tok = ",".join(cletters.get(c, c) if use_letters else c for c in sel_vals)
        err_tok = ",".join(cletters.get(c, c) if use_letters else c for c in sel_errs)
        err_part = f' err="{err_tok}"' if err_tok else ""
        log_part = " scale=log" if blk_obj.get("suggest_log") else ""
        at_part = f" at={grid_at}" if grid_at else ""
        yl_raw = str(blk_obj.get("shared_y_label") or sel_vals[0]).replace('"', "'")[:48]
        xl_raw = _safe_xlabel(bcols[0])
        ttl_raw = str(blk_obj.get("title") or blk_obj.get("sheet") or sel_vals[0]).replace('"', "'")[:48]
        chart_t = "bar" if len(sel_vals) <= 2 and blk_obj.get("rows", 0) <= 6 else "line"
        max_r_ref = min(max(1, int(blk_obj.get("rows", 1) or 1)), 40)
        d_line = (
            f'data {data_id} file="{tm_obj["file"]}" sheet="{blk_obj["sheet"]}" cols="{blk_obj["cols"]}" '
            f'key="{x_tok}" value="{y_tok}"{err_part} unit="" map=fill legend="{ttl_raw}"'
        )
        p_line = (
            f'panel {panel_ltr} chart={chart_t} data={data_id} x="{x_tok}" y="{y_tok}"{err_part}'
            f'{log_part}{at_part} unit="" xlabel="{xl_raw}" ylabel="{yl_raw}" title="{ttl_raw}" '
            f'@{blk_obj["prefix"]}:r1-r{max_r_ref}'
        )
        return d_line, p_line

    # Write full evidence brief to /app/work/brief_full.md and compact <= 7,400 B version to /app/work/brief.md
    hdr_common = [
        f"# Scan Brief: {contract.case_id}",
        f"- Mode: `{case_mode}` | Kind: `{wo.get('figure_kind') or contract.raw_case.get('figure_kind') or 'mechanism'}` | Target: `{wo.get('figure_id') or 'unspecified'}`",
        f"- Contract: `{contract.shape}` | Required fields: `{', '.join(contract.required_fields)}`",
        f"- Export spec: `{json.dumps(wo_exp_brief, ensure_ascii=False) if wo_exp_brief else 'default (double=180mm, 300 DPI, SVG+PNG+PDF, RGB)'}`",
        f"- Sources: pdfs={inventory['pdfs']} tables={inventory['tables']} svgs={inventory['svgs']} rasters={inventory['rasters']}",
        f"- Units: {len(units)} total | {len(ranked)} ranked",
    ]
    full_lines = list(hdr_common)
    compact_lines = list(hdr_common)
    if source_page_entries:
        sp_full_parts = []
        for ent in source_page_entries:
            if ent.get("crop_png"):
                sp_full_parts.append(f"{ent['page_png']} | crop={ent['crop_png']} box_display_pt={ent['box_display_pt']}")
            else:
                sp_full_parts.append(ent["page_png"])
        full_lines.append("- Target PDF page/crop previews: " + "; ".join(sp_full_parts))
        sp_cmp_parts = []
        for ent in source_page_entries[:3]:
            if ent.get("crop_png"):
                sp_cmp_parts.append(f"{ent['page_png']} (crop: {ent['crop_png']} box_display_pt={ent['box_display_pt']})")
            else:
                sp_cmp_parts.append(ent["page_png"])
        more_sp = f" (+{len(source_page_entries) - 3} in brief_full.md)" if len(source_page_entries) > 3 else ""
        compact_lines.append("- Target PDF previews: " + "; ".join(sp_cmp_parts) + more_sp)

    has_req_elems = bool(isinstance(wo.get("required_elements"), list) and wo["required_elements"])
    if contract.task_text.strip():
        full_lines.extend(["", "## Task Instructions (`task.md`)"])
        t_all = contract.task_text.strip().splitlines()
        full_lines.extend(t_all[:120])
        compact_lines.extend(["", "## Task (`task.md`)"])
        t_lim = 24 if has_req_elems else 48
        t_cap_b = 1800 if has_req_elems else 2600
        t_bytes = 0
        t_shown = 0
        for tln in t_all[:t_lim]:
            clipped = tln[:180] + ("..." if len(tln) > 180 else "")
            cb = len((clipped + "\n").encode("utf-8"))
            if t_bytes + cb > t_cap_b:
                break
            compact_lines.append(clipped)
            t_bytes += cb
            t_shown += 1
        if len(t_all) > t_shown:
            compact_lines.append(f"*(+{len(t_all) - t_shown} more lines in brief_full.md)*")

    full_lines.extend(["", "## Work Order Requirements"])
    compact_lines.extend(["", "## Work Order Requirements"])
    _reqs_raw = wo.get("required_elements")
    reqs_all = _reqs_raw if isinstance(_reqs_raw, list) else []
    req_bytes = 0
    req_shown = 0
    for idx_r, req in enumerate(reqs_all, 1):
        full_lines.append(f"{idx_r}. {req}")
    for idx_r, req in enumerate(reqs_all, 1):
        rs = str(req)
        r_ln = f"{idx_r}. {rs[:140]}" + ("..." if len(rs) > 140 else "")
        rb = len((r_ln + "\n").encode("utf-8"))
        if req_bytes + rb <= 1600 or req_shown < 6:
            compact_lines.append(r_ln)
            req_bytes += rb
            req_shown += 1
        else:
            break
    if len(reqs_all) > req_shown:
        compact_lines.append(f"*(+{len(reqs_all) - req_shown} more required_elements in brief_full.md)*")
    if wo.get("edit_request"):
        er_raw = wo["edit_request"]
        er_json = json.dumps(er_raw, ensure_ascii=False)
        full_lines.append(f"- Edit request (`W:/edit_request`): {er_json}")
        compact_lines.append(
            f"- Edit request (`W:/edit_request`): {er_json[:620]}"
            + ("... (full in brief_full.md)" if len(er_json) > 620 else "")
        )
        er_str = er_json.lower()
        is_node_locked = (
            (isinstance(er_raw, dict) and str(er_raw.get("mode", "")).lower() == "locked_edit_v2")
            or (
                any(k in er_str for k in ("rename", "relabel", "recolor", "retype", "locked_edit_v2", "重命名", "更名"))
                and not re.search(r"(?:from\s+-?\d+(?:\.\d+)?\s+to\s+-?\d|改为\s*-?\d|row_key|data_update|table)", er_str)
            )
        )
        if is_node_locked:
            note_ed = "  - **Auto handling**: add `edit rename|recolor|retype|relabel <node_id> \"<new>\" @W:/edit_request`; `fig.py build` locks v1 coords -> `versions/v2.svg` + `before_after.png`."
            full_lines.append(note_ed)
            compact_lines.append(note_ed)
        elif table_metas:
            note_ed = "  - **Auto handling**: numeric table updates run **AUTOMATICALLY** in `fig.py build` (`versions/v2_data_update.svg` + `before_after.png`). Do NOT add an `edit` line or edit `/input`."
            full_lines.append(note_ed)
            compact_lines.append(note_ed)
    if isinstance(wo.get("required_edits"), list) and wo["required_edits"]:
        re_json = json.dumps(wo["required_edits"], ensure_ascii=False)
        full_lines.append(f"- Provided SVG edits (`W:/required_edits`): {re_json}")
        full_lines.append(f"- Protected SVG IDs: {wo.get('protected_ids', [])}")
        compact_lines.append(f"- Provided SVG edits (`W:/required_edits`, {len(wo['required_edits'])} items): {re_json[:480]}" + ("... (see patch.txt / brief_full.md)" if len(re_json) > 480 else ""))
        compact_lines.append(f"- Protected SVG IDs: {wo.get('protected_ids', [])}")

    wo_task_blob = (contract.task_text + " " + json.dumps(wo, ensure_ascii=False) + " " + " ".join(inventory["texts"])).lower()
    if any(kw in wo_task_blob for kw in ("conflict", "contradict", "discrepanc", "missing", "unavailable", "memo", "note", "冲突", "矛盾", "缺失", "未提供")):
        gap_hint = '- Exception hint: `gap conflict about=<id> note="A vs B" @<s1>,<s2>` | `gap missing about=<id> note="missing source" @W:/...`'
        full_lines.append(gap_hint)
        compact_lines.append(gap_hint)

    top_ranked_blocks: dict[str, dict[str, Any]] = {}
    snippet_pairs: list[tuple[str, str]] = []
    if table_metas:
        full_lines.extend(["", "## Data Tables (for `data` / `panel` / `calc` binding)"])
        compact_lines.extend(["", "## Data Tables & Copy-Paste Hints"])
        brief_fig_re = _compile_fig_ref_regex(wo, contract)
        brief_sub_re = _compile_subpanel_regex(wo, contract)
        brief_qterms = _tokenize_query(
            " ".join(_workorder_items(wo, contract.task_text))
            + " "
            + " ".join(u.text for u in ranked[:8] if u.kind in ("pdf", "text"))
        )
        all_cand_blocks: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for tm in table_metas:
            sheets_all = tm.get("sheets") or []
            sh_full = f" sheets={sheets_all}" if sheets_all else ""
            if len(sheets_all) > 8:
                sh_short = f" sheets={sheets_all[:8]} (+{len(sheets_all) - 8} more)"
            elif sheets_all:
                sh_short = f" sheets={sheets_all}"
            else:
                sh_short = ""
            full_lines.append(f"- `{tm['id']}` file=`{tm['file']}` ({tm['row_count']} rows{sh_full}) columns={tm['columns']}")
            compact_lines.append(f"- `{tm['id']}` file=`{tm['file']}` ({tm['row_count']} rows{sh_short}) cols={tm['columns'][:8]}")
            if tm.get("blocks"):
                def _blk_rank(b: dict[str, Any]) -> tuple[int, int, int, int]:
                    hdr_blob = f"{b.get('sheet', '')} {b.get('title', '')} {b.get('shared_y_label', '')}"
                    blob = f"{hdr_blob} {' '.join(b.get('headers') or [])} {' '.join(b.get('sample_keys') or [])}".lower()
                    s_hit = 0 if (brief_sub_re is not None and brief_sub_re.search(hdr_blob)) else 1
                    f_hit = 0 if (brief_fig_re is not None and brief_fig_re.search(hdr_blob)) else 1
                    q_hits = sum(1 for t in brief_qterms if t in blob)
                    return (s_hit, f_hit, -q_hits, 0)

                ranked_blks = sorted(tm["blocks"], key=_blk_rank)
                if ranked_blks:
                    top_ranked_blocks[tm["id"]] = ranked_blks[0]
                    for rb in ranked_blks[:4]:
                        if len(rb.get("columns_raw") or []) >= 2 and rb.get("rows", 0) > 0:
                            all_cand_blocks.append((tm, rb))
                for b_i, blk in enumerate(ranked_blks[:40]):
                    ttl = f' title="{blk["title"]}"' if blk.get("title") else ""
                    yl = f' y_label="{blk["shared_y_label"]}"' if blk.get("shared_y_label") else ""
                    sk = f" keys={blk['sample_keys'][:5]}" if blk.get("sample_keys") else ""
                    log_tag = " [log-span]" if blk.get("suggest_log") else ""
                    bline = (
                        f"  - block `{blk['prefix']}` sheet=`{blk['sheet']}` cols=`{blk['cols']}`"
                        f"{ttl}{yl} ({blk['rows']} rows){log_tag} headers={blk['headers']}{sk}"
                    )
                    full_lines.append(bline)
                    if b_i < 4:
                        compact_lines.append(bline[:240])
                    if b_i < 2 and blk.get("preview"):
                        for bpv in blk["preview"][:1]:
                            full_lines.append(f"    * {bpv}")
                            compact_lines.append(f"    * {bpv[:120]}")
                if len(ranked_blks) > 4:
                    compact_lines.append(f"  *(+{len(ranked_blks) - 4} more blocks in brief_full.md)*")
            else:
                for sd in tm.get("sheet_details", [])[1:6]:
                    full_lines.append(f"  - sheet `{sd['sheet']}` (`{sd['prefix']}`: {sd['rows']} rows) columns={sd['columns'][:8]}")
                for pv_i, pv in enumerate(tm.get("preview", [])):
                    full_lines.append(f"  - {pv}")
                    if pv_i < 2:
                        compact_lines.append(f"  - {pv[:130]}")
        # Keep up to 4 copy-paste snippets inline in brief.md so multi-panel hints stay visible without reading brief_full.md
        n_snips_full = min(4, len(all_cand_blocks))
        n_snips_cmp = n_snips_full
        if n_snips_full >= 1:
            full_lines.append("```text")
            compact_lines.append("```text")
            for s_i, (tm_o, blk_o) in enumerate(all_cand_blocks[:n_snips_full]):
                did = tm_o["id"] if (n_snips_cmp == 1 and s_i == 0) else f"D{s_i + 1}"
                pltr = chr(ord("b") + s_i)
                if n_snips_full == 1:
                    gat = ""
                else:
                    r_g = (s_i // 2) + 1
                    c_g = (s_i % 2) + 1
                    gat = f"{r_g},{c_g}-{c_g}"
                dl, pl = _make_panel_snippet(tm_o, blk_o, did, pltr, gat)
                snippet_pairs.append((dl, pl))
                full_lines.extend([dl, pl])
                if s_i < n_snips_cmp:
                    compact_lines.extend([dl, pl])
            full_lines.append("```")
            compact_lines.append("```")
            if n_snips_full > n_snips_cmp:
                compact_lines.append(f"*(+{n_snips_full - n_snips_cmp} more panel snippets in brief_full.md)*")
        elif table_metas:
            compact_lines.append("```text")
            for s_i, tm_o in enumerate(table_metas[:2]):
                cols_o = tm_o.get("columns") or []
                if len(cols_o) >= 2 and tm_o.get("row_count", 0) > 0:
                    pltr = chr(ord("b") + s_i)
                    xl_c = _safe_xlabel(cols_o[0])
                    max_r_csv = min(max(1, int(tm_o["row_count"])), 200)
                    val_col_c = next((c for c in cols_o[1:] if not _is_err_col_name(c)), cols_o[1])
                    val_idx_c = cols_o.index(val_col_c) if val_col_c in cols_o else 1
                    err_col_c = ""
                    if val_idx_c + 1 < len(cols_o) and _is_err_col_name(cols_o[val_idx_c + 1]):
                        err_col_c = cols_o[val_idx_c + 1]
                    else:
                        err_col_c = next((c for c in cols_o[1:] if c != val_col_c and _is_err_col_name(c)), "")
                    err_frag_c = f' err="{err_col_c}"' if err_col_c else ""
                    compact_lines.append(f'data {tm_o["id"]} file="{tm_o["file"]}" key="{cols_o[0]}" value="{val_col_c}"{err_frag_c} unit="" map=fill legend="{val_col_c}"')
                    compact_lines.append(f'panel {pltr} chart=bar data={tm_o["id"]} x="{cols_o[0]}" y="{val_col_c}"{err_frag_c} unit="" xlabel="{xl_c}" ylabel="{val_col_c}" title="{val_col_c}" @{tm_o["id"]}:r1-r{max_r_csv}')
            compact_lines.append("```")

    if svg_inv:
        sv_cnt = svg_inv.get("counts") or {}
        n_m = sv_cnt.get("markers", len(svg_inv.get("markers") or []))
        n_g = sv_cnt.get("groups", len(svg_inv.get("groups") or []))
        n_c = sv_cnt.get("connectors", len(svg_inv.get("connectors") or []))
        n_s = sv_cnt.get("shapes", len(svg_inv.get("shapes") or []))
        inv_hdr = (
            f"## Provided SVG Inventory (`{svg_inv_path.name if svg_inv_path else 'svg_inventory.json'}`): "
            f"size={svg_inv.get('width', '')}x{svg_inv.get('height', '')} vb={svg_inv.get('viewBox') or 'none'} "
            f"live_texts={len(svg_inv.get('texts', []))} markers={n_m} groups={n_g} connectors={n_c} shapes={n_s} "
            f"raster_only={svg_inv.get('is_raster_only')}"
        )
        full_lines.extend(["", inv_hdr])
        wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + contract.task_text).lower()

        named_texts_b = [t for t in (svg_inv.get("texts") or []) if str(t.get("id") or "").strip()]
        texts_pri = sorted(
            named_texts_b,
            key=lambda t: (0 if (t["id"].lower() in wo_blob or (len(t["text"]) >= 2 and t["text"].lower() in wo_blob)) else 1, t["id"]),
        )
        markers_all = svg_inv.get("markers") or []
        groups_pri = sorted(
            svg_inv.get("groups") or [],
            key=lambda g: (0 if str(g.get("id", "")).lower() in wo_blob else 1, str(g.get("id", ""))),
        )
        conns_pri = sorted(
            [c for c in (svg_inv.get("connectors") or []) if c.get("id")],
            key=lambda c: (
                0 if str(c["id"]).lower() in wo_blob else 1,
                0 if (c.get("marker_start") or c.get("marker_end")) else 1,
                str(c["id"]),
            ),
        )
        shapes_pri = sorted(
            [s for s in (svg_inv.get("shapes") or []) if s.get("id")],
            key=lambda s: (
                0 if str(s["id"]).lower() in wo_blob else 1,
                0 if s.get("data-value") else 1,
                str(s["id"]),
            ),
        )

        # Full inventory into brief_full.md
        for t in texts_pri[:80]:
            full_lines.append(f"- `S:#{t['id']}`: \"{t['text']}\" (x={t.get('x', 0):.0f}, y={t.get('y', 0):.0f})")
        if markers_all:
            full_lines.append("- Markers: " + ", ".join(f"`#{m['id']}`(orient={m.get('orient', '')})" for m in markers_all[:60]))
        if groups_pri:
            full_lines.append("- Groups: " + ", ".join(f"`#{g['id']}`({g.get('children', 0)})" for g in groups_pri[:60]))
        for cn in conns_pri[:80]:
            ms = f" ms={cn['marker_start']}" if cn.get("marker_start") else ""
            me = f" me={cn['marker_end']}" if cn.get("marker_end") else ""
            st = f" stroke={cn['stroke']}" if cn.get("stroke") else ""
            full_lines.append(f"- Conn `S:#{cn['id']}` ({cn['tag']}): {cn['start']}->{cn['end']}{ms}{me}{st}")
        for sh in shapes_pri[:80]:
            dv = f" data-value={sh['data-value']}" if sh.get("data-value") else ""
            fl = f" fill={sh['fill']}" if sh.get("fill") else ""
            full_lines.append(f"- Shape `S:#{sh['id']}` ({sh['tag']}): ({sh['x']},{sh['y']},{sh['w']}x{sh['h']}){fl}{dv}")

        # Compact inventory into brief.md strictly capped <= 2,400 UTF-8 bytes
        svg_cmp_lines: list[str] = ["", inv_hdr]
        svg_cmp_b = sum(len((ln + "\n").encode("utf-8")) for ln in svg_cmp_lines)

        def _add_svg_cmp(line_s: str) -> bool:
            nonlocal svg_cmp_b
            b = len((line_s + "\n").encode("utf-8"))
            if svg_cmp_b + b > 2400:
                return False
            svg_cmp_lines.append(line_s)
            svg_cmp_b += b
            return True

        for t in texts_pri[:16]:
            t_str = f"- `S:#{t['id']}`: \"{t['text']}\" (x={t.get('x', 0):.0f}, y={t.get('y', 0):.0f})"
            if not _add_svg_cmp(t_str[:135]):
                break
        if markers_all:
            m_str = "- Markers: " + ", ".join(f"`#{m['id']}`" for m in markers_all[:10])
            if len(markers_all) > 10:
                m_str += f" (+{len(markers_all) - 10})"
            _add_svg_cmp(m_str[:160])
        if groups_pri:
            g_str = "- Groups: " + ", ".join(f"`#{g['id']}`({g.get('children', 0)})" for g in groups_pri[:8])
            if len(groups_pri) > 8:
                g_str += f" (+{len(groups_pri) - 8})"
            _add_svg_cmp(g_str[:160])
        for cn in conns_pri[:6]:
            ms = f" ms={cn['marker_start']}" if cn.get("marker_start") else ""
            me = f" me={cn['marker_end']}" if cn.get("marker_end") else ""
            st = f" stroke={cn['stroke']}" if cn.get("stroke") else ""
            c_str = f"- Conn `S:#{cn['id']}` ({cn['tag']}): {cn['start']}->{cn['end']}{ms}{me}{st}"
            if not _add_svg_cmp(c_str[:150]):
                break
        for sh in shapes_pri[:6]:
            dv = f" val={sh['data-value']}" if sh.get("data-value") else ""
            fl = f" fill={sh['fill']}" if sh.get("fill") else ""
            s_str = f"- Shape `S:#{sh['id']}` ({sh['tag']}): ({sh['x']},{sh['y']},{sh['w']}x{sh['h']}){fl}{dv}"
            if not _add_svg_cmp(s_str[:150]):
                break
        compact_lines.extend(svg_cmp_lines)

    full_lines.extend(["", "## Ranked Evidence Units (cite by ID after @)"])
    for u in ranked:
        full_lines.append(f"- `{u.id}` ({u.source_file}, {u.locator}): {u.text}")
    brief_full_path = work_dir / "brief_full.md"
    brief_full_path.write_text("\n".join(full_lines) + "\n", encoding="utf-8")

    # Fill remaining byte budget of compact brief.md (strictly <= 7,400 UTF-8 bytes so 8,192 B tools never truncate it!)
    # Round-robin interleave 4 strata (caption/fig, abstract p.1, perturbation/LOF, general ranked) so perturbation
    # and target-figure sentences are NEVER starved out by linear tail truncation!
    _BRIEF_MAX_BYTES = 7400
    footer_note = f"\n*(Full {len(ranked)} units & all blocks in `brief_full.md`; search via `fig.py find TERMS`.)*\n"
    footer_b = len(footer_note.encode("utf-8"))
    compact_lines.extend(["", "## Ranked Evidence Units (stratified subset; cite by ID after @)"])
    base_text = "\n".join(compact_lines)
    # If table/snippet dump leaves < 2,400 B for evidence on non-patch cases, drop verbose preview bullets evenly first
    base_bytes_len = len(base_text.encode("utf-8"))
    if case_mode != "provided_svg_patch" and ranked and (_BRIEF_MAX_BYTES - footer_b - base_bytes_len) < 2400:
        slim_cl: list[str] = []
        cur_total_b = base_bytes_len
        for ln in compact_lines:
            if ln.startswith("    * ") and (_BRIEF_MAX_BYTES - footer_b - cur_total_b) < 2600:
                cur_total_b -= len(ln.encode("utf-8")) + 1
                continue
            slim_cl.append(ln)
        base_text = "\n".join(slim_cl)
    b_cap: list[EvidenceUnit] = []
    b_abs: list[EvidenceUnit] = []
    b_pert: list[EvidenceUnit] = []
    b_gen: list[EvidenceUnit] = []
    for u in ranked:
        low_u = u.text.lower()
        if getattr(u, "is_caption", False) or re.match(r"^(?:(?:extended\s+data\s+|supplementary\s+)?(?:fig(?:ure)?\.?|scheme)\s*s?\d|(?:补充|附)?图\s*s?\d)", u.text.strip(), re.I):
            b_cap.append(u)
        elif any(pc in low_u for pc in _PERTURB_CUES):
            b_pert.append(u)
        elif u.page == 1 and u.kind in ("pdf", "text"):
            b_abs.append(u)
        else:
            b_gen.append(u)
    interleaved: list[EvidenceUnit] = []
    seen_iv: set[str] = set()
    # Preserve page-1 abstract core mechanism sentences & target captions alongside perturbation cues
    buckets = (b_cap, b_abs, b_pert, b_abs, b_gen, b_pert)
    b_pos = [0, 0, 0, 0, 0, 0]
    while len(interleaved) < min(45, len(ranked)):
        progressed = False
        for bi, bk in enumerate(buckets):
            # share pointers for repeated bucket refs (b_abs=1/3, b_pert=2/5)
            p_idx = 1 if bi == 3 else (2 if bi == 5 else bi)
            while b_pos[p_idx] < len(bk):
                cand_u = bk[b_pos[p_idx]]
                b_pos[p_idx] += 1
                if cand_u.id not in seen_iv:
                    seen_iv.add(cand_u.id)
                    interleaved.append(cand_u)
                    progressed = True
                    break
        if not progressed:
            break
    rem_b = _BRIEF_MAX_BYTES - footer_b - len(base_text.encode("utf-8"))
    snip_len = 155 if rem_b < 3200 else 185
    ev_added = 0
    for u in interleaved:
        utxt = u.text[:snip_len] + ("..." if len(u.text) > snip_len else "")
        eline = f"\n- `{u.id}` ({u.locator}): {utxt}"
        if len((base_text + eline).encode("utf-8")) + footer_b > _BRIEF_MAX_BYTES:
            if ev_added < 16 and len(u.text) > 95:
                utxt_s = u.text[:95] + "..."
                eline = f"\n- `{u.id}` ({u.locator}): {utxt_s}"
                if len((base_text + eline).encode("utf-8")) + footer_b > _BRIEF_MAX_BYTES:
                    break
            else:
                break
        base_text += eline
        ev_added += 1
    base_text = base_text.replace("\r\n", "\n").replace("\r", "\n")
    if len(base_text.encode("utf-8")) + footer_b > _BRIEF_MAX_BYTES:
        # Rare extreme-workorder guard: byte-safe line trim preserving header
        trimmed_lns: list[str] = []
        acc_b = footer_b
        for ln in base_text.splitlines():
            lb = len((ln + "\n").encode("utf-8"))
            if acc_b + lb > _BRIEF_MAX_BYTES:
                break
            trimmed_lns.append(ln)
            acc_b += lb
        base_text = "\n".join(trimmed_lns)
    brief_path = work_dir / "brief.md"
    final_brief = (base_text + footer_note).replace("\r\n", "\n").replace("\r", "\n")
    brief_path.write_bytes(final_brief.encode("utf-8"))

    # Write ledger starter if not already authored (pre-seeded with table/edit hints)
    starter_path = work_dir / "ledger.txt"
    if not starter_path.is_file():
        kind_raw = str(wo.get("figure_kind") or contract.raw_case.get("figure_kind") or "mechanism").lower()
        kind = kind_raw if kind_raw in ("workflow", "structure", "mechanism", "concept") else "mechanism"
        _w_mm_val: Optional[float] = None
        if wo_exp_brief.get("width_mm") is not None:
            _wm_m = re.search(r"([0-9]+(?:\.[0-9]+)?)", str(wo_exp_brief["width_mm"]))
            if _wm_m:
                try:
                    _w_mm_val = float(_wm_m.group(1))
                except ValueError:
                    _w_mm_val = None
        size = "single" if (_w_mm_val is not None and _w_mm_val <= 110) else "double"
        font = str(wo_exp_brief.get("font") or "Arial")
        title = str(wo.get("title") or contract.case_id).replace('"', "'")
        scale = "none"
        extra_hints: list[str] = []
        if snippet_pairs:
            for dl, pl in snippet_pairs[:2]:
                extra_hints.append(f"# Data hint: {dl}")
                extra_hints.append(f"# Panel hint: {pl}")
        else:
            for tm in table_metas[:2]:
                cols = tm.get("columns") or []
                if len(cols) >= 2 and tm.get("row_count", 0) > 0:
                    extra_hints.append(
                        f'# Data hint ({tm["id"]}): data {tm["id"]} file="{tm["file"]}" key="{cols[0]}" value="{cols[1]}" unit="" map=fill legend="{cols[0]}"'
                    )
                    max_r_csv2 = min(max(1, int(tm["row_count"])), 200)
                    extra_hints.append(
                        f'# Panel hint: panel b chart=bar data={tm["id"]} x="{cols[0]}" y="{cols[1]}" unit="" xlabel="{_safe_xlabel(cols[0])}" title="{cols[1]} by {cols[0]}" @{tm["id"]}:r1-r{max_r_csv2}'
                    )
        if wo.get("edit_request") and case_mode == "locked_edit_v2":
            extra_hints.append(
                f'# Edit hint (`W:/edit_request`): edit rename <node_id> "<new_label>" @W:/edit_request'
            )
        write_starter(
            starter_path,
            kind=kind,
            size=size,
            font=font,
            title=title,
            scale=scale,
            candidates=_build_candidate_lines(ranked, limit=8),
            extra_hints=extra_hints,
        )

    elapsed_s = time.time() - t0

    # Write atomic partial result.json immediately (AC2, D12)
    partial_payload: dict[str, Any] = {
        "summary": [
            f"Case {contract.case_id}: scan completed in {elapsed_s:.1f}s (mode={case_mode}, status=partial).",
            f"Extracted {len(units)} evidence units ({len(ranked)} ranked) across {len(all_files)} input files.",
            f"Next: {'write patch.txt and run `fig.py patch`' if case_mode == 'provided_svg_patch' else f'author {starter_path.name} and run `fig.py build`'}",
        ],
        "case_id": contract.case_id,
        "status": "partial",
        "stage": "scan",
        "editable_source": {"path": ""},
        "export_artifact": {"path": ""},
        "content_map": [],
        "compliance_checks": [],
        "exceptions": {
            "missing_material": missing_material,
            "undecidable": [],
            "run_failure": [],
            "notes": list(contract.notes),
        },
        "run_record": {
            "scan_started_ts": round(t0, 3),
            "scan_elapsed_s": round(elapsed_s, 2),
            "case_mode": case_mode,
            "tools_probed": str(tools_path),
            "brief_path": str(brief_path),
        },
    }
    result_path = write_result_json(out_dir / "result.json", partial_payload, contract)

    return ScanResult(
        contract=contract,
        inventory=inventory,
        units=units,
        ranked_units=ranked,
        tools=tools,
        missing_material=missing_material,
        brief_path=brief_path,
        units_path=units_path,
        tools_path=tools_path,
        starter_path=starter_path,
        result_path=result_path,
        elapsed_s=elapsed_s,
        case_mode=case_mode,
        table_metas=table_metas,
        svg_inventory_path=svg_inv_path,
        patch_starter_path=patch_starter_path,
    )


def format_scan_stdout(res: ScanResult) -> str:
    """Format compact <= 80-line scan summary with conclusion and next command last (AC2)."""
    lines: list[str] = [
        f"SCAN_OK case={res.contract.case_id} mode={res.case_mode} shape={res.contract.shape} units={len(res.units)} ranked={len(res.ranked_units)}",
        f"Files: pdfs={len(res.inventory['pdfs'])} tables={len(res.inventory['tables'])} svgs={len(res.inventory['svgs'])} rasters={len(res.inventory['rasters'])}",
        f"Tools: py={res.tools['python']} fitz={res.tools['python_modules']['fitz']['available']} "
        f"playwright={res.tools['python_modules']['playwright']['available']} "
        f"matplotlib={res.tools['python_modules']['matplotlib']['available']} "
        f"arial={res.tools['has_arial']} fonts={res.tools['fonts_count']}",
    ]
    if res.missing_material:
        lines.append(f"MISSING_MATERIAL ({len(res.missing_material)}): {res.missing_material[0]['reason']}")
    wo = res.contract.workorder
    if wo.get("title"):
        lines.append(f"Title: {str(wo['title'])[:110]}")
    reqs = wo.get("required_elements") or []
    if reqs:
        lines.append(f"Required elements ({len(reqs)}):")
        for idx, r in enumerate(reqs[:10], 1):
            lines.append(f"  {idx}. {str(r)[:110]}")
    if res.table_metas:
        for tm in res.table_metas[:3]:
            lines.append(f"Table {tm['id']} ({tm['file']}, {tm['row_count']} rows): cols={tm['columns'][:8]}")
    if wo.get("required_edits"):
        lines.append(f"Provided SVG edits: {len(wo['required_edits'])} ops; protected={wo.get('protected_ids', [])}")
    if wo.get("edit_request"):
        lines.append(f"Edit request: {json.dumps(wo['edit_request'], ensure_ascii=False)[:120]}")

    written_parts = [str(res.brief_path), str(res.starter_path)]
    if res.patch_starter_path:
        written_parts.append(str(res.patch_starter_path))
    written_parts.append(f"{res.result_path} (status=partial)")
    footer_lines = [
        "Written: " + " | ".join(written_parts),
    ]
    if res.case_mode == "provided_svg_patch":
        nxt = f"read {res.brief_path.name}, write {res.patch_starter_path.name if res.patch_starter_path else 'patch.txt'}, run `fig.py patch`"
    elif res.case_mode == "raster_rebuild":
        nxt = f"raster original detected; read {res.brief_path.name}, write {res.starter_path.name}, run `fig.py build`"
    else:
        nxt = f"read {res.brief_path.name}, write {res.starter_path.name}, run `fig.py build`"
    footer_lines.append(f"Elapsed: {res.elapsed_s:.1f}s (step {res.elapsed_s:.2f}s) | Next: {nxt}")

    lines.append("Top evidence sentences (full list in brief.md / brief_full.md):")
    # Keep scan stdout compact (<= 5,500 UTF-8 bytes & <= 80 lines) so 8,192 B tool outputs never clip footer
    _MAX_SCAN_BYTES = 5500
    footer_bytes = len(("\n" + "\n".join(footer_lines)).encode("utf-8"))
    cur_bytes = len("\n".join(lines).encode("utf-8"))
    ev_cap = min(12, max(4, 72 - len(lines)))
    for u in res.ranked_units[:ev_cap]:
        eline = f"  {u.id}: {u.text[:110]}"
        eb = len(("\n" + eline).encode("utf-8"))
        if cur_bytes + eb + footer_bytes > _MAX_SCAN_BYTES:
            break
        lines.append(eline)
        cur_bytes += eb

    head_cap = max(1, 80 - len(footer_lines))
    return "\n".join(lines[:head_cap] + footer_lines)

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

_ABBREVS = ("Fig.", "Figs.", "Ref.", "Refs.", "e.g.", "i.e.", "et al.", "vs.", "adj.", "ca.", "No.", "Vol.")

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
    # Handle Nature/Springer superscript citation digits AND Chinese full-width sentence punctuation (no space after 。！？)
    parts = re.split(
        r"(?:(?<=[.!?])(?:\d+(?:[–,\-]\d+)*)?\s+(?=[A-Z0-9(\u4e00-\u9fff])|(?<=[。！？])\s*)",
        masked,
    )
    out: list[str] = []
    for p in parts:
        ps = p.replace("<D>", ".").strip()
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
                pages.append((idx, page.get_text("text") or ""))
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
    for pno, txt in pages:
        if len(txt.strip()) < 20:
            if ocr_ok:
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
        sents = split_sentences(ptxt)
        for s_idx, sent in enumerate(sents, 1):
            uid = f"{prefix}:p{pno}.s{s_idx}"
            m_fig = re.search(r"\b(Figs?\.?\s*\d+[a-z]?|Figure\s*\d+[a-z]?)\b", sent, re.IGNORECASE)
            is_cap = bool(re.search(r"\b(Fig\.?\s*\d+\s*\||Figure\s*\d+\s*[\|:.]|Fig\.\s*\d+\s+[A-Z])", sent))
            units.append(
                EvidenceUnit(
                    id=uid,
                    source_file=rel_name,
                    kind="pdf",
                    locator=f"p{pno}.s{s_idx}",
                    text=sent,
                    page=pno,
                    is_caption=is_cap,
                    fig_ref=m_fig.group(1) if m_fig else "",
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
            for s_idx, sname in enumerate(sheets[:8], 1):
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
                    meta["blocks"].append({
                        "prefix": upref,
                        "sheet": sname,
                        "cols": blk.block_id,
                        "title": blk.title,
                        "shared_y_label": blk.shared_y_label,
                        "rows": len(blk.rows),
                        "headers": hdr_desc,
                        "sample_keys": sample_keys,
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
    for row in tbl.rows:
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
    units: list[EvidenceUnit] = []
    try:
        root = ET.fromstring(svg_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return units
    for el in root.iter():
        eid = el.attrib.get("id")
        if not eid:
            continue
        tag = el.tag.split("}", 1)[-1] if "}" in el.tag else el.tag
        if tag == "text":
            txt = " ".join("".join(el.itertext()).split())
            if txt:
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
    return units


# ---------------------------------------------------------------------------
# Stratified target-figure retrieval (DF1)
# ---------------------------------------------------------------------------

def _tokenize_query(text: str) -> list[str]:
    toks = re.findall(r"[A-Za-z0-9αβγμ\u4e00-\u9fff\-/]{2,}", text)
    out: list[str] = []
    for t in toks:
        tl = t.lower().strip("-/")
        if len(tl) >= 2 and tl not in _STOP_WORDS and tl not in out:
            out.append(tl)
    return out


def _workorder_items(wo: dict[str, Any], task_text: str) -> list[str]:
    items: list[str] = []
    if wo.get("title"):
        items.append(str(wo["title"]))
    for e in wo.get("required_elements") or []:
        items.append(str(e))
    for ed in wo.get("required_edits") or []:
        if isinstance(ed, dict):
            items.append(" ".join(str(ed.get(k, "")) for k in ("old", "new", "reason")))
    if isinstance(wo.get("edit_request"), dict):
        er = wo["edit_request"]
        items.append(" ".join(str(er.get(k, "")) for k in ("target", "new_label", "reason")))
    if not items and task_text:
        items.extend(split_sentences(task_text)[:8])
    return [i for i in items if i.strip()]


def _compile_fig_ref_regex(wo: dict[str, Any], contract: CaseContract) -> Optional[re.Pattern[str]]:
    """Build a normalized target-figure regex so `figure03`, `Fig. 03`, `Figure 3`, and `图3` all match PDF captions."""
    raw_fig = str(wo.get("figure_id") or wo.get("target_figure") or wo.get("figure") or "").strip()
    if raw_fig.lower().endswith(".svg"):
        raw_fig = ""
    search_blob = " ".join(x for x in (raw_fig, contract.case_id, contract.task_text[:600]) if x)
    nums: list[str] = []
    want_supp = bool(re.search(r"\b(?:supp(?:lementary)?|extended\s+data|s\d+)\b", raw_fig, re.IGNORECASE))
    for m in re.finditer(r"(?:\bfigs?\.?|\bfigure|图)[\s_\-]*0*(\d+)", search_blob, re.IGNORECASE):
        n = str(int(m.group(1)))
        if n not in nums:
            nums.append(n)
    if not nums:
        return None
    n_alt = "|".join(re.escape(n) for n in nums[:3])
    if want_supp:
        pat = rf"(?:\b(?:supplementary\s+figs?\.?|extended\s+data\s+figs?\.?|figs?\.?|figure)\s*0*(?:{n_alt})[a-z]?\b|图\s*0*(?:{n_alt}))"
    else:
        pat = rf"(?:(?<!supplementary\s)(?<!extended\sdata\s)\b(?:figs?\.?|figure)\s*0*(?:{n_alt})[a-z]?\b|图\s*0*(?:{n_alt}))"
    return re.compile(pat, re.IGNORECASE)


def _compile_subpanel_regex(wo: dict[str, Any], contract: CaseContract) -> Optional[re.Pattern[str]]:
    """Build an exact sub-panel regex (e.g. Fig. 2b) when a specific panel letter is requested."""
    raw_fig = str(wo.get("figure_id") or wo.get("target_figure") or wo.get("figure") or "").strip()
    if raw_fig.lower().endswith(".svg"):
        raw_fig = ""
    search_blob = " ".join(x for x in (raw_fig, str(wo.get("title") or ""), contract.task_text[:400]) if x)
    hits: list[tuple[str, str]] = []
    for m in re.finditer(r"(?:\bfigs?\.?|\bfigure|图)[\s_\-]*0*(\d+)\s*([a-h])\b", search_blob, re.IGNORECASE):
        pair = (str(int(m.group(1))), m.group(2).lower())
        if pair not in hits:
            hits.append(pair)
    if not hits:
        return None
    alts = [rf"(?:\b(?:figs?\.?|figure)\s*0*{re.escape(n)}\s*{re.escape(l)}\b|图\s*0*{re.escape(n)}\s*{re.escape(l)})" for n, l in hits[:4]]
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
                "#   move  <id> dx=10 dy=0 @W:/required_edits",
                "#   add   <new_id> tag=text text=\"...\" x=10 y=20 @W:/required_edits",
            ]
            prot = wo.get("protected_ids") or []
            if prot:
                p_lines.append("protect " + " ".join(str(x) for x in prot))
            # Pre-generate comment-guided stubs for workorder.required_edits using exact svg_inv text
            inv_txt_map = {str(t.get("id") or ""): str(t.get("text") or "") for t in (svg_inv.get("texts") or [])}
            req_eds = wo.get("required_edits")
            if isinstance(req_eds, list) and req_eds:
                p_lines.append("# Workorder required_edits stubs (verify values & uncomment or edit):")
                for r_i, item in enumerate(req_eds):
                    if not isinstance(item, dict):
                        continue
                    eid = str(item.get("id") or item.get("target") or item.get("element_id") or "").lstrip("#").strip()
                    op_s = str(item.get("op") or item.get("action") or "").strip().lower()
                    prop_s = str(item.get("property") or item.get("prop") or item.get("attr") or "").strip().lower()
                    new_v = item.get("new") or item.get("to") or item.get("after") or item.get("value") or item.get("new_text")
                    old_v = item.get("old") or item.get("from") or inv_txt_map.get(eid, "")
                    if eid and (op_s in ("set", "set_text", "rename", "relabel", "replace", "") and prop_s in ("", "text", "label") and new_v is not None and not str(new_v).startswith("#")):
                        o_esc = str(old_v).replace('"', '\\"')
                        n_esc = str(new_v).replace('"', '\\"')
                        p_lines.append(f'#   set   {eid} old="{o_esc}" new="{n_esc}" @W:/required_edits/{r_i}')
                    elif eid and (prop_s in ("fill", "stroke", "font-weight", "font-size", "opacity", "color") or op_s in ("style", "set_style", "recolor")):
                        pk = "fill" if prop_s in ("", "color") else prop_s.replace("_", "-")
                        nv = new_v if new_v is not None else item.get(pk, "")
                        p_lines.append(f'#   style {eid} {pk}={nv} @W:/required_edits/{r_i}')
            p_lines.append("# Detected live <text> IDs (workorder-mentioned first; full list in svg_inventory.json):")
            wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + contract.task_text).lower()
            texts_sorted = sorted(
                svg_inv.get("texts") or [],
                key=lambda t: (0 if (t["id"].lower() in wo_blob or (len(t["text"]) >= 2 and t["text"].lower() in wo_blob)) else 1, t["id"]),
            )
            for t in texts_sorted[:18]:
                p_lines.append(f"#   #{t['id']}: \"{t['text'][:70]}\"")
            patch_starter_path.write_text("\n".join(p_lines) + "\n", encoding="utf-8")
    elif has_raster_svg or (inventory["rasters"] and (wo.get("required_edits") or wo.get("edit_request"))):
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

    # Save machine artifacts in /app/work
    tools_path = work_dir / "tools.json"
    tools_path.write_text(json.dumps(tools, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    units_path = work_dir / "evidence_units.json"
    units_path.write_text(
        json.dumps([u.to_dict() for u in units], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Write full evidence brief to /app/work/brief.md
    wo_exp_brief = wo.get("export") if isinstance(wo.get("export"), dict) else {}
    brief_lines = [
        f"# Scan Brief: {contract.case_id}",
        f"- Detected workflow mode: `{case_mode}` | Figure kind: `{wo.get('figure_kind') or contract.raw_case.get('figure_kind') or 'mechanism'}` | Target: `{wo.get('figure_id') or 'unspecified'}`",
        f"- Contract shape: `{contract.shape}` | Required fields: `{', '.join(contract.required_fields)}`",
        f"- Export spec: `{json.dumps(wo_exp_brief, ensure_ascii=False) if wo_exp_brief else 'default (double=180mm, 300 DPI, SVG+PNG+PDF, RGB)'}`",
        f"- Sources: pdfs={inventory['pdfs']} tables={inventory['tables']} svgs={inventory['svgs']} rasters={inventory['rasters']}",
        f"- Units extracted: {len(units)} total | {len(ranked)} top ranked for target figure",
    ]
    if contract.task_text.strip():
        brief_lines.append("")
        brief_lines.append("## Task Instructions (`task.md`)")
        for tln in contract.task_text.strip().splitlines()[:24]:
            brief_lines.append(tln)
    brief_lines.append("")
    brief_lines.append("## Work Order Requirements")
    for idx_r, req in enumerate(wo.get("required_elements") or [], 1):
        brief_lines.append(f"{idx_r}. {req}")
    if wo.get("edit_request"):
        er_raw = wo["edit_request"]
        brief_lines.append(f"- Edit request (`W:/edit_request`): {json.dumps(er_raw, ensure_ascii=False)}")
        er_str = json.dumps(er_raw, ensure_ascii=False).lower()
        is_node_locked = (
            (isinstance(er_raw, dict) and str(er_raw.get("mode", "")).lower() == "locked_edit_v2")
            or (
                any(k in er_str for k in ("rename", "relabel", "recolor", "retype", "locked_edit_v2", "重命名", "更名"))
                and not re.search(r"(?:from\s+-?\d+(?:\.\d+)?\s+to\s+-?\d|改为\s*-?\d|row_key|data_update|table)", er_str)
            )
        )
        if is_node_locked:
            brief_lines.append(
                "  - **How `fig.py build` handles this**: add `edit rename|recolor|retype|relabel <node_id> \"<new_value>\" @W:/edit_request` "
                "at the end of your ledger; `fig.py build` automatically locks v1 coordinates and writes `output/versions/v2.svg` + `output/before_after.png`."
            )
        elif table_metas:
            brief_lines.append(
                "  - **How `fig.py build` handles this**: numeric data-table v2 value updates in `W:/edit_request` are applied **AUTOMATICALLY** "
                "by `fig.py build` (writing `output/versions/v2_data_update.svg` + `output/before_after.png`). "
                "Do NOT add an `edit` line for numeric table updates and NEVER modify `/input` tables."
            )
    if wo.get("required_edits"):
        brief_lines.append(f"- Provided SVG edits (`W:/required_edits`): {json.dumps(wo['required_edits'], ensure_ascii=False)}")
        brief_lines.append(f"- Protected SVG IDs: {wo.get('protected_ids', [])}")
    top_ranked_blocks: dict[str, dict[str, Any]] = {}
    if table_metas:
        brief_lines.append("")
        brief_lines.append("## Data Tables (for `data` / `panel` / `calc` binding)")
        brief_lines.append(
            "- Binding syntax (quote comma-separated multi-series `y=\"c1,c2\"` / `err=\"e1,e2\"`): "
            "`data B file=\"<rel_path>\" [sheet=\"<name>\"] [cols=\"A:C\"] key=\"<x_col>\" value=\"<y_col>\" [err=\"<paired_err_col>\"] unit=\"<unit>\" map=fill legend=\"<title>\"` "
            "| `panel b chart=bar|line data=B x=\"<x_col>\" y=\"<y_col>\" [err=\"<paired_err_col>\"] unit=\"<unit>\" ylabel=\"<label>\" title=\"<title>\" @<prefix>:r1-rN`"
        )
        brief_fig_re = _compile_fig_ref_regex(wo, contract)
        brief_sub_re = _compile_subpanel_regex(wo, contract)
        brief_qterms = _tokenize_query(
            " ".join(_workorder_items(wo, contract.task_text))
            + " "
            + " ".join(u.text for u in ranked[:8] if u.kind in ("pdf", "text"))
        )
        for tm in table_metas:
            sh_info = f" sheets={tm['sheets']}" if tm.get("sheets") else ""
            brief_lines.append(f"- `{tm['id']}` file=`{tm['file']}` ({tm['row_count']} rows{sh_info}) columns={tm['columns']}")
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
                for b_i, blk in enumerate(ranked_blks[:40]):
                    ttl = f' title="{blk["title"]}"' if blk.get("title") else ""
                    yl = f' y_label="{blk["shared_y_label"]}"' if blk.get("shared_y_label") else ""
                    sk = f" keys={blk['sample_keys'][:5]}" if blk.get("sample_keys") else ""
                    brief_lines.append(
                        f"  - block `{blk['prefix']}` sheet=`{blk['sheet']}` cols=`{blk['cols']}`{ttl}{yl} ({blk['rows']} rows) headers={blk['headers']}{sk}"
                    )
                    if b_i < 2 and blk.get("preview"):
                        for bpv in blk["preview"][:3]:
                            brief_lines.append(f"    * {bpv}")
            else:
                for sd in tm.get("sheet_details", [])[1:6]:
                    brief_lines.append(f"  - sheet `{sd['sheet']}` (`{sd['prefix']}`: {sd['rows']} rows) columns={sd['columns'][:8]}")
                for pv in tm.get("preview", []):
                    brief_lines.append(f"  - {pv}")
    if svg_inv:
        brief_lines.append("")
        brief_lines.append(
            f"## Provided SVG Inventory (`{svg_inv_path.name if svg_inv_path else 'svg_inventory.json'}`): "
            f"live_texts={len(svg_inv.get('texts', []))} raster_only={svg_inv.get('is_raster_only')}"
        )
        wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + contract.task_text).lower()
        texts_pri = sorted(
            svg_inv.get("texts") or [],
            key=lambda t: (0 if (t["id"].lower() in wo_blob or (len(t["text"]) >= 2 and t["text"].lower() in wo_blob)) else 1, t["id"]),
        )
        for t in texts_pri[:24]:
            brief_lines.append(f"- `S:#{t['id']}`: \"{t['text']}\" (x={t.get('x', 0):.0f}, y={t.get('y', 0):.0f})")
    brief_lines.append("")
    brief_lines.append("## Ranked Evidence Units (cite by ID after @)")
    for u in ranked:
        brief_lines.append(f"- `{u.id}` ({u.source_file}, {u.locator}): {u.text}")
    brief_path = work_dir / "brief.md"
    brief_path.write_text("\n".join(brief_lines) + "\n", encoding="utf-8")

    # Write ledger starter if not already authored (pre-seeded with table/edit hints)
    starter_path = work_dir / "ledger.txt"
    if not starter_path.is_file():
        kind_raw = str(wo.get("figure_kind") or contract.raw_case.get("figure_kind") or "mechanism").lower()
        kind = kind_raw if kind_raw in ("workflow", "structure", "mechanism", "concept") else "mechanism"
        exp = wo.get("export") if isinstance(wo.get("export"), dict) else {}
        size = "single" if (exp.get("width_mm") and float(exp["width_mm"]) <= 110) else "double"
        font = str(exp.get("font") or "Arial")
        title = str(wo.get("title") or contract.case_id).replace('"', "'")
        scale = "none"
        extra_hints: list[str] = []
        for tm in table_metas:
            top_b = top_ranked_blocks.get(tm["id"])
            if top_b and len(top_b.get("columns_raw") or []) >= 2 and top_b.get("rows", 0) > 0:
                bcols = list(top_b["columns_raw"])
                x_c = bcols[0]
                val_cs = [c for c in bcols[1:] if not re.search(r"(?:^|\b)(?:err|error|sd|sem|std|stdev)\b", c, re.IGNORECASE)]
                err_cs = [c for c in bcols[1:] if re.search(r"(?:^|\b)(?:err|error|sd|sem|std|stdev)\b", c, re.IGNORECASE)]
                y_str = ",".join(val_cs[:4] if val_cs else bcols[1:2])
                err_part = f' err="{",".join(err_cs[:len(val_cs[:4])])}"' if err_cs else ""
                yl_part = f' ylabel="{top_b["shared_y_label"]}"' if top_b.get("shared_y_label") else ""
                extra_hints.append(
                    f'# Data hint ({tm["id"]}): data {tm["id"]} file="{tm["file"]}" sheet="{top_b["sheet"]}" cols="{top_b["cols"]}" key="{x_c}" value="{y_str}"{err_part} unit="" map=fill legend="{x_c}"'
                )
                extra_hints.append(
                    f'# Panel hint: panel b chart={"line" if len(val_cs) > 1 else "bar"} data={tm["id"]} x="{x_c}" y="{y_str}"{err_part}{yl_part} unit="" title="{top_b.get("title") or y_str}" @{top_b["prefix"]}:r1-r{top_b["rows"]}'
                )
            else:
                cols = tm.get("columns") or []
                if len(cols) >= 2 and tm.get("row_count", 0) > 0:
                    extra_hints.append(
                        f'# Data hint ({tm["id"]}): data {tm["id"]} file="{tm["file"]}" key="{cols[0]}" value="{cols[1]}" unit="" map=fill legend="{cols[0]}"'
                    )
                    extra_hints.append(
                        f'# Panel hint: panel b chart=bar data={tm["id"]} x="{cols[0]}" y="{cols[1]}" unit="" title="{cols[1]} by {cols[0]}" @{tm["id"]}:r1-r{tm["row_count"]}'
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

    lines.append("Top evidence sentences (full list in brief.md):")
    # Keep total output strictly <= 80 lines (leave room for footer)
    budget = max(8, 72 - len(lines))
    for u in res.ranked_units[:budget]:
        lines.append(f"  {u.id}: {u.text[:130]}")

    written_parts = [str(res.brief_path), str(res.starter_path)]
    if res.patch_starter_path:
        written_parts.append(str(res.patch_starter_path))
    written_parts.append(f"{res.result_path} (status=partial)")
    lines.append("Written: " + " | ".join(written_parts))
    if res.case_mode == "provided_svg_patch":
        nxt = f"write {res.patch_starter_path or 'patch.txt'} (IDs in svg_inventory.json) and run `fig.py patch`"
    elif res.case_mode == "raster_rebuild":
        nxt = f"raster original detected; write {res.starter_path} citing evidence units and run `fig.py build`"
    else:
        nxt = f"write {res.starter_path} citing unit ids after @, then run `fig.py build`"
    lines.append(f"Elapsed: {res.elapsed_s:.1f}s | Next: {nxt}")
    return "\n".join(lines[:80])

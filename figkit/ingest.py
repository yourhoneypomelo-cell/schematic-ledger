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
    source_pages: list[dict[str, Any]] = field(default_factory=list)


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
    # Protect standalone decimal numbers (-0.8 V, 0.5 M, 1.5 微米) while splitting sentence-ending `number.citation Next...`
    masked = re.sub(
        r"\b(\d+)\.(\d+)(?!\d)(?!\s+(?:The|This|These|Those|We|In|Here|To|As|By|For|After|When|However|Furthermore|Moreover|"
        r"Notably|Interestingly|Collectively|Together|Similarly|Conversely|Overall|Taken|Consistent|Using|Next|Finally|"
        r"Thus|Therefore|Although|While|Since|Because|Both|All|Each|Our|Such|Importantly|Specifically)\b)",
        r"\1<DEC>\2",
        masked,
    )
    # Handle Nature/Springer superscript citation digits directly after EN periods AND zero-space CN sentence breaks
    raw_parts = re.split(
        r"(?:(?<=[.!?])(?:\d+(?:[–,\-]\d+)*)?\s+(?=[A-Z0-9(\u4e00-\u9fff])|(?<=[。！？])\s*(?=[A-Za-z0-9(\[（“《「\u4e00-\u9fff]))",
        masked,
    )
    restored = [p.replace("<DEC>", ".").replace("<D>", ".").strip() for p in raw_parts if p.strip()]
    # Re-attach standalone short caption headers (e.g. "Figure 1.", "Fig. 3.", "Scheme 2.", "图1.") to following sentence
    _cap_hdr_re = re.compile(
        r"^(?:(?:Extended\s+Data|Supplementary)\s+)?(?:Figures?|Figs?\.?|Schemes?|Tables?|图)\s*[S]?\d+[A-Za-z]?(?:[–\-]\d+)?\s*[.:：]?$",
        re.IGNORECASE,
    )
    merged: list[str] = []
    i = 0
    while i < len(restored):
        cur = restored[i]
        if _cap_hdr_re.match(cur) and i + 1 < len(restored):
            merged.append(f"{cur} {restored[i + 1]}")
            i += 2
            continue
        merged.append(cur)
        i += 1
    out = [p for p in merged if len(p) >= 12 or (len(p) >= 6 and any("\u4e00" <= ch <= "\u9fff" for ch in p))]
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


def _probe_resources_yaml(input_dir: Optional[Path] = None) -> dict[str, Any]:
    """Read optional environment/resources.yaml provenance without requiring PyYAML."""
    cands: list[Path] = []
    if input_dir is not None:
        cands.extend([
            input_dir / "environment" / "resources.yaml",
            input_dir.parent / "environment" / "resources.yaml",
        ])
    cands.extend([
        Path("/app/environment/resources.yaml"),
        Path("/input/environment/resources.yaml"),
        Path("environment/resources.yaml"),
    ])
    seen_p: set[str] = set()
    for p in cands:
        try:
            rp = str(p.resolve())
        except Exception:
            rp = str(p)
        if rp in seen_p:
            continue
        seen_p.add(rp)
        try:
            if not p.is_file():
                continue
        except OSError:
            continue
        try:
            with p.open("rb") as fh:
                raw = fh.read(8192).decode("utf-8", errors="replace")
            items: list[str] = []
            for ln in raw.splitlines():
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                m = re.match(r"^(?:-\s*)?(?:name|id|tool)\s*:\s*['\"]?([^'\"#]+)", s, re.I)
                if m:
                    val = m.group(1).strip()
                    if val and val not in items:
                        items.append(val)
                elif s.startswith("- ") and ":" not in s:
                    val = s[2:].strip().strip("'\"")
                    if val and val not in items:
                        items.append(val)
                if len(items) >= 32:
                    break
            return {"found": True, "path": str(p), "bytes": p.stat().st_size, "items": items}
        except Exception as exc:
            return {"found": True, "path": str(p), "error": str(exc)[:120], "items": []}
    return {"found": False, "path": None, "items": []}


def probe_environment(input_dir: Optional[Path] = None) -> dict[str, Any]:
    """Probe Python modules, CLI tools, and installed fonts with short timeouts."""
    py_mods: dict[str, Any] = {}
    for mod in ("fitz", "pypdf", "matplotlib", "PIL", "playwright", "pytesseract", "cairosvg"):
        probe_mod = "pymupdf" if (mod == "fitz" and importlib.util.find_spec("pymupdf") is not None) else mod
        spec = importlib.util.find_spec(probe_mod)
        if spec is not None:
            ver = "installed"
            try:
                m = __import__(probe_mod)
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

    return {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "python_modules": py_mods,
        "cli_tools": cli_bins,
        "fonts_count": len(fonts),
        "has_arial": any(f.lower() == "arial" for f in fonts),
        "has_dejavu_sans": any("dejavu sans" in f.lower() for f in fonts),
        "has_liberation_sans": any("liberation sans" in f.lower() for f in fonts),
        "fonts_sample": fonts[:25],
        "resources_yaml": _probe_resources_yaml(input_dir),
    }


# ---------------------------------------------------------------------------
# Source extractors (PDF, text/HTML, CSV/TSV, JSON workorder, SVG)
# ---------------------------------------------------------------------------

_SUBSCRIPT_NUM_RE = re.compile(r"^[1-9]\d?$")
_CHEM_TRAIL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9()+\-−]{0,12}$")
_CAPTION_RE = re.compile(
    r"(?:\b(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig\.?\s*\d+\s*\||Figure\s*\d+\s*[\|:.]|Fig\.\s*\d+\s+[A-Z]|Scheme\s*\d+\s*[\|:.])|(?:图|附图)\s*[S]?\d+\s*[|：:.])",
)
_RAW_CAP_LINE_RE = re.compile(
    r"^(?:(?:Extended\s+Data|Supplementary)\s+)?(?:Figures?|Figs?\.?|Schemes?|图|附图)\s*[S]?\d+[A-Za-z]?\b",
    re.IGNORECASE,
)


def _extract_pymupdf_page_text(page: Any) -> str:
    """Extract PyMuPDF page text with span-geometry chemical subscript joining and triggered 2-column reading order.

    Preserves native block order on well-ordered PDFs (0 sentence-ID drift) while repairing genuinely
    row-interleaved 2-column PDFs and line-broken subscripts (e.g. CO\\n2 -> CO2, H\\n2\\nO -> H2O).
    """
    try:
        _fitz_mod = sys.modules.get("pymupdf") or sys.modules.get("fitz")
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
                        and (float(s_bb[1]) >= float(p_bb[1]) + 0.12 * p_sz or float(s_bb[3]) >= float(p_bb[3]) - 1.0)
                        and float(s_bb[1]) <= (float(p_bb[3]) + 4.0)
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
                    and (ny0 >= cur_y0 + 0.12 * cur_sz or ny1 >= cur_y1 - 1.0)
                    and ny0 <= (cur_y1 + 4.0)
                    and cur_txt.rstrip()
                    and cur_txt.rstrip()[-1] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz)"
                ):
                    cur_txt = cur_txt.rstrip() + ns
                    cur_x1 = nx1
                    i_l += 1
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
        ordered: list[tuple[float, float, float, float, str]] = []
        zone: list[tuple[float, float, float, float, str]] = []
        mid_x = 0.50 * pw
        for b in sorted(t_blocks, key=lambda r: (round(r[1], 1), round(r[0], 1))):
            is_span = (b[2] - b[0]) > 0.58 * pw or (b[0] < 0.42 * pw and b[2] > 0.58 * pw)
            if is_span:
                if zone:
                    ordered.extend(sorted([z for z in zone if ((z[0] + z[2]) * 0.5) < mid_x], key=lambda r: (r[1], r[0])))
                    ordered.extend(sorted([z for z in zone if ((z[0] + z[2]) * 0.5) >= mid_x], key=lambda r: (r[1], r[0])))
                    zone = []
                ordered.append(b)
            else:
                zone.append(b)
        if zone:
            ordered.extend(sorted([z for z in zone if ((z[0] + z[2]) * 0.5) < mid_x], key=lambda r: (r[1], r[0])))
            ordered.extend(sorted([z for z in zone if ((z[0] + z[2]) * 0.5) >= mid_x], key=lambda r: (r[1], r[0])))
        return "\n".join(b[4] for b in ordered)

    return "\n".join(b[4] for b in t_blocks)


def _detect_figure_bbox(
    page: Any,
    fig_re: Optional[re.Pattern[str]] = None,
) -> Optional[tuple[float, float, float, float]]:
    """Detect tight bounding box (in rotated display PDF points) of the main figure on a PyMuPDF page."""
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
                try:
                    import pymupdf as fitz  # type: ignore
                except ImportError:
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
                if bool(_CAPTION_RE.search(btxt) or _RAW_CAP_LINE_RE.search(btxt)):
                    hit_target = bool(fig_re is not None and fig_re.search(btxt))
                    cap_blocks.append((bx0, by0, bx1, by1, btxt, hit_target))
                elif len(btxt) >= 120 and (bx1 - bx0) >= 0.35 * pw:
                    body_prose_blocks.append((bx0, by0, bx1, by1))
    except Exception:
        pass

    g_rects.sort(key=lambda r: (r[1], r[0]))
    raw_bands: list[list[float]] = []
    for x0, y0, x1, y1 in g_rects:
        if raw_bands and y0 <= raw_bands[-1][3] + 24.0:
            b = raw_bands[-1]
            b[0], b[1], b[2], b[3] = min(b[0], x0), min(b[1], y0), max(b[2], x1), max(b[3], y1)
        else:
            raw_bands.append([x0, y0, x1, y1])

    bands: list[list[float]] = []
    for rb in raw_bands:
        if bands and (rb[1] - bands[-1][3]) <= 60.0:
            prev_b = bands[-1]
            prev_margin_thin = (prev_b[1] < 36.0 and (prev_b[3] - prev_b[1]) < 32.0)
            rb_margin_thin = (rb[3] > ph - 36.0 and (rb[3] - rb[1]) < 32.0)
            prose_between = any((py1 > prev_b[3] + 2.0 and py0 < rb[1] - 2.0) for _px0, py0, _px1, py1 in body_prose_blocks)
            cap_between = any((cy1 > prev_b[3] + 2.0 and cy0 < rb[1] - 2.0) for _cx0, cy0, _cx1, cy1, _, _ in cap_blocks)
            if not prev_margin_thin and not rb_margin_thin and not prose_between and not cap_between:
                prev_b[0], prev_b[1], prev_b[2], prev_b[3] = (
                    min(prev_b[0], rb[0]), min(prev_b[1], rb[1]), max(prev_b[2], rb[2]), max(prev_b[3], rb[3])
                )
                continue
        bands.append(list(rb))

    valid_bands = [b for b in bands if (b[2] - b[0]) >= 40.0 and (b[3] - b[1]) >= 40.0]
    if not valid_bands:
        return None

    target_caps = [c for c in cap_blocks if c[5]] or cap_blocks
    cap_spans = {(round(c[0], 1), round(c[1], 1), round(c[2], 1), round(c[3], 1)) for c in cap_blocks}
    _band_area = lambda b: max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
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

    bx0, by0, bx1, by1 = chosen
    for tx0, ty0, tx1, ty1, ttxt in text_blocks:
        if (round(tx0, 1), round(ty0, 1), round(tx1, 1), round(ty1, 1)) in cap_spans:
            continue
        if len(ttxt) > 80 or ty1 < 36.0 or ty0 > ph - 36.0:
            continue
        if (tx1 >= bx0 - 18.0 and tx0 <= bx1 + 18.0) and (ty1 >= by0 - 18.0 and ty0 <= by1 + 18.0):
            bx0, by0, bx1, by1 = min(bx0, tx0), min(by0, ty0), max(bx1, tx1), max(by1, ty1)

    pad = 10.0
    fx0, fy0, fx1, fy1 = max(0.0, bx0 - pad), max(0.0, by0 - pad), min(pw, bx1 + pad), min(ph, by1 + pad)
    if (fx1 - fx0) < 40.0 or (fy1 - fy0) < 40.0:
        return None
    return (round(fx0, 1), round(fy0, 1), round(fx1, 1), round(fy1, 1))


def _extract_pdf_pages(pdf_path: Path, tools: dict[str, Any]) -> tuple[list[tuple[int, str]], str, list[int]]:
    """Return ([(page_no, text), ...], extractor_name, unread_pages)."""
    pages: list[tuple[int, str]] = []
    extractor = "none"
    unread: list[int] = []

    if tools["python_modules"]["fitz"]["available"]:
        try:
            try:
                import pymupdf as fitz  # type: ignore
            except ImportError:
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
                    try:
                        import pymupdf as fitz  # type: ignore
                    except ImportError:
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
    unread_out: Optional[dict[str, list[int]]] = None,
) -> tuple[list[EvidenceUnit], list[dict[str, Any]]]:
    pages, extractor, unread = _extract_pdf_pages(pdf_path, tools)
    if unread and unread_out is not None:
        unread_out[rel_name] = list(unread)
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
            m_fig = re.search(r"(?:\b(?:Figs?\.?\s*\d+[a-z]?|Figure\s*\d+[a-z]?|Scheme\s*\d+[a-z]?)\b|(?:图|附图)\s*[S]?\d+[A-Za-z]?)", sent, re.IGNORECASE)
            is_cap = bool(_CAPTION_RE.search(sent))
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
    # Extract embedded PDF tables via PyMuPDF page.find_tables() (bounded <=4s, zero mid-number clipping)
    if tools.get("python_modules", {}).get("fitz", {}).get("available"):
        try:
            try:
                import pymupdf as fitz  # type: ignore
            except ImportError:
                import fitz  # type: ignore
            t_tb0 = time.time()
            doc_t = fitz.open(str(pdf_path))
            try:
                for pno, ptxt in pages:
                    if (time.time() - t_tb0) > 4.0:
                        break
                    if not re.search(r"\btable\s*\d|表\s*\d", ptxt, re.I) and len(re.findall(r"±|\+/-", ptxt)) < 2:
                        continue
                    pg_t = doc_t[pno - 1]
                    if not hasattr(pg_t, "find_tables"):
                        break
                    tf = pg_t.find_tables()
                    for ti, tb in enumerate((tf.tables if tf else [])[:4], 1):
                        raw_rows = tb.extract() or []
                        clean_rows = [[re.sub(r"\s+", " ", str(c or "")).strip() for c in r] for r in raw_rows if any(str(c or "").strip() for c in r)]
                        if len(clean_rows) < 2 or len(clean_rows[0]) < 2:
                            continue
                        hdrs = [h or f"col{ci+1}" for ci, h in enumerate(clean_rows[0])]
                        for ri, rvals in enumerate(clean_rows[1:25], 1):
                            pairs = [f"{hdrs[ci]}={rvals[ci]}" for ci in range(min(len(hdrs), len(rvals))) if rvals[ci]]
                            if not pairs:
                                continue
                            units.append(
                                EvidenceUnit(
                                    id=f"B_pdf:p{pno}.t{ti}.r{ri}",
                                    source_file=rel_name,
                                    kind="table",
                                    locator=f"p{pno}.table{ti}.r{ri}",
                                    text="; ".join(pairs),
                                    page=pno,
                                )
                            )
            finally:
                doc_t.close()
        except Exception:
            pass
    return units, missing


def extract_text_units(path: Path, prefix: str, rel_name: str, kind: str = "text") -> list[EvidenceUnit]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() in (".html", ".htm"):
        raw = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
        raw = re.sub(r"<[^>]+>", " ", raw)
    # P2-2: Keep Markdown pipe-table rows as separate units before collapsing newlines
    md_rows: list[str] = []
    prose_lns: list[str] = []
    for ln in raw.splitlines():
        st = ln.strip()
        if st.startswith("|") and st.endswith("|") and st.count("|") >= 3:
            if not re.fullmatch(r"[\|\s:\-]+", st):
                cells = [c.strip() for c in st.strip("|").split("|")]
                if any(cells):
                    md_rows.append(" | ".join(cells))
        else:
            prose_lns.append(ln)
    sents = split_sentences("\n".join(prose_lns)) + md_rows
    units: list[EvidenceUnit] = []
    for idx, sent in enumerate(sents, 1):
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
    import zipfile
    units: list[EvidenceUnit] = []
    try:
        with zipfile.ZipFile(path, "r") as zf: root = ET.fromstring(zf.read("word/document.xml"))
    except Exception:
        return units
    pm = {c: p for p in root.iter() for c in p}
    def _in_tbl(el: ET.Element) -> bool:
        c = pm.get(el)
        while c is not None:
            if c.tag.endswith("}tbl") or c.tag == "tbl": return True
            c = pm.get(c)
        return False
    paras, rows = [], []
    for el in root.iter():
        if (el.tag.endswith("}p") or el.tag == "p") and not _in_tbl(el):
            t = "".join(x.text or "" for x in el.iter() if x.tag.endswith("}t") or x.tag == "t").strip()
            if t: paras.append(t)
        elif el.tag.endswith("}tr") or el.tag == "tr":
            cs = []
            for tc in list(el):
                if tc.tag.endswith("}tc") or tc.tag == "tc":
                    ps_c = ["".join(x.text or "" for x in p_.iter() if x.tag.endswith("}t") or x.tag == "t").strip() for p_ in tc.iter() if p_.tag.endswith("}p") or p_.tag == "p"]
                    cs.append(" ".join(x for x in ps_c if x) if ps_c else "".join(x.text or "" for x in tc.iter() if x.tag.endswith("}t") or x.tag == "t").strip())
            if any(cs): rows.append(" | ".join(cs))
    for i, s in enumerate(split_sentences("\n".join(paras)) + rows, 1):
        units.append(EvidenceUnit(id=f"{prefix}:p1.s{i}", source_file=rel_name, kind="text", locator=f"p1.s{i}", text=s, page=1))
    return units


def extract_table_units(
    path: Path,
    prefix: str,
    rel_name: str,
    *,
    fig_re: Optional[re.Pattern[str]] = None,
    query_terms: Optional[list[str]] = None,
) -> tuple[list[EvidenceUnit], dict[str, Any]]:
    """Extract row & cell evidence units from CSV, TSV, or multi-sheet/multi-block XLSX tables with cell coordinates."""
    from .tableio import extract_xlsx_blocks, list_xlsx_sheets, load_table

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
            qterms = [t.lower() for t in (query_terms or []) if len(t) >= 2]
            ranked_sheets = sorted(
                enumerate(sheets),
                key=lambda iv: (
                    0 if (fig_re is not None and fig_re.search(iv[1])) else 1,
                    -sum(1 for t in qterms if t in iv[1].lower()),
                    iv[0],
                ),
            )
            selected_sheets = ranked_sheets[:10]
            first_blk_set = False
            for rank_pos, (orig_i, sname) in enumerate(selected_sheets, 1):
                orig_s_idx = orig_i + 1
                try:
                    blocks = extract_xlsx_blocks(path, sheet_name=sname, max_rows=120)
                except Exception:
                    continue
                for b_idx, blk in enumerate(blocks[:12], 1):
                    # Preserve backward-compatible `B:r1` IDs for workbook sheet 1 / block 1
                    if orig_s_idx == 1 and b_idx == 1:
                        upref = prefix
                    elif len(blocks) == 1:
                        upref = f"{prefix}s{orig_s_idx}"
                    else:
                        upref = f"{prefix}s{orig_s_idx}b{b_idx}"

                    hdr_desc = [f"{c}({blk.col_letters.get(c, '')})" for c in blk.columns[:8]]
                    sample_keys = [r.get(blk.columns[0], "") for r in blk.rows[:5] if blk.columns and r.get(blk.columns[0], "")]
                    meta["blocks"].append({
                        "prefix": upref,
                        "sheet": sname,
                        "cols": blk.block_id,
                        "title": blk.title,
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
                        if len(meta["preview"]) < 6 and r_pos < (5 if (rank_pos == 1 and b_idx == 1) else 2):
                            tag_pv = f"[{sname}!{blk.block_id}] " if (rank_pos > 1 or b_idx > 1) else ""
                            meta["preview"].append(tag_pv + "; ".join(pairs[:6]))
                        ttl_tag = f"{blk.title} | " if blk.title else ""
                        loc = f"{sname}!{blk.block_id} (row {ex_row})"
                        units.append(EvidenceUnit(id=f"{upref}:r{r_idx}", source_file=rel_name, kind="table", locator=loc, text=ttl_tag + "; ".join(pairs), page=0))
                        for c_idx, c in enumerate(blk.columns, 1):
                            val = row.get(c, "").strip()
                            if val:
                                cref = refs.get(c, f"r{r_idx}.c{c_idx}")
                                units.append(EvidenceUnit(id=f"{upref}:r{r_idx}.c{c_idx}", source_file=rel_name, kind="table_cell", locator=f"{sname}!{cref}", text=f"{cref}[{c}]={val}", page=0))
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
    from .svgin import inspect_svg

    units: list[EvidenceUnit] = []
    try:
        inv = inspect_svg(svg_path)
    except Exception:
        return units
    seen: set[str] = set()

    def _add(eid: str, desc: str) -> None:
        if not eid or eid in seen:
            return
        seen.add(eid)
        units.append(
            EvidenceUnit(
                id=f"{prefix}:#{eid}",
                source_file=rel_name,
                kind="svg",
                locator=f"#{eid}",
                text=desc,
                page=0,
            )
        )

    for idx_t, t in enumerate(inv.get("texts") or [], 1):
        eid = t.get("id", "")
        txt = (t.get("text") or "").strip()
        if not txt:
            continue
        if eid:
            _add(eid, f'<text id="{eid}"> {txt}')
        else:
            grp = t.get("group") or ""
            tf = (t.get("transform") or "").strip()
            aid = f"anon_t{idx_t}"
            sel_h = f"#{grp}" if grp else (f'text:"{txt[:40]}" match="{tf}"' if tf else f'text:"{txt[:40]}"')
            _add(aid, f'<text {sel_h}> {txt}')
    for m in inv.get("markers") or []:
        eid = m.get("id", "")
        if eid:
            _add(eid, f'<marker id="{eid}" orient="{m.get("orient", "")}">')
    for g in inv.get("groups") or []:
        eid = g.get("id", "")
        if eid:
            lbl = g.get("label") or eid
            _add(eid, f'<g id="{eid}" label="{lbl}" children={g.get("children", 0)}>')
    for cn in inv.get("connectors") or []:
        eid = cn.get("id", "")
        if eid:
            mk = cn.get("marker_end") or cn.get("marker_start") or "none"
            st = cn.get("stroke") or "inherit"
            _add(
                eid,
                f'<{cn.get("tag", "path")} id="{eid}" start={cn.get("start")} end={cn.get("end")} stroke="{st}" marker="{mk}">',
            )
    for sh in inv.get("shapes") or []:
        eid = sh.get("id", "")
        if eid:
            dv = f' data-value="{sh["data-value"]}"' if "data-value" in sh else ""
            _add(
                eid,
                f'<{sh.get("tag", "rect")} id="{eid}" x={sh.get("x")} y={sh.get("y")} w={sh.get("w")} h={sh.get("h")} fill="{sh.get("fill") or "inherit"}"{dv}>',
            )
    return units


# ---------------------------------------------------------------------------
# Stratified target-figure retrieval (DF1)
# ---------------------------------------------------------------------------

_CN_SPLIT_RE = re.compile(r"[的在与和对将中为并及请根据绘制要求图表中由被使让把以向从及其等之所进行通过]+")

def _tokenize_query(text: str) -> list[str]:
    pri: list[str] = []
    ng: list[str] = []
    for t in re.findall(r"[A-Za-z0-9αβγμ\u4e00-\u9fff\-/]{2,}", text):
        tl = t.lower().strip("-/")
        if not tl: continue
        if re.search(r"[\u4e00-\u9fff]", tl) and len(tl) > 3:
            pri.extend(at.strip("-/") for at in re.findall(r"[a-z0-9\-/]{2,}", tl))
            for seg in _CN_SPLIT_RE.split(tl):
                sc = re.sub(r"[^\u4e00-\u9fff]", "", seg)
                if 2 <= len(sc) <= 6: pri.append(sc)
                if len(sc) >= 3:
                    ng.extend(sc[i_:i_ + n_] for n_ in (2, 3) for i_ in range(min(len(sc) - n_ + 1, 8)))
        else:
            pri.append(tl)
    out: list[str] = []
    for w in pri + ng:
        if len(w) >= 2 and w not in _STOP_WORDS and w not in out:
            out.append(w)
            if len(out) >= 320: break
    return out


def _workorder_items(wo: dict[str, Any], task_text: str) -> list[str]:
    items: list[str] = []
    if wo.get("title"):
        items.append(str(wo["title"]))
    for e in (wo.get("required_elements") or wo.get("requirements") or []):
        items.append(str(e))
    for ed in wo.get("required_edits") or []:
        if isinstance(ed, dict):
            items.append(" ".join(str(ed.get(k, "")) for k in ("old", "new", "reason", "bar_label")))
    er_any = wo.get("edit_request") or wo.get("revision_request") or wo.get("data_update")
    if isinstance(er_any, dict):
        items.append(json.dumps(er_any, ensure_ascii=False)[:320])
    elif er_any:
        items.append(str(er_any)[:240])
    if not items and task_text:
        items.extend(split_sentences(task_text)[:8])
    return [i for i in items if i.strip()]


def _compile_fig_ref_regex(wo: dict[str, Any], contract: CaseContract) -> Optional[re.Pattern[str]]:
    """Build a normalized target-figure regex; stop at explicit wo figure_id/case_id before scanning prose."""
    raw_fig = str(wo.get("figure_id") or wo.get("target_figure") or wo.get("figure") or "").strip()
    if raw_fig.lower().endswith(".svg"):
        raw_fig = ""
    nums: list[str] = []
    _fnum_re = re.compile(r"(?:\bfigs?\.?|\bfigure|图)[\s_\-]*s?0*(\d+)", re.IGNORECASE)
    for src_b in (raw_fig, contract.case_id):
        if not src_b:
            continue
        for m in _fnum_re.finditer(src_b):
            n = str(int(m.group(1)))
            if n not in nums:
                nums.append(n)
        if nums:
            break
    fb_blob = ""
    if not nums:
        req_blob = " ".join(str(r) for r in (wo.get("required_elements") or []) if str(r).strip())[:400]
        er_blob = str(wo.get("edit_request") or "")[:600]
        fb_blob = " ".join(x for x in (er_blob, contract.task_text[:800], req_blob) if x)
        for m in _fnum_re.finditer(fb_blob):
            n = str(int(m.group(1)))
            if n not in nums:
                nums.append(n)
    if not nums:
        return None
    supp_src = fb_blob if fb_blob else (raw_fig or contract.case_id)
    want_supp = bool(
        re.search(r"\b(?:supp(?:lementary)?|extended\s+data|s\d+[a-z]?)\b", raw_fig, re.IGNORECASE)
        or re.search(r"\b(?:(?:supp(?:lementary)?\.?|extended\s+data)\s+(?:figs?\.?|figures?)|(?:figs?\.?|figures?)\s*s\d+[a-z]?)\b", supp_src, re.IGNORECASE)
    )
    n_alt = "|".join(re.escape(n) for n in nums[:3])
    if want_supp:
        pat = rf"(?:\b(?:supplementary[\s_\-]+figs?\.?|extended[\s_\-]+data[\s_\-]+figs?\.?|figs?\.?|figure)[\s_\-]*s?0*(?:{n_alt})[a-z]?(?![a-z0-9])|图\s*s?0*(?:{n_alt}))"
    else:
        pat = rf"(?:(?<!supplementary\s)(?<!extended\sdata\s)\b(?:figs?\.?|figure)[\s_\-]*0*(?:{n_alt})[a-z]?(?![a-z0-9])|图\s*0*(?:{n_alt}))"
    return re.compile(pat, re.IGNORECASE)


def _score_unit(u: EvidenceUnit, terms: list[str], fig_id: str, fig_re: Optional[re.Pattern[str]] = None) -> float:
    low = u.text.lower()
    sc = 0.0
    if (fig_re is not None and fig_re.search(u.text)) or (fig_id and fig_id in low):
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

    # 1. Target figure captions, direct mentions, and concise relation prose on the target figure page
    fig_pages: set[int] = set()
    if fig_re is not None or fig_id:
        fig_hits = [
            u for u in doc_units
            if (fig_re is not None and fig_re.search(u.text)) or (fig_id and fig_id in u.text.lower())
        ]
        fig_hits.sort(key=lambda u: (0 if u.is_caption else 1, u.page, u.id))
        for u in fig_hits[:6]:
            add(u)
            if u.is_caption and u.page:
                fig_pages.add(u.page)
        if not fig_pages and fig_hits:
            fig_pages.add(fig_hits[0].page)
    if fig_pages:
        fp_scored = []
        for u in doc_units:
            if u.page in fig_pages and u.id not in selected and len(u.text) <= 320:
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
            sc = _score_unit(u, iterms, fig_id, fig_re)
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
                if nb.id not in selected and _score_unit(nb, all_terms, fig_id, fig_re) >= 11.0:
                    add(nb)

    # 6. Fill remaining slots by global relation-cue score
    glob = []
    for u in doc_units:
        if u.id in selected:
            continue
        sc = _score_unit(u, all_terms, fig_id, fig_re)
        if sc > 0:
            glob.append((sc, u.page, u.id, u))
    glob.sort(key=lambda x: (-x[0], x[1], x[2]))
    for _, _, _, u in glob:
        if len(selected) >= top_k:
            break
        add(u)

    # Always append concise table row summaries (up to 24, prioritizing target-figure & keyword-matched blocks)
    all_trows = [u for u in units if u.kind == "table"]
    if len(all_trows) > 24:
        t_terms = all_terms or _tokenize_query(" ".join(u.text for u in doc_units[:10]))
        all_trows.sort(
            key=lambda u: (
                0 if (fig_re is not None and fig_re.search(u.locator)) else 1,
                -sum(1 for t in t_terms if t in (u.locator + " " + u.text).lower()),
                u.id,
            )
        )
    table_rows = all_trows[:24]
    return list(selected.values()) + table_rows


# ---------------------------------------------------------------------------
# Main scan entrypoint
# ---------------------------------------------------------------------------

_EXOTIC_CHART_RE = re.compile(
    r"\b(?:heatmap|heat\s*map|clustermap|violin\s*plot|beeswarm|polar\s*plot|radar\s*chart|contour\s*plot|ternary\s*plot|dual[- ]?y|secondary\s+y[- ]?axis|twinx|waterfall\s*plot|kaplan[- ]?meier|survival\s*curve|volcano\s*plot|roc\s*curve|forest\s*plot|sankey|chord\s*diagram|kde\s*plot|3d\s*surface|phase\s*diagram)\b|热图|小提琴图|极坐标图?|雷达图|双纵轴|双[yY]轴|火山图|生存曲线|桑基图|等高线图|相图",
    re.I,
)
_NON_EXOTIC_KIND_RE = re.compile(r"\b(?:mechanism|workflow|structure|schematic|pathway)\b|机制|机理|流程|通路", re.I)

def classify_case_track(case_mode: str, svg_inv: Optional[dict[str, Any]] = None, wo: Optional[dict[str, Any]] = None, *, has_tables: bool = False, task_text: str = "") -> str:
    if case_mode == "provided_svg_patch":
        return "T2_svg_patch"
    return {"raster_rebuild": "T1_raster_rebuild", "schematic_plus_data": "T1_data_chart", "locked_edit_v2": "T1_edit_v2"}.get(case_mode, "T1_bespoke_svg")


def _write_draw_starter(
    starter_path: Path,
    *,
    title: str,
    kind: str,
    width_mm: float,
    height_mm: float,
    journal: str,
    table_metas: list[dict[str, Any]],
    case_mode: str,
) -> None:
    """Write a clean, runnable pre-wired /app/work/draw_figure.py using svgkit + plotkit."""
    tbl_comment = ""
    if table_metas:
        t0 = table_metas[0]
        tbl_comment = (
            f"# Data table detected: {t0['file']} (cols={t0.get('columns', [])[:6]})\n"
            f"# tbl, ovs = load_plot_table({t0['file']!r}, input_dir=IN_DIR, work_dir=WORK_DIR)\n"
            f"# mf = plot_bar(tbl, x_col=..., y_col=..., err_col=..., out_svg=WORK_DIR / 'panel_b.svg', overrides_applied=ovs, work_dir=WORK_DIR)\n"
            f"# c.embed_svg(WORK_DIR / 'panel_b.svg', x=..., y=..., w=..., h=..., panel_id='b', data_meta=mf)\n"
        )
    code = f'''#!/usr/bin/env python3
"""Case figure authoring script (v1.0.1 decoupled svgkit + plotkit)."""
import os
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
for cand in (Path(os.environ.get("FIG_SKILL_DIR", "/skills/weekly-skill")), SKILL_DIR):
    if (cand / "figkit").is_dir() and str(cand) not in sys.path:
        sys.path.insert(0, str(cand))
        break

from figkit.svgkit import Canvas
from figkit.plotkit import load_plot_table, plot_bar, plot_lines, plot_box_swarm, save_chart_svg

IN_DIR = Path(os.environ.get("FIG_INPUT", "/input"))
WORK_DIR = Path(os.environ.get("FIG_WORK", "/app/work"))
OUT_SVG = Path(os.environ.get("FIG_OUTPUT_SVG", str(Path(os.environ.get("FIG_OUT", "/app/output")) / "figure.svg")))

{tbl_comment}
def main() -> None:
    # Canvas(width_mm, height_mm) is in mm; all drawing coords (x, y, w, h) are in pt (1 mm = 2.83465 pt; check c.w, c.h).
    c = Canvas(
        width_mm={width_mm:.1f},
        height_mm={height_mm:.1f},
        title={title!r},
        caption="Replace with evidence-grounded caption (include 'not to scale' for conceptual schematics).",
        journal={journal!r},
        kind={kind!r},
        scale="none",
    )
    # Build domain-authentic geometry (compartments, lattice_slab, nanoparticle, molecule, membrane_bilayer,
    # dna_promoter, nodes, arrows, callout_card, embed_svg, legend) strictly within (0..c.w, 0..c.h).
    c.save(OUT_SVG)


if __name__ == "__main__":
    main()
'''
    starter_path.write_bytes(code.replace("\r\n", "\n").encode("utf-8"))


def run_scan(input_dir: Path, work_dir: Path, out_dir: Path) -> ScanResult:
    """Execute `fig.py scan` end-to-end: inventory, evidence units, probe, brief, starter, partial result.json."""
    t0 = time.time()
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / ".scan_start_ts").write_text(f"{t0:.3f}\n", encoding="utf-8")

    contract = load_case_contract(input_dir)
    tools = probe_environment(input_dir)

    inventory: dict[str, list[str]] = {k: [] for k in ("pdfs", "texts", "tables", "svgs", "rasters", "jsons", "other")}
    all_files = sorted(p for p in input_dir.rglob("*") if p.is_file()) if input_dir.is_dir() else []
    _ext_map = {".pdf": "pdfs", ".txt": "texts", ".md": "texts", ".html": "texts", ".htm": "texts", ".docx": "texts", ".csv": "tables", ".tsv": "tables", ".xlsx": "tables", ".svg": "svgs", ".png": "rasters", ".jpg": "rasters", ".jpeg": "rasters", ".tif": "rasters", ".tiff": "rasters", ".webp": "rasters", ".json": "jsons"}
    for p in all_files:
        inventory[_ext_map.get(p.suffix.lower(), "other")].append(str(p.relative_to(input_dir)).replace("\\", "/"))

    units: list[EvidenceUnit] = []
    missing_material: list[dict[str, Any]] = []

    # Extract PDFs (A, A2, ...)
    pages_no_text: dict[str, list[int]] = {}
    for idx, rel in enumerate(inventory["pdfs"]):
        pref = "A" if idx == 0 else f"A{idx + 1}"
        u_list, miss = extract_pdf_units(input_dir / rel, pref, rel, tools, unread_out=pages_no_text)
        units.extend(u_list)
        missing_material.extend(miss)
    tools["pages_without_text"] = pages_no_text

    # Extract plain text / markdown (excluding task.md which gets prefix T, and example ref files)
    txt_idx = len(inventory["pdfs"])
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

    # P1-4: Route tabular non-contract .json files into inventory["tables"] and warn on legacy .xls
    for rel_j in list(inventory["jsons"]):
        p_j = input_dir / rel_j
        if p_j.name.lower() in ("case.json", "figure-workorder.json", "workorder.json", "drawing_spec.json", "spec.json"):
            continue
        if contract.workorder_path is not None and p_j.resolve() == contract.workorder_path.resolve():
            continue
        try:
            from .tableio import load_table
            t_probe = load_table(p_j, data_id="J")
            if t_probe.rows and len(t_probe.columns) >= 2:
                inventory["tables"].append(rel_j)
                inventory["jsons"].remove(rel_j)
        except Exception:
            pass
    for rel_o in inventory["other"]:
        if rel_o.lower().endswith(".xls"):
            missing_material.append({
                "source": rel_o,
                "reason": f"Legacy binary Excel {rel_o} (.xls) is unsupported directly; convert to .xlsx/.csv",
                "impact": "Table rows unavailable until converted",
            })

    # Extract CSV/TSV/XLSX/JSON tables (B, B2, ...) — put primary workorder table first when named
    tables_ordered = list(inventory["tables"])
    wo_sources = [str(s).replace("\\", "/") for s in (contract.workorder.get("source_files") or [])]
    tables_ordered.sort(key=lambda r: (wo_sources.index(r) if r in wo_sources else 999, r))
    early_fig_re = _compile_fig_ref_regex(contract.workorder, contract)
    early_qterms = _tokenize_query(" ".join(_workorder_items(contract.workorder, contract.task_text)))
    table_metas: list[dict[str, Any]] = []
    for idx, rel in enumerate(tables_ordered):
        pref = "B" if idx == 0 else f"B{idx + 1}"
        t_units, t_meta = extract_table_units(
            input_dir / rel, pref, rel, fig_re=early_fig_re, query_terms=early_qterms,
        )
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

    def _clip_clean(text: str, limit: int, max_bytes: Optional[int] = None) -> str:
        s = " ".join(str(text).split())
        if len(s) > limit:
            cut = s[: max(1, limit - 3)]
            sp = cut.rfind(" ")
            if sp >= int(limit * 0.65):
                cut = cut[:sp]
            # Never slice mid-number (e.g. '0.120' -> '0.')
            cut = re.sub(r"\s*[-+]?\d+\.?\d*$", "", cut) if re.search(r"\d$", cut) and len(s) > len(cut) and s[len(cut):len(cut)+1] in "0123456789." else cut
            s = cut.rstrip(" ,;:") + "..."
        if max_bytes is not None and len(s.encode("utf-8")) > max_bytes:
            enc = s.encode("utf-8")[: max(4, max_bytes - 3)]
            s = enc.decode("utf-8", errors="ignore").rstrip(" ,;:") + "..."
        return s

    wo = contract.workorder
    wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + contract.task_text).lower()
    raw_req_ed = wo.get("required_edits")
    req_ed_list = (
        raw_req_ed if isinstance(raw_req_ed, list)
        else ([raw_req_ed] if isinstance(raw_req_ed, (dict, str)) and raw_req_ed else [])
    )
    raw_prot = wo.get("protected_ids")
    prot_list = (
        raw_prot if isinstance(raw_prot, list)
        else ([raw_prot] if isinstance(raw_prot, str) and raw_prot.strip() else [])
    )
    wo_req_ids: set[str] = set()
    wo_prot_ids: set[str] = set()
    req_ed_str_blob_parts: list[str] = []
    for item in req_ed_list:
        if isinstance(item, dict):
            for k in ("id", "element_id", "target_id", "target"):
                v = str(item.get(k) or "").strip().lstrip("#")
                if v:
                    wo_req_ids.add(v.lower())
        elif isinstance(item, str):
            req_ed_str_blob_parts.append(item)
            for m in re.finditer(r"(?<![A-Za-z0-9_])#([A-Za-z_][A-Za-z0-9_.:-]*)", item):
                cand_id = m.group(1)
                # Exclude CSS hex colors like #FF0000 / #fff after fill/stroke/color/to/=
                pref = item[max(0, m.start() - 18) : m.start()].lower()
                if re.fullmatch(r"[0-9a-fA-F]{3}|[0-9a-fA-F]{6}", cand_id) and re.search(
                    r"(?:fill|stroke|color|to|=|:)\s*$", pref
                ):
                    continue
                wo_req_ids.add(cand_id.lower())
    for pid in prot_list:
        pv = str(pid or "").strip().lstrip("#")
        if pv:
            wo_prot_ids.add(pv.lower())
    req_ed_str_blob = " ".join(req_ed_str_blob_parts)

    def _id_in_text_wb(eid: str, blob: str) -> bool:
        if len(eid) < 3:
            return False
        return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(eid)}(?![A-Za-z0-9_])", blob, re.I))

    def _svg_text_pri(t: dict[str, Any]) -> tuple[int, str]:
        tid = str(t.get("id") or "")
        tid_l = tid.lower()
        txt_s = str(t.get("text") or "").strip()
        if tid_l in wo_req_ids:
            return (0, tid)
        if tid_l in wo_prot_ids or _id_in_text_wb(tid, wo_blob):
            return (1, tid)
        if len(txt_s) >= 4 and txt_s.lower() in wo_blob:
            return (2, tid)
        return (3, tid)

    def _svg_nontxt_pri(el: dict[str, Any]) -> tuple[int, str]:
        eid = str(el.get("id") or "")
        eid_l = eid.lower()
        lbl_l = str(el.get("label") or "").strip().lower()
        if eid_l in wo_req_ids:
            return (0, eid)
        if eid_l in wo_prot_ids or _id_in_text_wb(eid, wo_blob) or (len(lbl_l) >= 4 and lbl_l in wo_blob):
            return (1, eid)
        return (2, eid)

    if inventory["svgs"]:
        try:
            from .svgin import inspect_svg

            primary_svg_rel = str(contract.workorder.get("provided_svg") or "")
            primary_svg = (input_dir / primary_svg_rel) if primary_svg_rel else None
            if primary_svg is None or not primary_svg.is_file():
                # P1-1: Pick the SVG with the most live <text> elements (tiebreak largest size), not alphabetical [0]
                best_pair = None
                for srel in inventory["svgs"]:
                    sp_c = input_dir / srel
                    try:
                        inv_c = inspect_svg(sp_c)
                        key_c = (len(inv_c.get("texts") or []), sp_c.stat().st_size)
                        if best_pair is None or key_c > best_pair[0]:
                            best_pair = (key_c, sp_c, inv_c)
                    except Exception:
                        pass
                if best_pair is not None:
                    primary_svg, svg_inv = best_pair[1], best_pair[2]
                else:
                    primary_svg = input_dir / inventory["svgs"][0]
                    svg_inv = inspect_svg(primary_svg)
            else:
                svg_inv = inspect_svg(primary_svg)
            # Capture bare-ID mentions (without '#') from string required_edits against real SVG IDs
            if req_ed_str_blob and svg_inv:
                for k_arr in ("texts", "shapes", "connectors", "groups", "markers"):
                    for el in (svg_inv.get(k_arr) or []):
                        eid = str(el.get("id") or "").strip()
                        if eid and _id_in_text_wb(eid, req_ed_str_blob):
                            wo_req_ids.add(eid.lower())
            svg_inv_path = work_dir / "svg_inventory.json"
            raw_inv_json = json.dumps(svg_inv, ensure_ascii=False, indent=2) + "\n"
            if len(raw_inv_json.encode("utf-8")) > 28000:
                svg_disk = dict(svg_inv)
                trunc_meta: dict[str, int] = {}

                def _trim_inv(caps: tuple[tuple[str, int, Any], ...], keep_pri_max: int = 1) -> str:
                    for k_arr, cap_n, pri_fn in caps:
                        arr = list(svg_inv.get(k_arr) or [])
                        if len(arr) > cap_n:
                            arr_s = sorted(arr, key=pri_fn)
                            must = [x for x in arr_s if pri_fn(x)[0] <= keep_pri_max]
                            rest = [x for x in arr_s if pri_fn(x)[0] > keep_pri_max]
                            keep = (must[: max(cap_n, sum(1 for x in must if pri_fn(x)[0] == 0))] if keep_pri_max > 0 else must) + []
                            if len(keep) < cap_n:
                                keep = keep + rest[: cap_n - len(keep)]
                            svg_disk[k_arr] = keep
                            trunc_meta[k_arr] = len(arr) - len(keep)
                    if trunc_meta:
                        svg_disk["truncated_nontxt"] = dict(trunc_meta)
                    return json.dumps(svg_disk, ensure_ascii=False, separators=(",", ":")) + "\n"

                raw_inv_json = _trim_inv(
                    (
                        ("texts", 300, _svg_text_pri),
                        ("shapes", 60, _svg_nontxt_pri),
                        ("connectors", 60, _svg_nontxt_pri),
                        ("groups", 50, _svg_nontxt_pri),
                        ("markers", 40, _svg_nontxt_pri),
                    ),
                    keep_pri_max=1,
                )
                for step_caps in (
                    (("shapes", 20, _svg_nontxt_pri), ("connectors", 20, _svg_nontxt_pri), ("groups", 20, _svg_nontxt_pri), ("markers", 20, _svg_nontxt_pri), ("texts", 160, _svg_text_pri)),
                    (("shapes", 10, _svg_nontxt_pri), ("connectors", 10, _svg_nontxt_pri), ("groups", 10, _svg_nontxt_pri), ("markers", 10, _svg_nontxt_pri), ("texts", 80, _svg_text_pri)),
                    (("shapes", 0, _svg_nontxt_pri), ("connectors", 0, _svg_nontxt_pri), ("groups", 0, _svg_nontxt_pri), ("markers", 0, _svg_nontxt_pri), ("texts", 40, _svg_text_pri)),
                ):
                    if len(raw_inv_json.encode("utf-8")) <= 31500:
                        break
                    raw_inv_json = _trim_inv(step_caps, keep_pri_max=0)
            svg_inv_path.write_bytes(raw_inv_json.replace("\r\n", "\n").encode("utf-8"))
        except Exception:
            svg_inv = None

    # Determine optimal workflow mode deterministically (P1-1 outlined-text + P1-3 task.md raster rebuild)
    svg_css_cls: dict[str, dict[str, str]] = {}
    if svg_inv and Path(str(svg_inv.get("file") or "")).is_file():
        try:
            from .svgin import parse_svg_css_classes as _parse_css
            svg_css_cls = _parse_css(ET.parse(Path(str(svg_inv["file"]))).getroot())
        except Exception:
            svg_css_cls = {}
    has_outlined_svg = bool(svg_inv and (svg_inv.get("counts") or {}).get("outlined_text"))
    has_editable_svg = bool(svg_inv and not svg_inv.get("is_raster_only") and not has_outlined_svg)
    has_raster_svg = bool(svg_inv and (svg_inv.get("is_raster_only") or has_outlined_svg))
    if has_editable_svg:
        case_mode = "provided_svg_patch"
        patch_starter_path = work_dir / "patch.txt"
        if not patch_starter_path.is_file():
            mk_ids = [m["id"] for m in sorted([mm for mm in (svg_inv.get("markers") or []) if mm.get("id")], key=_svg_nontxt_pri)]
            css_keys = list(svg_css_cls.keys())
            nontxt_sh = [f"#{sh['id']} ({sh['tag']})" for sh in sorted([s for s in (svg_inv.get("shapes") or []) if s.get("id")], key=_svg_nontxt_pri)[: max(6, len(wo_req_ids))]]
            nontxt_cn = [f"#{cn['id']} ({cn['tag']})" for cn in sorted([c for c in (svg_inv.get("connectors") or []) if c.get("id")], key=_svg_nontxt_pri)[: max(6, len(wo_req_ids))]]
            p_lines = [
                "# Byte-preserving SVG patch operations (one op per line; protect untouched IDs).",
                "# Exact syntax (supports #id, parent <g id>, text:\"<exact>\" [match=\"matrix(...)\"], path:/i/j):",
                "#   protect <id1> <id2>",
                "#   set       <id|text:\"...\"> old=\"<exact_old>\" new=\"<new_text>\" [match=\"...\"] @W:/required_edits",
                "#   style     <id|text:\"...\"> fill=#HEX stroke=#HEX font-weight=bold @W:/required_edits",
                "#   move      <id|text:\"...\"> dx=10 dy=0" + (" [reattach=true]" if nontxt_cn else "") + " @W:/required_edits",
                "#   add       <new_id> tag=text text=\"...\" x=10 y=20 @W:/required_edits",
                "#   add-box   <new_id> text=\"...\" x=10 y=20 [w=90 h=34 shape=pill] @W:/required_edits",
                "#   add-arrow <new_id> from=<id1> to=<id2> op=->|-| @W:/required_edits",
            ]
            if css_keys:
                p_lines.append("#   style-rule .cls fill=#HEX @W:/required_edits")
            if mk_ids:
                p_lines.append("#   swap-marker <id> from=#m1 to=#m2 [sync-color=true] @W:/required_edits")
            if nontxt_sh:
                p_lines.append("#   rebar <id> ticks=\"0:y0,100:y1\" value=65 @W:/required_edits")
            prot = wo.get("protected_ids") or []
            if prot:
                p_lines.append("protect " + " ".join(str(x) for x in prot))
            p_lines.append("# Detected live <text> elements (named IDs first, then anonymous parent/transform selectors):")
            all_live_t = [t for t in (svg_inv.get("texts") or []) if (t.get("text") or "").strip()]
            named_t = sorted([t for t in all_live_t if t.get("id")], key=_svg_text_pri)
            anon_t = sorted([t for t in all_live_t if not t.get("id")], key=lambda t: (0 if str(t.get("text") or "").strip().lower() in wo_blob else 1, t.get("group") or "", t.get("y", 0)))
            for t in (named_t + anon_t)[: max(24, len(wo_req_ids))]:
                qtxt = str(t["text"][:70]).replace("\\", "\\\\").replace('"', '\\"')
                if t.get("id"):
                    p_lines.append(f'#   #{t["id"]}: "{qtxt}"')
                elif t.get("group"):
                    p_lines.append(f'#   #{t["group"]} (anon <text>): "{qtxt}"')
                else:
                    tf_s = (t.get("transform") or "").strip()
                    mt_h = f' match="{tf_s}"' if tf_s else ""
                    p_lines.append(f'#   text:"{qtxt}"{mt_h} (x={t.get("x", 0):.1f}, y={t.get("y", 0):.1f})')
            if css_keys:
                p_lines.append("# CSS classes: " + ", ".join(f".{c}" for c in css_keys[:12]))
            if mk_ids:
                p_lines.append("# Markers: " + ", ".join(mk_ids[:10]))
            if nontxt_sh or nontxt_cn:
                p_lines.append("# Non-text IDs: " + ", ".join(nontxt_sh + nontxt_cn))
            patch_starter_path.write_bytes(("\n".join(p_lines) + "\n").encode("utf-8"))
    elif has_raster_svg or (
        inventory["rasters"]
        and (
            wo.get("required_edits")
            or wo.get("edit_request")
            or str(wo.get("mode") or "").strip().lower() == "raster_rebuild"
            or bool(wo.get("source_raster"))
            or (isinstance(contract.raw_case.get("deliverables"), dict) and "before_after" in contract.raw_case["deliverables"])
            or bool(re.search(r"\b(?:edit|modify|update|revise|redraw|rebuild|reconstruct|replace)\b|修改|(?<!可)编辑|重绘|重建|更新", contract.task_text, re.I))
        )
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

    # Render <= 4 target/caption PDF page previews (bounded 36..150 DPI) + tight figure crops (36..200 DPI) across PDFs
    source_page_entries: list[dict[str, Any]] = []
    pdfs_ordered = list(inventory["pdfs"])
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
            max_sp_pages = 2 if (case_mode == "provided_svg_patch" and fig_re_pg is None) else 4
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
            if pages_no_text:
                cand_pairs.extend([(r, p) for r, ps in pages_no_text.items() for p in ps if (r, p) not in cand_pairs][:2])
                max_sp_pages = max(max_sp_pages, len(cand_pairs))
            if cand_pairs:
                try:
                    import pymupdf as fitz  # type: ignore
                except ImportError:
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

    case_track = classify_case_track(
        case_mode, svg_inv, wo,
        has_tables=bool(table_metas and any(m.get("row_count", 0) > 0 for m in table_metas)),
        task_text=contract.task_text,
    )
    tools["case_track"] = case_track
    # Save machine artifacts in /app/work
    tools_path = work_dir / "tools.json"
    tools_path.write_text(json.dumps(tools, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    units_path = work_dir / "evidence_units.json"
    units_path.write_text(
        json.dumps([u.to_dict() for u in units], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Write full evidence brief to /app/work/brief.md
    wo_exp_brief = (wo.get("export") if isinstance(wo.get("export"), dict) else None) or (wo.get("export_spec") if isinstance(wo.get("export_spec"), dict) else {})
    hdr_lines = [
        f"# Scan Brief: {contract.case_id}",
        f"- Detected workflow mode: `{case_mode}` | Track: `{case_track}` | Figure kind: `{wo.get('figure_kind') or wo.get('kind') or contract.raw_case.get('figure_kind') or 'mechanism'}` | Target: `{wo.get('figure_id') or 'unspecified'}`",
        f"- Contract shape: `{contract.shape}` | Required fields: `{', '.join(contract.required_fields)}`",
        f"- Export spec: `{json.dumps(wo_exp_brief, ensure_ascii=False) if wo_exp_brief else 'default (double=180mm, 300 DPI, SVG+PNG+PDF, RGB)'}`",
        f"- Sources: pdfs={inventory['pdfs']} tables={inventory['tables']} svgs={inventory['svgs']} rasters={inventory['rasters']}",
        f"- Units extracted: {len(units)} total | {len(ranked)} top ranked for target figure",
    ]
    if case_track == "T2_svg_patch":
        ops_ex = (["add-box", "add-arrow", "set fit=shrink"] + (["move reattach=true"] if (svg_inv and svg_inv.get("connectors")) else []) + (["swap-marker sync-color=true"] if (svg_inv and svg_inv.get("markers")) else []) + (["rebar"] if (svg_inv and svg_inv.get("shapes")) else []) + (["style-rule"] if svg_css_cls else []))
        if ops_ex:
            hdr_lines.append(f"- Patch ops: {', '.join(ops_ex)}")
    if has_outlined_svg:
        hdr_lines.append("- Note: provided SVG contains outlined `<path>` glyphs (0 live `<text>`); rebuild as editable SVG via `/app/work/draw_figure.py` + `fig.py verify`.")
    if pages_no_text:
        hdr_lines.append("- Scanned PDF pages (`source_pages/`): " + ", ".join(f"{k}:p{','.join(str(x) for x in v[:4])}" for k, v in pages_no_text.items()))
    full_lines: list[str] = list(hdr_lines)
    compact_lines: list[str] = list(hdr_lines)

    if contract.task_text.strip():
        full_lines.extend(["", "## Task Instructions (`task.md`)"])
        compact_lines.extend(["", "## Task Instructions (`task.md`)"])
        t_raw_lns = [ln for ln in contract.task_text.strip().splitlines() if ln.strip()]
        for tln in t_raw_lns[:24]:
            full_lines.append(tln)
        t_budget_b = 780 if case_mode == "provided_svg_patch" else 1300
        t_used_b = 0
        t_shown = 0
        for tln in t_raw_lns[:16]:
            cln = _clip_clean(tln, 320, max_bytes=360)
            lb = len((cln + "\n").encode("utf-8"))
            if t_shown >= 1 and (t_used_b + lb) > t_budget_b:
                break
            compact_lines.append(cln)
            t_used_b += lb
            t_shown += 1
        if len(t_raw_lns) > t_shown:
            compact_lines.append(f"*(+{len(t_raw_lns) - t_shown} more task lines in `/input/task.md` & `brief_full.md`)*")

    full_lines.extend(["", "## Work Order Requirements"])
    compact_lines.extend(["", "## Work Order Requirements"])
    wo_sec_cap_b = 1400 if case_mode == "provided_svg_patch" else 1800
    wo_sec_used = 0
    reqs_all = wo.get("required_elements") or wo.get("requirements") or []
    reqs_shown = 0
    for idx_r, req in enumerate(reqs_all, 1):
        req_s = str(req)
        full_lines.append(f"{idx_r}. {req_s}")
        r_ln = f"{idx_r}. {_clip_clean(req_s, 320, max_bytes=340)}"
        rb = len((r_ln + "\n").encode("utf-8"))
        if reqs_shown >= 2 and (wo_sec_used + rb) > wo_sec_cap_b - 500:
            continue
        compact_lines.append(r_ln)
        wo_sec_used += rb
        reqs_shown += 1
    if len(reqs_all) > reqs_shown:
        compact_lines.append(f"*(+{len(reqs_all) - reqs_shown} more requirements in `brief_full.md`)*")
    er_any_b = wo.get("edit_request") or wo.get("revision_request") or wo.get("data_update")
    if er_any_b:
        er_line = f"- Edit/revision request (`W:/edit_request`): {json.dumps(er_any_b, ensure_ascii=False)}"
        full_lines.append(er_line)
        compact_lines.append(_clip_clean(er_line, 520, max_bytes=560))
    if wo.get("required_edits"):
        re_line = f"- Provided SVG edits (`W:/required_edits`): {json.dumps(wo['required_edits'], ensure_ascii=False)}"
        pr_line = f"- Protected SVG IDs: {wo.get('protected_ids', [])}"
        full_lines.extend([re_line, pr_line])
        if len(re_line.encode("utf-8")) <= 950:
            compact_lines.append(re_line)
        else:
            compact_lines.append(_clip_clean(re_line, 860, max_bytes=900) + " *(full list in `brief_full.md`)*")
        compact_lines.append(_clip_clean(pr_line, 260, max_bytes=300))

    prof_by_id: dict[str, dict[str, str]] = {}
    if table_metas:
        full_lines.extend(["", "## Data Tables (for `data` / `panel` / `calc` binding)"])
        tbl_cmp: list[str] = ["", "## Data Tables (for `data` / `panel` / `calc` binding)"]
        brief_fig_re = _compile_fig_ref_regex(wo, contract)
        brief_qterms = _tokenize_query(
            " ".join(_workorder_items(wo, contract.task_text))
            + " "
            + " ".join(u.text for u in ranked[:8] if u.kind in ("pdf", "text"))
        )
        max_blks_per_tbl = 6 if len(table_metas) == 1 else 4
        max_pvs_per_tbl = 2
        tbl_cap_b = 2200 if case_mode == "schematic_plus_data" else 1300
        tbl_used_b = sum(len((ln + "\n").encode("utf-8")) for ln in tbl_cmp)

        def _add_tbl_line(line_s: str, force: bool = False) -> bool:
            nonlocal tbl_used_b
            b = len((line_s + "\n").encode("utf-8"))
            if not force and (tbl_used_b + b) > tbl_cap_b:
                return False
            tbl_cmp.append(line_s)
            tbl_used_b += b
            return True

        for tm in table_metas:
            hint_tag = ""
            sh_list = tm.get("sheets") or []
            sh_info = f" sheets={sh_list}" if sh_list else ""
            sh_info_cmp = f" sheets={sh_list[:8]}" + (f"(+{len(sh_list) - 8})" if len(sh_list) > 8 else "") if sh_list else ""
            full_lines.append(f"- `{tm['id']}` file=`{tm['file']}` ({tm['row_count']} rows{sh_info}) columns={tm['columns']}{hint_tag}")
            cols_cmp = tm["columns"][:8]
            cols_more = f"(+{len(tm['columns']) - 8})" if len(tm["columns"]) > 8 else ""
            _add_tbl_line(f"- `{tm['id']}` file=`{tm['file']}` ({tm['row_count']} rows{sh_info_cmp}) columns={cols_cmp}{cols_more}{hint_tag}", force=True)
            if tm.get("blocks"):
                def _blk_rank(b: dict[str, Any]) -> tuple[int, int, int]:
                    blob = f"{b.get('sheet', '')} {b.get('title', '')} {' '.join(b.get('headers') or [])} {' '.join(b.get('sample_keys') or [])}".lower()
                    f_hit = 0 if (brief_fig_re is not None and brief_fig_re.search(f"{b.get('sheet', '')} {b.get('title', '')}")) else 1
                    q_hits = sum(1 for t in brief_qterms if t in blob)
                    return (f_hit, -q_hits, 0)

                ranked_blks = sorted(tm["blocks"], key=_blk_rank)
                blk_shown = 0
                for b_i, blk in enumerate(ranked_blks[:40]):
                    ttl = f' title="{blk["title"]}"' if blk.get("title") else ""
                    sk = f" keys={blk['sample_keys'][:5]}" if blk.get("sample_keys") else ""
                    bline = (
                        f"  - block `{blk['prefix']}` sheet=`{blk['sheet']}` cols=`{blk['cols']}`{ttl} "
                        f"({blk['rows']} rows) headers={blk['headers']}{sk}"
                    )
                    full_lines.append(bline)
                    if b_i < max_blks_per_tbl:
                        if _add_tbl_line(_clip_clean(bline, 210), force=(b_i < 2)):
                            blk_shown += 1
                if len(ranked_blks) > blk_shown:
                    _add_tbl_line(f"  - *(+{len(ranked_blks) - blk_shown} more blocks in `brief_full.md`)*", force=True)
            else:
                for sd in tm.get("sheet_details", [])[1:6]:
                    full_lines.append(f"  - sheet `{sd['sheet']}` (`{sd['prefix']}`: {sd['rows']} rows) columns={sd['columns'][:8]}")
            for pv_i, pv in enumerate(tm.get("preview", [])):
                full_lines.append(f"  - {pv}")
                if pv_i < max_pvs_per_tbl:
                    _add_tbl_line(f"  - {_clip_clean(pv, 150)}", force=(pv_i == 0))
        compact_lines.extend(tbl_cmp)

    if svg_inv:
        c_inv = svg_inv.get("counts") or {}
        inv_hdr = (
            f"## Provided SVG Inventory (`{svg_inv_path.name if svg_inv_path else 'svg_inventory.json'}`): "
            f"vb={svg_inv.get('viewBox') or 'none'} live_texts={len(svg_inv.get('texts', []))} "
            f"groups={c_inv.get('groups', 0)} connectors={c_inv.get('connectors', 0)} "
            f"shapes={c_inv.get('shapes', 0)} markers={c_inv.get('markers', 0)} "
            f"raster_only={svg_inv.get('is_raster_only')}"
        )
        full_lines.extend(["", inv_hdr])
        mk_list = [m["id"] for m in sorted((mm for mm in (svg_inv.get("markers") or []) if mm.get("id")), key=_svg_nontxt_pri)]
        grp_list = sorted((g for g in (svg_inv.get("groups") or []) if g.get("id")), key=_svg_nontxt_pri)
        texts_pri = sorted((t for t in (svg_inv.get("texts") or []) if t.get("id")), key=_svg_text_pri)
        anon_texts = sorted((t for t in (svg_inv.get("texts") or []) if not t.get("id") and (t.get("text") or "").strip()), key=lambda t: (0 if str(t.get("text") or "").strip().lower() in wo_blob else 1, t.get("group") or "", t.get("y", 0)))
        conns_pri = sorted((cn for cn in (svg_inv.get("connectors") or []) if cn.get("id")), key=_svg_nontxt_pri)
        shapes_pri = sorted((sh for sh in (svg_inv.get("shapes") or []) if sh.get("id")), key=_svg_nontxt_pri)
        if mk_list:
            m_more = f", ... (+{len(mk_list) - 10})" if len(mk_list) > 10 else ""
            full_lines.append(f"- Markers ({len(mk_list)}): " + ", ".join(f"`{mid}`" for mid in mk_list[:10]) + m_more)
        if grp_list:
            g_more = f", ... (+{len(grp_list) - 8})" if len(grp_list) > 8 else ""
            full_lines.append(f"- Groups ({len(grp_list)}): " + ", ".join(f"`{g['id']}`" for g in grp_list[:8]) + g_more)
        _ft = lambda t: f"- `S:#{t['id']}`: \"{t['text']}\" (x={t.get('x', 0):.0f}, y={t.get('y', 0):.0f})"
        _fa = lambda t: (f"- `S:#{t['group']}` (anon): \"{t['text']}\" (x={t.get('x', 0):.0f}, y={t.get('y', 0):.0f})" if t.get("group") else f"- `text:\"{t['text']}\"`: {t.get('transform') or ''} (x={t.get('x', 0):.0f}, y={t.get('y', 0):.0f})")
        _fc = lambda cn: f"- `S:#{cn['id']}` ({cn['tag']}): ({cn['start'][0]:.0f},{cn['start'][1]:.0f})->({cn['end'][0]:.0f},{cn['end'][1]:.0f}) stroke={cn.get('stroke') or 'inherit'} marker={cn.get('marker_end') or cn.get('marker_start') or 'none'}"
        _fs = lambda sh: f"- `S:#{sh['id']}` ({sh['tag']}): ({sh['x']:.0f},{sh['y']:.0f}) {sh['w']:.0f}x{sh['h']:.0f} fill={sh.get('fill') or 'inherit'}" + (f" val={sh['data-value']}" if "data-value" in sh else "")
        for t in texts_pri[:40]: full_lines.append(_ft(t))
        for t in anon_texts[:40]: full_lines.append(_fa(t))
        for cn in conns_pri[:24]: full_lines.append(_fc(cn))
        for sh in shapes_pri[:24]: full_lines.append(_fs(sh))

        # Compact SVG inventory: ALWAYS pin Priority-0 required_edits IDs inside a dynamic byte floor
        cur_pre_svg_b = sum(len((ln + "\n").encode("utf-8")) for ln in compact_lines)
        reserve_ev_b = 1100 if case_mode == "provided_svg_patch" else 2000
        svg_cap = min(3600 if case_mode == "provided_svg_patch" else 2000, max(1200, 7200 - reserve_ev_b - cur_pre_svg_b))
        svg_cmp: list[str] = ["", inv_hdr]
        svg_used = sum(len((ln + "\n").encode("utf-8")) for ln in svg_cmp)
        svg_omitted = 0

        def _add_svg_line(line_s: str, force: bool = False) -> bool:
            nonlocal svg_used
            b = len((line_s + "\n").encode("utf-8"))
            if (svg_used + b) > (svg_cap + (600 if force else 0)): return False
            svg_cmp.append(line_s); svg_used += b; return True

        pinned_ids: set[str] = set()
        dense_req = len(wo_req_ids) >= 15
        for t in texts_pri:
            if _svg_text_pri(t)[0] == 0:
                t_ln = f"- `S:#{t['id']}`: \"{_clip_clean(t['text'], 45)}\"" if dense_req else _ft(t)
                _add_svg_line(_clip_clean(t_ln, 120 if dense_req else 145), force=True); pinned_ids.add(t["id"])
        for sh in shapes_pri:
            if _svg_nontxt_pri(sh)[0] == 0 and sh["id"] not in pinned_ids:
                _add_svg_line(_clip_clean(_fs(sh), 125 if dense_req else 150), force=True); pinned_ids.add(sh["id"])
        for cn in conns_pri:
            if _svg_nontxt_pri(cn)[0] == 0 and cn["id"] not in pinned_ids:
                _add_svg_line(_clip_clean(_fc(cn), 125 if dense_req else 150), force=True); pinned_ids.add(cn["id"])
        for gp in grp_list:
            if _svg_nontxt_pri(gp)[0] == 0 and gp["id"] not in pinned_ids:
                glbl = f' "{gp["label"]}"' if gp.get("label") else ""
                _add_svg_line(_clip_clean(f"- `S:#{gp['id']}` (g){glbl}", 120), force=True); pinned_ids.add(gp["id"])

        if mk_list:
            _add_svg_line(_clip_clean(f"- Markers ({len(mk_list)}): " + ", ".join(f"`{mid}`" for mid in mk_list[:8]) + (f" (+{len(mk_list) - 8})" if len(mk_list) > 8 else ""), 165))
        if svg_css_cls:
            c_items = [f"`.{ck}`({','.join(f'{pk}={pv}' for pk, pv in list(cv.items())[:2])})" for ck, cv in list(svg_css_cls.items())[:6]]
            _add_svg_line(_clip_clean(f"- CSS classes (`style-rule`): " + ", ".join(c_items), 165))
        if grp_list:
            _add_svg_line(_clip_clean(f"- Groups ({len(grp_list)}): " + ", ".join(f"`{g['id']}`" for g in grp_list[:8]) + (f" (+{len(grp_list) - 8})" if len(grp_list) > 8 else ""), 165))
        extra_texts = [t for t in texts_pri if t["id"] not in pinned_ids]
        t_cap_n = max(0, 24 - sum(1 for t in texts_pri if t["id"] in pinned_ids))
        for t in extra_texts[:t_cap_n]:
            if not _add_svg_line(_clip_clean(_ft(t), 140)): svg_omitted += 1
        svg_omitted += max(0, len(extra_texts) - t_cap_n)
        anon_cap = max(0, 18 - len(texts_pri)) if not texts_pri else 6
        for t in anon_texts[:anon_cap]:
            if not _add_svg_line(_clip_clean(_fa(t), 145)): svg_omitted += 1
        svg_omitted += max(0, len(anon_texts) - anon_cap)
        extra_conns = [cn for cn in conns_pri if cn["id"] not in pinned_ids]
        for cn in extra_conns[:6]:
            if not _add_svg_line(_clip_clean(_fc(cn), 150)): svg_omitted += 1
        svg_omitted += max(0, len(extra_conns) - 6)
        extra_shapes = [sh for sh in shapes_pri if sh["id"] not in pinned_ids]
        for sh in extra_shapes[:6]:
            if not _add_svg_line(_clip_clean(_fs(sh), 150)): svg_omitted += 1
        svg_omitted += max(0, len(extra_shapes) - 6)
        if svg_omitted:
            svg_cmp.append(f"- *(+{svg_omitted} more SVG IDs in `svg_inventory.json` / `brief_full.md`)*")
        compact_lines.extend(svg_cmp)

    if source_page_entries:
        full_lines.extend(["", "## Source Figure Pages (inspect with image tool if available)"])
        compact_lines.extend(["", "## Source Figure Pages (inspect with image tool if available)"])
        for sp in source_page_entries:
            crop_note = f" (crop: `{sp['crop_png']}`)" if sp.get("crop_png") else ""
            sp_ln = f"- p{sp['page']} ({sp['pdf']}): `{sp['page_png']}`{crop_note}"
            full_lines.append(sp_ln)
            compact_lines.append(sp_ln)

    full_lines.extend(["", "## Ranked Evidence Units (cite by ID after @)"])
    for u in ranked:
        full_lines.append(f"- `{u.id}` ({u.source_file}, {u.locator}): {u.text}")
    full_text = ("\n".join(full_lines) + "\n").replace("\r\n", "\n").replace("\r", "\n")
    (work_dir / "brief_full.md").write_bytes(full_text.encode("utf-8"))

    # Keep brief.md strictly <= 7,400 B LF-only with ZERO section deletions and 4-stratum round-robin evidence recall
    max_brief_bytes = 7400
    brief_path = work_dir / "brief.md"
    if len(full_text.encode("utf-8")) <= max_brief_bytes:
        brief_path.write_bytes(full_text.encode("utf-8"))
    else:
        footer_note = f"\n*(Full {len(ranked)} units & all blocks in `brief_full.md`; search via `fig.py find TERMS`.)*\n"
        footer_b = len(footer_note.encode("utf-8"))
        compact_lines.extend(["", "## Ranked Evidence Units (stratified subset; cite by ID after @)"])
        base_text = "\n".join(compact_lines).replace("\r\n", "\n").replace("\r", "\n")
        # Build 4-stratum round-robin order (never skipping Rank #1..#3 out-of-order!)
        b_cap: list[EvidenceUnit] = []
        b_abs: list[EvidenceUnit] = []
        b_pert: list[EvidenceUnit] = []
        b_gen: list[EvidenceUnit] = []
        for u in ranked:
            low_u = u.text.lower()
            if getattr(u, "is_caption", False) or re.match(
                r"^(?:(?:extended\s+data\s+|supplementary\s+)?(?:fig(?:ure)?\.?|scheme)\s*s?\d|(?:补充|附)?图\s*s?\d)",
                u.text.strip(),
                re.I,
            ):
                b_cap.append(u)
            elif any(pc in low_u for pc in _PERTURB_CUES):
                b_pert.append(u)
            elif u.page == 1 and u.kind in ("pdf", "text"):
                b_abs.append(u)
            else:
                b_gen.append(u)

        interleaved: list[EvidenceUnit] = []
        seen_iv: set[str] = set()
        # Seed top 3 ranked units first so Rank #1..#3 are NEVER skipped
        for u in ranked[:3]:
            if u.id not in seen_iv:
                seen_iv.add(u.id)
                interleaved.append(u)
        buckets = (b_cap, b_gen, b_pert, b_abs, b_gen)
        b_pos = [0, 0, 0, 0]
        b_idx_map = (0, 1, 2, 3, 1)
        while len(interleaved) < min(50, len(ranked)):
            progressed = False
            for bi, bk in enumerate(buckets):
                p_idx = b_idx_map[bi]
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

        rem_b = max_brief_bytes - footer_b - len(base_text.encode("utf-8"))
        # Preserve richer full-sentence snippets (numbers & verbs intact) on top units while keeping >= 14 diverse units
        snip_top = 300 if rem_b >= 4200 else (260 if rem_b >= 3000 else (210 if rem_b >= 2000 else 150))
        snip_rest = 230 if rem_b >= 4200 else (195 if rem_b >= 3000 else (155 if rem_b >= 2000 else 120))
        ev_added = 0
        for u in interleaved:
            cur_lim = max(260, snip_top) if u.kind == "table" else (snip_top if ev_added < 8 else snip_rest)
            utxt = u.text if (u.kind == "table" and len(u.text) <= 260) else _clip_clean(u.text, cur_lim)
            eline = f"\n- `{u.id}` ({u.locator}): {utxt}"
            if len((base_text + eline).encode("utf-8")) + footer_b > max_brief_bytes:
                if ev_added < 16 and len(u.text) > 110:
                    utxt_s = _clip_clean(u.text, 110)
                    eline = f"\n- `{u.id}` ({u.locator}): {utxt_s}"
                    if len((base_text + eline).encode("utf-8")) + footer_b > max_brief_bytes:
                        break
                else:
                    break
            base_text += eline
            ev_added += 1

        if len(base_text.encode("utf-8")) + footer_b > max_brief_bytes:
            trimmed_lns: list[str] = []
            acc_b = footer_b
            for ln in base_text.splitlines():
                lb = len((ln + "\n").encode("utf-8"))
                if acc_b + lb > max_brief_bytes:
                    break
                trimmed_lns.append(ln)
                acc_b += lb
            base_text = "\n".join(trimmed_lns)
        final_brief = (base_text + footer_note).replace("\r\n", "\n").replace("\r", "\n")
        brief_path.write_bytes(final_brief.encode("utf-8"))

    # Write pre-wired /app/work/draw_figure.py starter if not already authored
    starter_path = work_dir / "draw_figure.py"
    if not starter_path.is_file():
        kind_raw = str(wo.get("figure_kind") or wo.get("kind") or contract.raw_case.get("figure_kind") or "mechanism").lower()
        kind = kind_raw if kind_raw in ("workflow", "structure", "mechanism", "concept", "chart") else "mechanism"
        exp = (wo.get("export") if isinstance(wo.get("export"), dict) else None) or (wo.get("export_spec") if isinstance(wo.get("export_spec"), dict) else {})
        width_mm = float(exp.get("width_mm") or 180.0)
        height_mm = round(min(210.0, max(95.0, width_mm * 0.65)), 1)
        journal = str(exp.get("journal_preset") or exp.get("journal") or wo.get("journal") or "nature")
        title = str(wo.get("title") or contract.case_id).replace('"', "'")
        _write_draw_starter(
            starter_path,
            title=title,
            kind=kind,
            width_mm=width_mm,
            height_mm=height_mm,
            journal=journal,
            table_metas=table_metas,
            case_mode=case_mode,
        )

    elapsed_s = time.time() - t0

    # Persist work_dir/scan_state.json for WO1 workorder SHA-256 tamper audit & primary_svg selection
    wo_sha = ""
    if contract.workorder_path is not None and contract.workorder_path.is_file():
        import hashlib as _hl
        wo_sha = _hl.sha256(contract.workorder_path.read_bytes()).hexdigest()
    scan_state_obj = {
        "case_id": contract.case_id,
        "case_mode": case_mode,
        "case_track": case_track,
        "workorder_path": str(contract.workorder_path) if contract.workorder_path else "",
        "workorder_sha256": wo_sha,
        "primary_svg": str(svg_inv.get("file") or "") if isinstance(svg_inv, dict) else "",
        "scan_started_ts": round(t0, 3),
    }
    (work_dir / "scan_state.json").write_bytes((json.dumps(scan_state_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    # Write atomic partial result.json immediately (AC2, D12)
    partial_payload: dict[str, Any] = {
        "summary": [
            f"Case {contract.case_id}: scan completed in {elapsed_s:.1f}s (mode={case_mode}, status=partial).",
            f"Extracted {len(units)} evidence units ({len(ranked)} ranked) across {len(all_files)} input files.",
            f"Next: {'write patch.txt and run `fig.py patch`' if case_mode == 'provided_svg_patch' else 'author draw_figure.py, execute it, and run `fig.py verify /app/output/figure.svg`'}",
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
            "case_track": case_track,
            "tools_probed": str(tools_path),
            "brief_path": str(brief_path),
            "source_pages": source_page_entries,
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
        source_pages=source_page_entries,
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
    reqs = wo.get("required_elements") or wo.get("requirements") or []
    if reqs:
        lines.append(f"Required elements ({len(reqs)}):")
        for idx, r in enumerate(reqs[:10], 1):
            lines.append(f"  {idx}. {str(r)[:110]}")
    if res.table_metas:
        for tm in res.table_metas[:3]:
            lines.append(f"Table {tm['id']} ({tm['file']}, {tm['row_count']} rows): cols={tm['columns'][:8]}")
    if wo.get("required_edits"):
        lines.append(f"Provided SVG edits: {len(wo['required_edits'])} ops; protected={wo.get('protected_ids', [])}")
    er_std = wo.get("edit_request") or wo.get("revision_request") or wo.get("data_update")
    if er_std:
        lines.append(f"Edit request: {json.dumps(er_std, ensure_ascii=False)[:120]}")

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
        nxt = f"raster original detected; edit & run {res.starter_path}, then run `fig.py verify /app/output/figure.svg --script {res.starter_path}`"
    else:
        nxt = f"edit & run {res.starter_path}, then run `fig.py verify /app/output/figure.svg --script {res.starter_path}`"
    lines.append(f"Elapsed: {res.elapsed_s:.1f}s | Next: {nxt}")
    return "\n".join(lines[:80])

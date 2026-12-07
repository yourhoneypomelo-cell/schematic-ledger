"""Multi-route publication export engine (W4 / T15, AC3, AC10, D11).

Routes (probed at runtime, validated by measurement before acceptance):
  1. chromium   - Playwright Chromium (inline SVG -> 300 DPI PNG + vector embedded-font PDF)
  2. pymupdf    - PyMuPDF (fitz) SVG -> PNG & PDF
  3. matplotlib - Direct vector rendering from FigureLayout (PDF TrueType embedded, PNG, TIFF, EPS)
  4. fallback   - Pure Python stdlib degraded PDF 1.4 & zlib PNG writers (layout figures only)

Disable routes for Gate F testing via `disabled_routes` arg or env `FIG_DISABLE_ROUTES=chromium,pymupdf`.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .layout import FigureLayout, PlacedEdge, PlacedGroup, PlacedNode, Rect
from .measure import MM_PER_INCH, PT_PER_MM, decode_png_rgb_pure_python, measure_pdf, measure_png, measure_svg

# Minimal 5x7 uppercase/ASCII bitmap glyphs for pure-Python stdlib degraded PNG writer
_FONT_5X7 = {
    "A": [0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11],
    "B": [0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E],
    "C": [0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E],
    "D": [0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E],
    "E": [0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F],
    "F": [0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10],
    "G": [0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F],
    "H": [0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11],
    "I": [0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E],
    "J": [0x07, 0x02, 0x02, 0x02, 0x12, 0x12, 0x0C],
    "K": [0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11],
    "L": [0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F],
    "M": [0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11],
    "N": [0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11],
    "O": [0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E],
    "P": [0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10],
    "Q": [0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D],
    "R": [0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11],
    "S": [0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E],
    "T": [0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04],
    "U": [0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E],
    "V": [0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04],
    "W": [0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11],
    "X": [0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11],
    "Y": [0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04],
    "Z": [0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F],
    "0": [0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E],
    "1": [0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E],
    "2": [0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F],
    "3": [0x1E, 0x01, 0x01, 0x0E, 0x01, 0x01, 0x1E],
    "4": [0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02],
    "5": [0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E],
    "6": [0x0E, 0x10, 0x10, 0x1E, 0x11, 0x11, 0x0E],
    "7": [0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08],
    "8": [0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E],
    "9": [0x0E, 0x11, 0x11, 0x0F, 0x01, 0x01, 0x0E],
    "-": [0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00],
    ".": [0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C],
    "/": [0x01, 0x02, 0x02, 0x04, 0x08, 0x08, 0x10],
    " ": [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00],
}


@dataclass
class ExportItem:
    fmt: str  # "png", "pdf", "tiff", "eps"
    path: Optional[Path]
    ok: bool
    route: str
    route_version: str = ""
    degraded: bool = False
    error: str = ""
    attempts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.fmt,
            "path": str(self.path) if self.path and self.ok else "",
            "ok": self.ok,
            "route": self.route,
            "route_version": self.route_version,
            "degraded": self.degraded,
            "error": self.error,
            "attempts": list(self.attempts),
        }


@dataclass
class ExportBundle:
    items: dict[str, ExportItem] = field(default_factory=dict)
    run_failures: list[dict[str, Any]] = field(default_factory=list)

    def path_of(self, fmt: str) -> Optional[Path]:
        it = self.items.get(fmt)
        return it.path if (it and it.ok and it.path) else None


# ---------------------------------------------------------------------------
# Pure-Python PNG helpers (pHYs DPI tag injection & stdlib PNG encoder)
# ---------------------------------------------------------------------------

def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def inject_png_phys(png_path: Path, dpi: int) -> None:
    """Insert or replace the PNG pHYs chunk so DPI metadata equals `dpi` exactly."""
    raw = png_path.read_bytes()
    if len(raw) < 33 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        return
    ppm = max(1, int(round(dpi / 0.0254)))
    phys = _png_chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1))
    out = bytearray(raw[:8])
    pos = 8
    inserted = False
    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk_end = pos + 12 + length
        if ctype != b"pHYs":
            out.extend(raw[pos:chunk_end])
        if ctype == b"IHDR" and not inserted:
            out.extend(phys)
            inserted = True
        pos = chunk_end
        if ctype == b"IEND":
            break
    png_path.write_bytes(bytes(out))


def encode_rgb_png(width: int, height: int, rgb: bytes, dpi: int = 300) -> bytes:
    """Encode flat RGB bytes (width*height*3) into a valid PNG with exact pHYs DPI chunk."""
    raw_rows = bytearray()
    stride = width * 3
    for y in range(height):
        raw_rows.append(0)  # Filter type 0 (None)
        raw_rows.extend(rgb[y * stride : (y + 1) * stride])
    ihdr = _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    ppm = max(1, int(round(dpi / 0.0254)))
    phys = _png_chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1))
    idat = _png_chunk(b"IDAT", zlib.compress(bytes(raw_rows), level=6))
    iend = _png_chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + ihdr + phys + idat + iend


def _hex_to_rgb(hx: str, default: tuple[int, int, int] = (30, 41, 59)) -> tuple[int, int, int]:
    h = (hx or "").strip().lstrip("#")
    if len(h) == 6:
        try:
            return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        except ValueError:
            pass
    return default


def _svg_dimensions_mm(svg_path: Path, layout: Optional[FigureLayout]) -> tuple[float, float]:
    if layout is not None and layout.width_mm > 0 and layout.height_mm > 0:
        return layout.width_mm, layout.height_mm
    info = measure_svg(svg_path, require_standard_layers=False)
    w_mm = info.get("width_mm") or 180.0
    h_mm = info.get("height_mm") or 120.0
    return float(w_mm), float(h_mm)


# ---------------------------------------------------------------------------
# Route 1: Chromium via Playwright + Headless Chrome CLI fallback (Linux Docker safe)
# ---------------------------------------------------------------------------

CHROMIUM_LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
]


def _normalize_legacy_svg_css_for_render(svg_body: str) -> str:
    """Fix legacy CorelDRAW/Inkscape unitless CSS font-size/stroke-width in memory only (never modifies saved SVG)."""
    def _fix_style_block(m: re.Match[str]) -> str:
        open_tag, css_body, close_tag = m.group(1), m.group(2), m.group(3)
        css_body = re.sub(
            r"(font-size\s*:\s*)(-?\d+(?:\.\d+)?)(\s*(?=[;\}\r\n]))",
            lambda fm: f"{fm.group(1)}{abs(float(fm.group(2))):g}px{fm.group(3)}",
            css_body,
            flags=re.IGNORECASE,
        )
        css_body = re.sub(
            r"(stroke-width\s*:\s*)(\d+(?:\.\d+)?)(\s*(?=[;\}\r\n]))",
            r"\g<1>\g<2>px\g<3>",
            css_body,
            flags=re.IGNORECASE,
        )
        return open_tag + css_body + close_tag

    return re.sub(r"(<style\b[^>]*>)(.*?)(</style>)", _fix_style_block, svg_body, flags=re.S | re.IGNORECASE)


def _build_svg_html_wrapper(svg_path: Path, w_mm: float, h_mm: float, dpi: int) -> tuple[str, int, int, float, float, float]:
    """Return (html, vw, vh, scale, w_in, h_in) wrapping SVG cleanly without modifying saved SVG bytes."""
    w_in = w_mm / MM_PER_INCH
    h_in = h_mm / MM_PER_INCH
    w_px = max(64, int(round(w_in * dpi)))
    h_px = max(64, int(round(h_in * dpi)))
    scale = dpi / 96.0
    vw = max(32, int(round(w_px / scale)))
    vh = max(32, int(round(h_px / scale)))

    svg_raw = svg_path.read_text(encoding="utf-8-sig", errors="replace")
    svg_body = re.sub(r"<\?xml[^>]*\?>", "", svg_raw, count=1).strip()
    svg_body = _normalize_legacy_svg_css_for_render(svg_body)
    # For third-party SVGs with numeric width/height and no viewBox (e.g. Inkscape), add viewBox in HTML wrapper only
    m_svg_open = re.search(r"<svg\b[^>]*>", svg_body, flags=re.S)
    if m_svg_open and "viewbox" not in m_svg_open.group(0).lower():
        tag_s = m_svg_open.group(0)
        mw = re.search(r"""\bwidth\s*=\s*["']\s*([0-9.]+)\s*(px|pt|mm|cm|in)?\s*["']""", tag_s, flags=re.I)
        mh = re.search(r"""\bheight\s*=\s*["']\s*([0-9.]+)\s*(px|pt|mm|cm|in)?\s*["']""", tag_s, flags=re.I)
        if mw and mh:
            _unit_to_px = {"px": 1.0, "": 1.0, "pt": 96.0 / 72.0, "mm": 96.0 / 25.4, "cm": 96.0 / 2.54, "in": 96.0}
            vw_u = float(mw.group(1)) * _unit_to_px.get((mw.group(2) or "").lower(), 1.0)
            vh_u = float(mh.group(1)) * _unit_to_px.get((mh.group(2) or "").lower(), 1.0)
            if vw_u > 0 and vh_u > 0:
                vb = f' viewBox="0 0 {vw_u:g} {vh_u:g}"'
                svg_body = svg_body[: m_svg_open.end() - 1] + vb + svg_body[m_svg_open.end() - 1 :]
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>@page{{size:{w_in:.4f}in {h_in:.4f}in;margin:0;}}"
        f"html,body{{margin:0;padding:0;width:{vw}px;height:{vh}px;background:#fff;overflow:hidden;"
        f"font-family:Arial,'Liberation Sans',Helvetica,'DejaVu Sans','WenQuanYi Zen Hei','Microsoft YaHei','PingFang SC','Noto Sans CJK SC',sans-serif;}}"
        f"svg{{width:{vw}px;height:{vh}px;display:block;}}</style></head>"
        f"<body>{svg_body}</body></html>"
    )
    return html, vw, vh, scale, w_in, h_in


def _export_chromium(
    svg_path: Path,
    png_path: Optional[Path],
    pdf_path: Optional[Path],
    w_mm: float,
    h_mm: float,
    dpi: int,
) -> tuple[bool, bool, str, str]:
    """Return (png_ok, pdf_ok, version_str, err_msg)."""
    try:
        import playwright  # type: ignore
        from playwright.sync_api import sync_playwright  # type: ignore

        ver = getattr(playwright, "__version__", "unknown")
        html, vw, vh, scale, w_in, h_in = _build_svg_html_wrapper(svg_path, w_mm, h_mm, dpi)

        png_ok = False
        pdf_ok = False
        with sync_playwright() as p:
            browser = p.chromium.launch(args=list(CHROMIUM_LAUNCH_ARGS), timeout=20000)
            try:
                page = browser.new_page(viewport={"width": vw, "height": vh}, device_scale_factor=scale)
                page.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.url.startswith(("http://", "https://"))
                    else route.continue_(),
                )
                page.set_content(html, wait_until="load", timeout=30000)
                if png_path is not None:
                    png_path.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(png_path), full_page=False, timeout=30000)
                    inject_png_phys(png_path, dpi)
                    png_ok = png_path.is_file() and png_path.stat().st_size > 0
                if pdf_path is not None:
                    pdf_path.parent.mkdir(parents=True, exist_ok=True)
                    page.pdf(
                        path=str(pdf_path),
                        width=f"{w_in:.4f}in",
                        height=f"{h_in:.4f}in",
                        print_background=True,
                        margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                    )
                    pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
            finally:
                browser.close()
        return png_ok, pdf_ok, f"playwright-{ver}", ""
    except Exception as exc:
        return False, False, "", f"chromium_error: {exc}"


def _find_chromium_cli() -> Optional[str]:
    for cand in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        p = shutil.which(cand)
        if p:
            return p
    return None


def _export_chromium_cli(
    svg_path: Path,
    png_path: Optional[Path],
    pdf_path: Optional[Path],
    w_mm: float,
    h_mm: float,
    dpi: int,
) -> tuple[bool, bool, str, str]:
    """System headless Chromium/Chrome CLI fallback (works in Linux Docker without Playwright browsers)."""
    chrome_bin = _find_chromium_cli()
    if not chrome_bin:
        return False, False, "", "chromium_cli_not_found"
    try:
        html, vw, vh, scale, _, _ = _build_svg_html_wrapper(svg_path, w_mm, h_mm, dpi)
        png_ok = False
        pdf_ok = False
        base_flags = [
            chrome_bin,
            "--headless=new",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--hide-scrollbars",
        ]
        with tempfile.TemporaryDirectory() as td:
            html_file = Path(td) / "fig.html"
            html_file.write_text(html, encoding="utf-8")
            url = html_file.as_uri()
            if png_path is not None:
                png_path.parent.mkdir(parents=True, exist_ok=True)
                cmd = base_flags + [
                    f"--window-size={vw},{vh}",
                    f"--force-device-scale-factor={scale:.4f}",
                    f"--screenshot={png_path}",
                    url,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
                if proc.returncode != 0 or not png_path.is_file() or png_path.stat().st_size == 0:
                    # Retry with legacy --headless flag for older Chromium builds
                    cmd_legacy = [c if c != "--headless=new" else "--headless" for c in cmd]
                    subprocess.run(cmd_legacy, capture_output=True, text=True, timeout=25, check=False)
                if png_path.is_file() and png_path.stat().st_size > 0:
                    inject_png_phys(png_path, dpi)
                    png_ok = True
            if pdf_path is not None:
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                cmd = base_flags + [
                    "--no-pdf-header-footer",
                    "--print-to-pdf-no-header",
                    f"--print-to-pdf={pdf_path}",
                    url,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
                if proc.returncode != 0 or not pdf_path.is_file() or pdf_path.stat().st_size == 0:
                    cmd_legacy = [c if c != "--headless=new" else "--headless" for c in cmd]
                    subprocess.run(cmd_legacy, capture_output=True, text=True, timeout=25, check=False)
                pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
        return png_ok, pdf_ok, f"cli-{Path(chrome_bin).name}", ""
    except Exception as exc:
        return False, False, "", f"chromium_cli_error: {exc}"


# ---------------------------------------------------------------------------
# Route 2: PyMuPDF (fitz) SVG -> PNG & PDF (with in-memory MuPDF fidelity preprocessors)
# ---------------------------------------------------------------------------

_UNI_SUB_MAP = str.maketrans("0123456789+-−=()x", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₓ")
_UNI_SUP_MAP = str.maketrans("0123456789+-−=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿ")


def _to_mpl_mathtext(text: str) -> str:
    """Render scientific sub/superscripts via matplotlib native mathtext (zero missing Unicode glyphs in Arial/Liberation)."""
    if not text or "$" in text:
        return text
    try:
        from .svgout import _tokenize_sci_scripts
        runs = _tokenize_sci_scripts(text)
    except Exception:
        return text
    if all(sc == "" for _, sc in runs):
        return text
    out_parts: list[str] = []
    for seg, sc in runs:
        if sc in ("sub", "sup") and seg:
            safe = seg.replace("\u2212", "-")
            if safe and re.match(r"^[A-Za-z0-9.+\-*(),/\s%δ]+$", safe):
                mt_seg = safe.replace("%", r"\%").replace("δ", r"\delta ")
                op = "_" if sc == "sub" else "^"
                out_parts.append(f"$\\mathregular{{{op}{{{mt_seg}}}}}$")
            else:
                out_parts.append(seg)
        else:
            out_parts.append(seg)
    return "".join(out_parts)


def _flatten_svg_gradients_for_pymupdf(svg_text: str) -> str:
    """Flatten url(#grad-...) fills in memory only so MuPDF never renders SVG gradients jet-black."""
    grad_map: dict[str, str] = {}
    grad_refs: dict[str, str] = {}
    for gm in re.finditer(
        r"<(?:linearGradient|radialGradient)\b([^>]*?)(?:/>|>(.*?)</(?:linearGradient|radialGradient)>)",
        svg_text,
        flags=re.S | re.I,
    ):
        attrs = gm.group(1) or ""
        body = gm.group(2) or ""
        m_id = re.search(r'\bid=["\']([^"\']+)["\']', attrs)
        if not m_id:
            continue
        gid = m_id.group(1).strip()
        m_href = re.search(r'\b(?:xlink:)?href=["\']#([^"\']+)["\']', attrs, flags=re.I)
        if m_href:
            grad_refs[gid] = m_href.group(1).strip()
        stops = re.findall(r'stop-color\s*(?:=\s*["\']([^"\']+)["\']|:\s*([^;"\']+))', body, flags=re.I)
        colors = [(a or b).strip() for a, b in stops if (a or b).strip()]
        if colors:
            grad_map[gid] = colors[len(colors) // 2]
    for _ in range(6):
        progressed = False
        for gid, parent in grad_refs.items():
            if gid not in grad_map and parent in grad_map:
                grad_map[gid] = grad_map[parent]
                progressed = True
        if not progressed:
            break
    if not grad_map:
        return svg_text

    def _repl_tag(m: re.Match[str]) -> str:
        tag = m.group(0)
        df = re.search(r'\bdata-fill="([^"]+)"', tag)

        def _sub_attr(um: re.Match[str]) -> str:
            prop, gid = um.group(1), um.group(2).strip()
            if prop.lower() == "fill" and df and df.group(1).strip().startswith("#"):
                return f'{prop}="{df.group(1).strip()}"'
            col = grad_map.get(gid)
            return f'{prop}="{col}"' if col else um.group(0)

        def _sub_css(um: re.Match[str]) -> str:
            prop, gid = um.group(1), um.group(2).strip()
            if prop.lower() == "fill" and df and df.group(1).strip().startswith("#"):
                return f"{prop}:{df.group(1).strip()}"
            col = grad_map.get(gid)
            return f"{prop}:{col}" if col else um.group(0)

        out_t = re.sub(r'\b(fill|stroke)\s*=\s*["\']url\(#([^)]+)\)["\']', _sub_attr, tag, flags=re.I)
        return re.sub(r'\b(fill|stroke)\s*:\s*url\(#([^)]+)\)', _sub_css, out_t, flags=re.I)

    return re.sub(r"<[^>]+url\(#[^)]+\)[^>]*>", _repl_tag, svg_text)


def _merge_inline_tspans_for_pymupdf(svg_text: str) -> str:
    """Merge inline sub/superscript <tspan>s into their line's anchored <tspan> with Unicode scripts (in memory only).

    Prevents MuPDF from stacking centered inline <tspan>s on top of each other while preserving
    legible subscripts/superscripts (CO₂, C₂H₄, Fe²⁺, cm⁻², *CHₓ, FE_Oxygenates).
    """
    def _fix_text_el(m: re.Match[str]) -> str:
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        if "<tspan" not in body.lower():
            return m.group(0)
        m_pfs = re.search(r'\bfont-size=["\']([0-9.]+)', open_tag)
        parent_fs = float(m_pfs.group(1)) if m_pfs else 8.0
        tspans = list(re.finditer(r"<tspan\b([^>]*)>(.*?)</tspan>", body, flags=re.S | re.I))
        if len(tspans) <= 1:
            return m.group(0)
        # Guard (a): skip mixed-text <text> elements containing raw text outside <tspan>
        outside = re.sub(r"<tspan\b[^>]*>.*?</tspan>", "", body, flags=re.S | re.I)
        if outside.strip():
            return m.group(0)
        # Only rewrite when at least one tspan lacks x= and y= (inline sub/sup chunk)
        if all(re.search(r"\b[xy]\s*=", ts.group(1)) for ts in tspans):
            return m.group(0)
        # Guard (b): skip dy-only multiline wrapped <text> elements (abs(dy) >= 0.65 * font_size without x/y)
        for ts in tspans[1:]:
            if not re.search(r"\b[xy]\s*=", ts.group(1)):
                m_dy_chk = re.search(r'\bdy=["\']([-0-9.]+)', ts.group(1))
                if m_dy_chk and abs(float(m_dy_chk.group(1))) >= parent_fs * 0.65:
                    return m.group(0)

        lines_out: list[tuple[str, list[str]]] = []
        cur_line_fs = parent_fs
        for ts in tspans:
            attrs, content = ts.group(1), ts.group(2)
            has_xy = bool(re.search(r"\b[xy]\s*=", attrs))
            m_fs = re.search(r'\bfont-size=["\']([0-9.]+)', attrs)
            ts_fs = float(m_fs.group(1)) if m_fs else None
            m_dy = re.search(r'\bdy=["\']([-0-9.]+)', attrs)
            dy_val = float(m_dy.group(1)) if m_dy else 0.0
            if has_xy or not lines_out:
                cur_line_fs = ts_fs if ts_fs is not None else parent_fs
                lines_out.append((attrs, [content]))
            else:
                is_small = (ts_fs is not None) and (ts_fs < cur_line_fs * 0.90)
                content_norm = content.replace("&minus;", "\u2212").replace("&#8722;", "\u2212")
                if is_small and dy_val > 0.35:
                    if content_norm and all(ch in "0123456789+-−=()x" for ch in content_norm):
                        conv = content_norm.translate(_UNI_SUB_MAP)
                    elif len(content_norm) >= 3 and content_norm[0].isupper():
                        conv = "_" + content_norm
                    else:
                        conv = content
                elif is_small and dy_val < -0.35:
                    if content_norm and all(ch in "0123456789+-−=()n*" for ch in content_norm):
                        conv = content_norm.translate(_UNI_SUP_MAP)
                    else:
                        conv = content
                else:
                    conv = content
                lines_out[-1][1].append(conv)

        rebuilt = "".join(f"<tspan{a}>{''.join(parts)}</tspan>" for a, parts in lines_out)
        return open_tag + rebuilt + close_tag

    return re.sub(r"(<text\b[^>]*>)(.*?)(</text>)", _fix_text_el, svg_text, flags=re.S | re.I)


def _dash_polyline_to_path_d(pts: list[tuple[float, float]], pattern: list[float]) -> str:
    """Subdivide a polyline into explicit dashed SVG M/L subpaths so MuPDF draws true dashes."""
    if len(pts) < 2:
        return ""
    pat = [max(0.5, float(p)) for p in pattern if p > 0]
    if not pat:
        return ""
    if len(pat) % 2 == 1:
        pat = pat * 2
    cmds: list[str] = []
    pat_idx = 0
    rem = pat[0]
    drawing = True
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        dx, dy = x1 - x0, y1 - y0
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-6:
            continue
        ux, uy = dx / seg_len, dy / seg_len
        pos = 0.0
        while pos < seg_len - 1e-6:
            step = min(rem, seg_len - pos)
            sx, sy = x0 + ux * pos, y0 + uy * pos
            ex, ey = x0 + ux * (pos + step), y0 + uy * (pos + step)
            if drawing and step > 0.15:
                cmds.append(f"M {sx:.2f},{sy:.2f} L {ex:.2f},{ey:.2f}")
            pos += step
            rem -= step
            if rem <= 1e-6:
                pat_idx = (pat_idx + 1) % len(pat)
                rem = pat[pat_idx]
                drawing = not drawing
    return " ".join(cmds)


def _rounded_rect_perimeter(x: float, y: float, w: float, h: float, rx: float, ry: float) -> list[tuple[float, float]]:
    r = max(0.0, min(rx or ry or 0.0, w * 0.5, h * 0.5))
    if r <= 0.2:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
    pts: list[tuple[float, float]] = []
    corners = [
        (x + w - r, y + r, -math.pi * 0.5, 0.0),
        (x + w - r, y + h - r, 0.0, math.pi * 0.5),
        (x + r, y + h - r, math.pi * 0.5, math.pi),
        (x + r, y + r, math.pi, math.pi * 1.5),
    ]
    for cx, cy, a0, a1 in corners:
        for k in range(5):
            ang = a0 + (a1 - a0) * (k / 4.0)
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts.append(pts[0])
    return pts


def _expand_dasharray_for_pymupdf(svg_text: str) -> str:
    """Expand stroke-dasharray on <line>/<polyline>/<rect> into explicit dashed <path>s in memory for MuPDF."""
    if "stroke-dasharray" not in svg_text:
        return svg_text

    def _parse_dash(tag: str) -> list[float]:
        m = re.search(r'stroke-dasharray\s*=\s*["\']([^"\']+)["\']', tag, flags=re.I)
        if not m:
            m = re.search(r'stroke-dasharray\s*:\s*([^;"\']+)', tag, flags=re.I)
        if not m or m.group(1).strip().lower() in ("none", ""):
            return []
        nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", m.group(1))
        return [float(v) for v in nums if float(v) > 0]

    def _attr_f(tag: str, name: str, default: float = 0.0) -> float:
        m = re.search(rf'(?<![\w-]){name}\s*=\s*["\']\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(?:px|pt|mm|cm|in)?\s*["\']', tag)
        return float(m.group(1)) if m else default

    def _clean_dash_attrs(tag: str, drop_names: tuple[str, ...]) -> str:
        t = re.sub(r'\s*(?<![\w-])stroke-dasharray\s*=\s*["\'][^"\']*["\']', "", tag, flags=re.I)
        t = re.sub(r"stroke-dasharray\s*:\s*[^;\"']+;?", "", t, flags=re.I)
        for nm in drop_names:
            t = re.sub(rf'\s*(?<![\w-]){nm}\s*=\s*["\'][^"\']*["\']', "", t)
        return t

    def _repl_el(m: re.Match[str]) -> str:
        tag = m.group(0)
        kind = m.group(1).lower()
        pat = _parse_dash(tag)
        if not pat:
            return tag
        pts: list[tuple[float, float]] = []
        drop: tuple[str, ...] = ()
        if kind == "line":
            pts = [(_attr_f(tag, "x1"), _attr_f(tag, "y1")), (_attr_f(tag, "x2"), _attr_f(tag, "y2"))]
            drop = ("x1", "y1", "x2", "y2")
        elif kind == "polyline":
            mp = re.search(r'\bpoints\s*=\s*["\']([^"\']+)["\']', tag)
            if not mp:
                return tag
            nums = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", mp.group(1))]
            pts = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
            drop = ("points",)
        elif kind == "rect":
            # Only expand stroke-only dashed rects (like group borders) to avoid losing fills
            has_fill_none = bool(
                re.search(r'(?<![\w-])fill\s*=\s*["\']none["\']', tag, flags=re.I)
                or re.search(r'(?<![\w-])fill\s*:\s*none\b', tag, flags=re.I)
            )
            if not has_fill_none:
                return tag
            rx = _attr_f(tag, "rx", 0.0)
            ry = _attr_f(tag, "ry", rx)
            pts = _rounded_rect_perimeter(
                _attr_f(tag, "x"), _attr_f(tag, "y"),
                _attr_f(tag, "width"), _attr_f(tag, "height"),
                rx, ry,
            )
            drop = ("x", "y", "width", "height", "rx", "ry")
        d_str = _dash_polyline_to_path_d(pts, pat)
        if not d_str:
            return tag
        inner = _clean_dash_attrs(tag[1 + len(kind) : -2], drop)
        if not re.search(r'\bfill\s*=', inner, flags=re.I):
            inner += ' fill="none"'
        return f'<path d="{d_str}"{inner}/>'

    return re.sub(r"<(line|polyline|rect)\b[^>]*stroke-dasharray[^>]*/>", _repl_el, svg_text, flags=re.S | re.I)


def _path_endpoints_and_tangents(d_str: str) -> Optional[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Parse an SVG path d= string and return (start_pt, start_tangent, end_pt, end_tangent)."""
    tokens = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d_str)
    if not tokens:
        return None
    idx = 0
    cmd = ""
    cx = cy = sx = sy = 0.0
    prev_cp: Optional[tuple[float, float]] = None
    first_pt: Optional[tuple[float, float]] = None
    first_tan: Optional[tuple[float, float]] = None
    last_pt: Optional[tuple[float, float]] = None
    last_tan: Optional[tuple[float, float]] = None

    def _next_f() -> float:
        nonlocal idx
        v = float(tokens[idx])
        idx += 1
        return v

    def _record(p0: tuple[float, float], p1: tuple[float, float], t0: tuple[float, float], t1: tuple[float, float]) -> None:
        nonlocal first_pt, first_tan, last_pt, last_tan
        if first_pt is None:
            first_pt = p0
        if first_tan is None and math.hypot(t0[0], t0[1]) > 1e-6:
            first_tan = t0
        last_pt = p1
        if math.hypot(t1[0], t1[1]) > 1e-6:
            last_tan = t1

    while idx < len(tokens):
        tok = tokens[idx]
        if tok.isalpha():
            cmd = tok
            idx += 1
        elif not cmd:
            break
        try:
            if cmd in ("M", "m"):
                x, y = _next_f(), _next_f()
                if cmd == "m":
                    x, y = cx + x, cy + y
                cx, cy = x, y
                sx, sy = x, y
                if first_pt is None:
                    first_pt = (x, y)
                last_pt = (x, y)
                prev_cp = None
                cmd = "L" if cmd == "M" else "l"
            elif cmd in ("L", "l"):
                x, y = _next_f(), _next_f()
                if cmd == "l":
                    x, y = cx + x, cy + y
                _record((cx, cy), (x, y), (x - cx, y - cy), (x - cx, y - cy))
                cx, cy = x, y
                prev_cp = None
            elif cmd in ("H", "h"):
                x = _next_f()
                if cmd == "h":
                    x = cx + x
                _record((cx, cy), (x, cy), (x - cx, 0.0), (x - cx, 0.0))
                cx = x
                prev_cp = None
            elif cmd in ("V", "v"):
                y = _next_f()
                if cmd == "v":
                    y = cy + y
                _record((cx, cy), (cx, y), (0.0, y - cy), (0.0, y - cy))
                cy = y
                prev_cp = None
            elif cmd in ("C", "c"):
                x1, y1, x2, y2, x, y = _next_f(), _next_f(), _next_f(), _next_f(), _next_f(), _next_f()
                if cmd == "c":
                    x1, y1, x2, y2, x, y = cx + x1, cy + y1, cx + x2, cy + y2, cx + x, cy + y
                t0 = (x1 - cx, y1 - cy) if math.hypot(x1 - cx, y1 - cy) > 1e-4 else (x - cx, y - cy)
                t1 = (x - x2, y - y2) if math.hypot(x - x2, y - y2) > 1e-4 else (x - cx, y - cy)
                _record((cx, cy), (x, y), t0, t1)
                prev_cp = (x2, y2)
                cx, cy = x, y
            elif cmd in ("S", "s"):
                x2, y2, x, y = _next_f(), _next_f(), _next_f(), _next_f()
                if cmd == "s":
                    x2, y2, x, y = cx + x2, cy + y2, cx + x, cy + y
                x1, y1 = (2 * cx - prev_cp[0], 2 * cy - prev_cp[1]) if prev_cp else (cx, cy)
                t0 = (x1 - cx, y1 - cy) if math.hypot(x1 - cx, y1 - cy) > 1e-4 else (x - cx, y - cy)
                t1 = (x - x2, y - y2) if math.hypot(x - x2, y - y2) > 1e-4 else (x - cx, y - cy)
                _record((cx, cy), (x, y), t0, t1)
                prev_cp = (x2, y2)
                cx, cy = x, y
            elif cmd in ("Q", "q"):
                x1, y1, x, y = _next_f(), _next_f(), _next_f(), _next_f()
                if cmd == "q":
                    x1, y1, x, y = cx + x1, cy + y1, cx + x, cy + y
                t0 = (x1 - cx, y1 - cy) if math.hypot(x1 - cx, y1 - cy) > 1e-4 else (x - cx, y - cy)
                t1 = (x - x1, y - y1) if math.hypot(x - x1, y - y1) > 1e-4 else (x - cx, y - cy)
                _record((cx, cy), (x, y), t0, t1)
                prev_cp = (x1, y1)
                cx, cy = x, y
            elif cmd in ("T", "t"):
                x, y = _next_f(), _next_f()
                if cmd == "t":
                    x, y = cx + x, cy + y
                x1, y1 = (2 * cx - prev_cp[0], 2 * cy - prev_cp[1]) if prev_cp else (cx, cy)
                _record((cx, cy), (x, y), (x1 - cx, y1 - cy), (x - x1, y - y1))
                prev_cp = (x1, y1)
                cx, cy = x, y
            elif cmd in ("A", "a"):
                _, _, _, _, _, x, y = _next_f(), _next_f(), _next_f(), _next_f(), _next_f(), _next_f(), _next_f()
                if cmd == "a":
                    x, y = cx + x, cy + y
                _record((cx, cy), (x, y), (x - cx, y - cy), (x - cx, y - cy))
                cx, cy = x, y
                prev_cp = None
            elif cmd in ("Z", "z"):
                _record((cx, cy), (sx, sy), (sx - cx, sy - cy), (sx - cx, sy - cy))
                cx, cy = sx, sy
                prev_cp = None
            else:
                break
        except (IndexError, ValueError):
            break

    if first_pt is None or last_pt is None:
        return None
    ft = first_tan or (last_pt[0] - first_pt[0], last_pt[1] - first_pt[1])
    lt = last_tan or ft
    return first_pt, ft, last_pt, lt


def _expand_markers_for_pymupdf(svg_text: str) -> str:
    """Expand SVG marker-start / marker-end references into explicit sibling geometry in memory for MuPDF."""
    if "marker-" not in svg_text.lower() or "<marker" not in svg_text.lower():
        return svg_text
    marker_kinds: dict[str, str] = {}
    for mm in re.finditer(r"<marker\b([^>]*)>(.*?)</marker>", svg_text, flags=re.S | re.I):
        attrs, body = mm.group(1), mm.group(2)
        m_id = re.search(r'\bid\s*=\s*["\']([^"\']+)["\']', attrs)
        if not m_id:
            continue
        mid = m_id.group(1).strip()
        low = (mid + " " + attrs).lower()
        if any(k in low for k in ("stop", "tbar", "bar", "inhib")):
            marker_kinds[mid] = "stop"
        elif any(k in low for k in ("dot", "circle", "oval")):
            marker_kinds[mid] = "dot"
        else:
            marker_kinds[mid] = "arrow"
    if not marker_kinds:
        return svg_text

    # Infer coordinate-space scale from viewBox/width/height so mm-viewBox SVGs get proportional arrowheads
    vb_max = 1000.0
    m_vb = re.search(r'\bviewBox\s*=\s*["\']([^"\']+)["\']', svg_text[:2000], flags=re.I)
    if m_vb:
        vb_nums = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", m_vb.group(1))]
        if len(vb_nums) >= 4 and max(vb_nums[2], vb_nums[3]) > 0:
            vb_max = max(vb_nums[2], vb_nums[3])
    else:
        mw = re.search(r'<svg\b[^>]*\bwidth\s*=\s*["\']([0-9.]+)', svg_text[:2000], flags=re.I)
        mh = re.search(r'<svg\b[^>]*\bheight\s*=\s*["\']([0-9.]+)', svg_text[:2000], flags=re.I)
        if mw and mh:
            vb_max = max(float(mw.group(1)), float(mh.group(1)), 10.0)

    def _make_head(kind: str, tip: tuple[float, float], tan: tuple[float, float], sw: float, col: str, tfm: str) -> str:
        mag = math.hypot(tan[0], tan[1])
        if mag < 1e-6:
            return ""
        ux, uy = tan[0] / mag, tan[1] / mag
        px, py = -uy, ux
        t_attr = f' transform="{tfm}"' if tfm else ""
        if kind == "stop":
            hw = max(sw * 3.8, min(4.5, vb_max * 0.0028))
            x1, y1 = tip[0] + px * hw, tip[1] + py * hw
            x2, y2 = tip[0] - px * hw, tip[1] - py * hw
            return f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{col}" stroke-width="{max(sw, min(1.5, vb_max * 0.001)):.2f}"{t_attr}/>'
        if kind == "dot":
            dr = max(sw * 1.4, min(2.5, vb_max * 0.0015))
            return f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{dr:.2f}" fill="{col}" stroke="none"{t_attr}/>'
        # Filled Inkscape-style directional arrowhead scaled proportionally to stroke width & viewBox
        alen = max(sw * 4.6, min(7.5, vb_max * 0.0045))
        ahw = alen * 0.45
        ax, ay = tip[0] + ux * (alen * 0.25), tip[1] + uy * (alen * 0.25)
        bx, by = ax - ux * alen, ay - uy * alen
        p1x, p1y = bx + px * ahw, by + py * ahw
        p2x, p2y = bx - px * ahw, by - py * ahw
        return f'<polygon points="{ax:.2f},{ay:.2f} {p1x:.2f},{p1y:.2f} {p2x:.2f},{p2y:.2f}" fill="{col}" stroke="none"{t_attr}/>'

    _mk_ref_pat = r'url\((?:&quot;|["\'])?#([^)\"\'&]+)(?:&quot;|["\'])?\)'

    def _geom_endpoints(kind: str, tag: str) -> Optional[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]]:
        if kind == "path":
            m_d = re.search(r'(?<![\w-])d\s*=\s*["\']([^"\']+)["\']', tag)
            return _path_endpoints_and_tangents(m_d.group(1)) if m_d else None
        if kind == "line":
            def _lf(nm: str) -> float:
                mm = re.search(rf'(?<![\w-]){nm}\s*=\s*["\']\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)', tag)
                return float(mm.group(1)) if mm else 0.0
            p0, p1 = (_lf("x1"), _lf("y1")), (_lf("x2"), _lf("y2"))
            t = (p1[0] - p0[0], p1[1] - p0[1])
            return (p0, t, p1, t) if math.hypot(t[0], t[1]) > 1e-6 else None
        if kind == "polyline":
            mp = re.search(r'\bpoints\s*=\s*["\']([^"\']+)["\']', tag)
            if not mp:
                return None
            nums = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", mp.group(1))]
            pts = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
            if len(pts) < 2:
                return None
            t0 = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
            t1 = (pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
            return pts[0], t0, pts[-1], t1
        return None

    def _repl_el(m: re.Match[str]) -> str:
        tag = m.group(0)
        kind = m.group(1).lower()
        m_end = re.search(rf"marker-end\s*(?:=\s*[\"']|:\s*){_mk_ref_pat}", tag, flags=re.I)
        m_start = re.search(rf"marker-start\s*(?:=\s*[\"']|:\s*){_mk_ref_pat}", tag, flags=re.I)
        if not m_end and not m_start:
            return tag
        parsed = _geom_endpoints(kind, tag)
        if not parsed:
            return tag
        p0, t0, p1, t1 = parsed
        m_sw = re.search(r"stroke-width\s*(?:=\s*[\"']|:\s*)([0-9.]+)", tag, flags=re.I)
        sw = float(m_sw.group(1)) if m_sw else max(0.5, min(2.0, vb_max * 0.0012))
        m_sc = re.search(r"(?<![\w-])stroke\s*(?:=\s*[\"']|:\s*)(#[0-9a-fA-F]{3,6}|rgb\([^)]+\)|[a-zA-Z]+)", tag, flags=re.I)
        col = m_sc.group(1).strip() if (m_sc and m_sc.group(1).strip().lower() != "none") else "#000000"
        m_tf = re.search(r'\btransform\s*=\s*["\']([^"\']+)["\']', tag)
        tfm = m_tf.group(1) if m_tf else ""
        extras: list[str] = []
        if m_end and m_end.group(1).strip() in marker_kinds:
            extras.append(_make_head(marker_kinds[m_end.group(1).strip()], p1, t1, sw, col, tfm))
        if m_start and m_start.group(1).strip() in marker_kinds:
            extras.append(_make_head(marker_kinds[m_start.group(1).strip()], p0, (-t0[0], -t0[1]), sw, col, tfm))
        extras = [e for e in extras if e]
        if not extras:
            return tag
        # Strip expanded marker-end/marker-start (entity-safe for url(&quot;#id&quot;)) so renderers never double-draw heads
        cleaned = re.sub(r'\s*(?<![\w-])marker-(?:end|start)\s*=\s*["\'][^"\']*["\']', "", tag, flags=re.I)
        cleaned = re.sub(r"marker-(?:end|start)\s*:\s*(?:[^;&\"']|&[A-Za-z0-9#]+;)+;?", "", cleaned, flags=re.I)
        return cleaned + "".join(extras)

    return re.sub(
        r"<(path|line|polyline)\b[^>]*marker-(?:end|start)[^>]*?(?:/>|>\s*</\1>)",
        _repl_el,
        svg_text,
        flags=re.S | re.I,
    )


def _export_svg_vector_tools(
    svg_path: Path,
    png_path: Optional[Path],
    pdf_path: Optional[Path],
    w_mm: float,
    h_mm: float,
    dpi: int,
) -> tuple[bool, bool, str, str]:
    """Optional vector SVG renderer (CairoSVG / rsvg-convert) preserving external <marker> and gradients."""
    w_px = max(64, int(round((w_mm / MM_PER_INCH) * dpi)))
    h_px = max(64, int(round((h_mm / MM_PER_INCH) * dpi)))
    png_ok = False
    pdf_ok = False
    try:
        import cairosvg  # type: ignore

        ver = getattr(cairosvg, "__version__", "cairosvg")
        if png_path is not None:
            png_path.parent.mkdir(parents=True, exist_ok=True)
            cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), output_width=w_px, output_height=h_px, background_color="#FFFFFF")
            if png_path.is_file() and png_path.stat().st_size > 0:
                inject_png_phys(png_path, dpi)
                png_ok = True
        if pdf_path is not None:
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            cairosvg.svg2pdf(
                url=str(svg_path), write_to=str(pdf_path), dpi=72.0,
                output_width=w_mm * (72.0 / MM_PER_INCH), output_height=h_mm * (72.0 / MM_PER_INCH),
            )
            pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
        if png_ok or pdf_ok:
            return png_ok, pdf_ok, f"cairosvg-{ver}", ""
    except Exception:
        pass
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        try:
            if png_path is not None:
                png_path.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [rsvg, "-w", str(w_px), "-h", str(h_px), "-b", "white", "-o", str(png_path), str(svg_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                )
                if png_path.is_file() and png_path.stat().st_size > 0:
                    inject_png_phys(png_path, dpi)
                    png_ok = True
            if pdf_path is not None:
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                w_pt = w_mm * (72.0 / MM_PER_INCH)
                h_pt = h_mm * (72.0 / MM_PER_INCH)
                subprocess.run(
                    [rsvg, "-f", "pdf", "-w", f"{w_pt:.2f}", "-h", f"{h_pt:.2f}", "-a", "-o", str(pdf_path), str(svg_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                )
                pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
            if png_ok or pdf_ok:
                return png_ok, pdf_ok, "rsvg-convert", ""
        except Exception:
            pass
    return False, False, "", "svg_vector_tools_unavailable"


def _export_pymupdf(
    svg_path: Path,
    png_path: Optional[Path],
    pdf_path: Optional[Path],
    w_mm: float,
    h_mm: float,
    dpi: int,
) -> tuple[bool, bool, str, str]:
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        ver = getattr(fitz, "VersionBind", getattr(fitz, "__doc__", "fitz"))
        ver_str = str(ver).splitlines()[0][:32]
        raw_svg = svg_path.read_text(encoding="utf-8-sig", errors="replace")
        flat_svg = _normalize_legacy_svg_css_for_render(_flatten_svg_gradients_for_pymupdf(raw_svg))
        flat_svg = _merge_inline_tspans_for_pymupdf(flat_svg)
        flat_svg = _expand_dasharray_for_pymupdf(flat_svg)
        flat_svg = _expand_markers_for_pymupdf(flat_svg)
        doc = fitz.open(stream=flat_svg.encode("utf-8"), filetype="svg")
        page = doc[0]
        target_w_px = max(64, int(round((w_mm / MM_PER_INCH) * dpi)))
        zoom = target_w_px / max(1.0, page.rect.width)

        png_ok = False
        pdf_ok = False
        if png_path is not None:
            png_path.parent.mkdir(parents=True, exist_ok=True)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            pix.save(str(png_path))
            inject_png_phys(png_path, dpi)
            png_ok = png_path.is_file() and png_path.stat().st_size > 0
        if pdf_path is not None:
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            pdf_bytes = doc.convert_to_pdf()
            # Scale PDF page cleanly to exact requested w_mm x h_mm and subset embedded CJK fonts
            src_pdf = fitz.open("pdf", pdf_bytes)
            src_w_mm = src_pdf[0].rect.width / (72.0 / MM_PER_INCH)
            if w_mm > 10.0 and h_mm > 10.0 and abs(src_w_mm - w_mm) > 2.0:
                out_pdf = fitz.open()
                w_pt = w_mm * (72.0 / MM_PER_INCH)
                h_pt = h_mm * (72.0 / MM_PER_INCH)
                new_page = out_pdf.new_page(width=w_pt, height=h_pt)
                new_page.show_pdf_page(fitz.Rect(0, 0, w_pt, h_pt), src_pdf, 0)
                try:
                    out_pdf.subset_fonts()
                    out_pdf.save(str(pdf_path), garbage=4, deflate=True)
                except Exception:
                    out_pdf.save(str(pdf_path), deflate=True)
                out_pdf.close()
            else:
                try:
                    src_pdf.subset_fonts()
                    src_pdf.save(str(pdf_path), garbage=4, deflate=True)
                except Exception:
                    pdf_path.write_bytes(pdf_bytes)
            src_pdf.close()
            pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
        doc.close()
        return png_ok, pdf_ok, f"pymupdf-{ver_str}", ""
    except Exception as exc:
        return False, False, "", f"pymupdf_error: {exc}"


# ---------------------------------------------------------------------------
# Route 3: matplotlib direct vector rendering from FigureLayout (PDF/PNG/TIFF/EPS)
# ---------------------------------------------------------------------------

def _select_mpl_font_stack(primary: str, has_cjk: bool) -> list[str]:
    """Build a verified matplotlib font.sans-serif stack placing an installed CJK font FIRST when CJK text is present."""
    import matplotlib.font_manager as fm  # type: ignore

    latin_base = ["Arial", "Liberation Sans", "Helvetica", "DejaVu Sans"]
    p = (primary or "Arial").strip()
    if p and p.lower() not in ("arial", "liberation sans", "helvetica", "dejavu sans", "sans-serif"):
        latin_base = [p] + latin_base

    if not has_cjk:
        return latin_base

    cjk_candidates = (
        "WenQuanYi Zen Hei",
        "WenQuanYi Micro Hei",
        "Noto Sans CJK SC",
        "Noto Sans SC",
        "Source Han Sans SC",
        "Microsoft YaHei",
        "PingFang SC",
        "SimHei",
        "IPAGothic",
    )
    registered = {f.name for f in fm.fontManager.ttflist}
    cjk_found: list[str] = [c for c in cjk_candidates if c in registered]

    if not cjk_found:
        # Actively probe standard Linux/Windows CJK font files (incl. Debian .ttc collections)
        font_files = (
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
        )
        for fp in font_files:
            if Path(fp).is_file():
                try:
                    fm.fontManager.addfont(fp)
                    nm = fm.FontProperties(fname=fp).get_name()
                    if nm and nm not in cjk_found:
                        cjk_found.append(nm)
                except Exception:
                    continue

    # Also match partial names like "WenQuanYi Zen Hei Mono" / "WenQuanYi Zen Hei Sharp" if exact name absent
    if not cjk_found:
        for f in fm.fontManager.ttflist:
            if any(k in f.name for k in ("WenQuanYi", "Noto Sans CJK", "Source Han", "YaHei", "SimHei", "IPAGothic", "IPAPGothic")):
                if f.name not in cjk_found:
                    cjk_found.append(f.name)

    return cjk_found + [f for f in latin_base if f not in cjk_found]


def _export_matplotlib(
    layout: FigureLayout,
    targets: dict[str, Path],
    dpi: int,
    bound_panels: Optional[list[Any]] = None,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
) -> tuple[dict[str, bool], str, str]:
    results = {k: False for k in targets}
    try:
        import logging
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.patches import Circle, FancyBboxPatch, Polygon  # type: ignore

        from .layout import measure_text_pt

        ver = getattr(matplotlib, "__version__", "unknown")
        plt.rcParams["pdf.fonttype"] = 42  # TrueType embedded fonts!
        plt.rcParams["ps.fonttype"] = 42
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["axes.unicode_minus"] = False

        cjk_chunks = (
            list(layout.title_lines or [])
            + list(layout.caption_lines or [])
            + [n.spec.label for n in layout.nodes]
            + [g.spec.label for g in layout.groups]
            + [e.label_text for e in layout.edges]
            + [li.label for li in (layout.legend_items or [])]
        )
        if bound_panels:
            for bp in bound_panels:
                cjk_chunks.append(bp.panel.title or "")
                cjk_chunks.extend(str(c) for c in (bp.table.columns or []))
                for rw in (bp.table.rows or [])[:20]:
                    cjk_chunks.extend(str(v) for v in rw.values())
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", " ".join(cjk_chunks)))
        plt.rcParams["font.sans-serif"] = _select_mpl_font_stack(layout.font_family or "Arial", has_cjk=has_cjk)
        plt.rcParams["mathtext.default"] = "regular"

        eff_w_mm = float(w_mm) if (w_mm is not None and w_mm > 10.0) else layout.width_mm
        eff_h_mm = float(h_mm) if (h_mm is not None and h_mm > 10.0) else layout.height_mm
        fs = eff_w_mm / max(1.0, layout.width_mm)
        w_in = eff_w_mm / MM_PER_INCH
        h_in = eff_h_mm / MM_PER_INCH
        fig = plt.figure(figsize=(w_in, h_in), dpi=dpi)
        ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
        ax.set_xlim(0.0, layout.width_pt)
        ax.set_ylim(layout.height_pt, 0.0)  # Top-down SVG coordinate system
        ax.axis("off")
        fig.patch.set_facecolor("#FFFFFF")
        ax.set_facecolor("#FFFFFF")

        # 0. Panel a frame when multi-panel figure
        if layout.schematic_letter:
            sr = layout.schematic_rect
            ax.add_patch(FancyBboxPatch(
                (sr.x, sr.y), sr.w, sr.h,
                boxstyle="round,pad=0,rounding_size=4",
                facecolor="#FFFFFF", edgecolor="#E2E8F0", linewidth=0.75 * fs, zorder=0,
            ))

        # 1. Groups
        for g in layout.groups:
            r = g.rect
            ax.add_patch(FancyBboxPatch(
                (r.x, r.y), r.w, r.h,
                boxstyle="round,pad=0,rounding_size=7",
                facecolor=g.fill, alpha=0.72, edgecolor="none", zorder=1,
            ))
            hr = g.header_rect
            ax.add_patch(FancyBboxPatch(
                (hr.x + 0.6, hr.y + 0.6), max(1.0, hr.w - 1.2), max(1.0, hr.h - 0.6),
                boxstyle="round,pad=0,rounding_size=4",
                facecolor=g.header_bg, edgecolor="none", zorder=2,
            ))
            ax.add_patch(FancyBboxPatch(
                (r.x, r.y), r.w, r.h,
                boxstyle="round,pad=0,rounding_size=7",
                facecolor="none", edgecolor=g.stroke, linewidth=1.0 * fs, linestyle="--", zorder=3,
            ))
            ha = {"start": "left", "end": "right", "middle": "center"}.get(g.header_align, "left")
            tx = hr.x + 8.0 if ha == "left" else (hr.x2 - 8.0 if ha == "right" else hr.cx)
            hdr_txt = _to_mpl_mathtext("\n".join(g.label_lines))
            ax.text(
                tx, hr.cy, hdr_txt,
                fontsize=max(5.0, g.font_size * 0.94 * fs), fontweight="bold", color=g.header_text,
                ha=ha, va="center", zorder=4,
            )

        # 2. Nodes (per-line bold/regular hierarchy + accent bar parity + Linux font-width fit guard)
        for n in layout.nodes:
            r = n.rect
            ax.add_patch(FancyBboxPatch(
                (r.x, r.y), r.w, r.h,
                boxstyle=f"round,pad=0,rounding_size={min(n.rx, r.h * 0.45):.1f}",
                facecolor=n.fill, edgecolor=n.stroke, linewidth=1.05 * fs, zorder=4,
            ))
            if n.show_accent_bar:
                ax.add_patch(FancyBboxPatch(
                    (r.x, r.y), 3.2, r.h,
                    boxstyle="round,pad=0,rounding_size=1.5",
                    facecolor=n.accent, edgecolor="none", zorder=4.5,
                ))
            n_lines = n.lines or [n.spec.label]
            total_h = len(n_lines) * n.line_height
            y_start = r.y + (r.h - total_h) * 0.5 + n.line_height * 0.5
            cx_txt = r.cx + (1.4 if n.show_accent_bar else 0.0)
            avail_w = max(16.0, r.w - (10.0 if n.show_accent_bar else 8.0))
            for l_idx, ln in enumerate(n_lines):
                disp_ln = _to_mpl_mathtext(ln)
                is_first = (l_idx == 0)
                base_sz = n.font_size if is_first else n.detail_font_size
                est_w = measure_text_pt(ln, base_sz, bold=is_first) * 1.14
                fit_scale = min(1.0, avail_w / est_w) if est_w > avail_w else 1.0
                ax.text(
                    cx_txt, y_start + l_idx * n.line_height, disp_ln,
                    fontsize=max(4.6, base_sz * 0.94 * fit_scale * fs),
                    fontweight="bold" if is_first else "normal",
                    color=n.text_color if is_first else "#374151",
                    ha="center", va="center", zorder=5,
                )

        # 3. Edges + explicit heads + label pills
        for e in layout.edges:
            if len(e.points) < 2:
                continue
            xs = [pt[0] for pt in e.points]
            ys = [pt[1] for pt in e.points]
            ls = "--" if e.dash else "-"
            ax.plot(xs, ys, color=e.stroke, linewidth=e.stroke_width * fs, linestyle=ls, zorder=6)
            x1, y1 = e.points[-2]
            x2, y2 = e.points[-1]
            dx, dy = x2 - x1, y2 - y1
            seg = math.hypot(dx, dy) or 1.0
            ux, uy = dx / seg, dy / seg
            px, py = -uy, ux
            if e.spec.op in ("->", "=>", "..>", "<->"):
                h_len, h_w = 7.0, 3.2
                bx, by = x2 - ux * h_len, y2 - uy * h_len
                tri = [(x2, y2), (bx + px * h_w, by + py * h_w), (bx - px * h_w, by - py * h_w)]
                fc = "#FFFFFF" if e.spec.op == "..>" else e.stroke
                ax.add_patch(Polygon(tri, closed=True, facecolor=fc, edgecolor=e.stroke, linewidth=1.1 * fs, zorder=7))
                if e.spec.op == "<->":
                    sx0, sy0 = e.points[0]
                    sx1, sy1 = e.points[1]
                    sdx, sdy = sx0 - sx1, sy0 - sy1
                    sseg = math.hypot(sdx, sdy) or 1.0
                    sux, suy = sdx / sseg, sdy / sseg
                    spx, spy = -suy, sux
                    sbx, sby = sx0 - sux * h_len, sy0 - suy * h_len
                    stri = [(sx0, sy0), (sbx + spx * h_w, sby + spy * h_w), (sbx - spx * h_w, sby - spy * h_w)]
                    ax.add_patch(Polygon(stri, closed=True, facecolor=e.stroke, edgecolor=e.stroke, linewidth=1.1 * fs, zorder=7))
            elif e.spec.op == "-|":
                bx, by = x2 - ux * 1.4, y2 - uy * 1.4
                ax.plot([bx + px * 4.6, bx - px * 4.6], [by + py * 4.6, by - py * 4.6],
                        color=e.stroke, linewidth=max(1.8, e.stroke_width * 1.3) * fs, zorder=7)
            elif e.spec.op == "--":
                ax.add_patch(Circle((x2, y2), radius=2.2, facecolor=e.stroke, edgecolor="none", zorder=7))
                ax.add_patch(Circle(e.points[0], radius=2.2, facecolor=e.stroke, edgecolor="none", zorder=7))
            if e.label_rect and e.label_text:
                lr = e.label_rect
                ax.add_patch(FancyBboxPatch(
                    (lr.x, lr.y), lr.w, lr.h,
                    boxstyle="round,pad=0,rounding_size=2.5",
                    facecolor="#FFFFFF", alpha=0.94, edgecolor="#E2E8F0", linewidth=0.55 * fs, zorder=8,
                ))
                lbl_disp = _to_mpl_mathtext("\n".join(e.label_lines))
                ax.text(
                    lr.cx, lr.cy, lbl_disp,
                    fontsize=max(4.8, e.label_font_size * 0.90 * fs), color="#1F2937",
                    ha="center", va="center", zorder=9,
                )

        # 4. Data panels (full parity: bar, hbar, line, scatter+OLS, scale=log, hline/vline halo pills, 2D panels)
        if bound_panels:
            from .data import (
                _fit_hbar_cat_label,
                _format_num,
                _format_sci_label,
                _format_tick_val,
                _nice_axis_bounds,
                _parse_float,
                _plain_sci_text,
                _resolve_col_selector,
            )

            def _mpl_tick(tv: float, is_log_ax: bool) -> str:
                if is_log_ax and tv > 0:
                    lv = math.log10(tv)
                    rl = round(lv)
                    if abs(lv - rl) < 1e-4:
                        return f"$\\mathregular{{10^{{{int(rl)}}}}}$"
                return _format_num(tv)

            def _draw_ref_lines_mpl(bp_ref: Any) -> None:
                for rh in (getattr(bp_ref, "ref_hlines", None) or []):
                    ax.plot(
                        [rh["x1"], rh["x2"]], [rh["y1"], rh["y2"]],
                        color="#334155", linewidth=0.90 * fs, linestyle="--", dashes=(4, 2.5), zorder=8,
                    )
                    if rh.get("pill"):
                        px, py, pw, ph = rh["pill"]
                        ax.add_patch(FancyBboxPatch(
                            (px, py), pw, ph, boxstyle="round,pad=0,rounding_size=1.6",
                            facecolor="#FFFFFF", alpha=0.94, edgecolor="#CBD5E1", linewidth=0.45 * fs, zorder=9,
                        ))
                        ax.text(
                            rh["tx"], rh["ty"], _to_mpl_mathtext(rh.get("disp_label") or rh.get("label", "")),
                            fontsize=max(4.5, 5.6 * fs), fontweight="bold", color="#1E293B",
                            ha="center", va="center", zorder=10,
                        )
                for rv in (getattr(bp_ref, "ref_vlines", None) or []):
                    ax.plot(
                        [rv["x1"], rv["x2"]], [rv["y1"], rv["y2"]],
                        color="#334155", linewidth=0.90 * fs, linestyle="--", dashes=(4, 2.5), zorder=8,
                    )
                    if rv.get("pill"):
                        px, py, pw, ph = rv["pill"]
                        ax.add_patch(FancyBboxPatch(
                            (px, py), pw, ph, boxstyle="round,pad=0,rounding_size=1.6",
                            facecolor="#FFFFFF", alpha=0.94, edgecolor="#CBD5E1", linewidth=0.45 * fs, zorder=9,
                        ))
                        ax.text(
                            rv["tx"], rv["ty"], _to_mpl_mathtext(rv.get("disp_label") or rv.get("label", "")),
                            fontsize=max(4.5, 5.6 * fs), fontweight="bold", color="#1E293B",
                            ha="center", va="center", zorder=10,
                        )

            for bp in bound_panels:
                pr = bp.panel.rect
                pspec = bp.panel.spec
                ax.add_patch(FancyBboxPatch(
                    (pr.x, pr.y), pr.w, pr.h,
                    boxstyle="round,pad=0,rounding_size=4",
                    facecolor="#FFFFFF", edgecolor="#CBD5E1", linewidth=0.80 * fs, zorder=3,
                ))
                x_col = _resolve_col_selector(pspec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
                y_spec = pspec.y or bp.data_spec.value or (bp.table.columns[1] if len(bp.table.columns) > 1 else "")
                y_cols = [_resolve_col_selector(c.strip(), bp.table) for c in y_spec.split(",") if c.strip()]
                err_spec = pspec.err or bp.data_spec.err or ""
                err_cols = [_resolve_col_selector(c.strip(), bp.table) for c in err_spec.split(",") if c.strip()] if err_spec else []
                explicit_ylabel = (getattr(pspec, "ylabel", "") or pspec.extra.get("ylabel") or pspec.extra.get("y_label") or "").strip()
                explicit_xlabel = (getattr(pspec, "xlabel", "") or pspec.extra.get("xlabel") or pspec.extra.get("x_label") or "").strip()
                chart_kind = pspec.chart.lower()
                title_raw = pspec.title or (
                    f"{_format_sci_label(explicit_ylabel or pspec.unit or y_spec)} by {_format_sci_label(explicit_xlabel or x_col)}"
                    if (explicit_ylabel or pspec.unit or y_spec)
                    else bp.panel.title
                )
                t_lines = list(getattr(bp, "title_lines", None) or [title_raw])
                title_extra = max(0, len(t_lines) - 1) * 9.5
                ax.text(pr.x + 8.0, pr.y + 11.5, bp.panel.letter,
                        fontsize=max(6.0, 10.2 * fs), fontweight="bold", color="#0F172A", ha="left", va="center", zorder=4)
                for ti_idx, t_ln in enumerate(t_lines):
                    ax.text(pr.x + 22.0, pr.y + 11.5 + ti_idx * 9.5, _to_mpl_mathtext(t_ln),
                            fontsize=max(5.5, 7.6 * fs), fontweight="bold", color="#1E293B", ha="left", va="center", zorder=4)

                pl = bp.plot_rect
                x0, x1 = pl.x, pl.x2
                y0, y1 = pl.y, pl.y2
                rows = bp.table.rows

                if chart_kind == "hbar":
                    is_log_x = (getattr(bp, "x_scale", "linear") == "log")
                    xmin_v, xmax_v = bp.x_min, bp.x_max
                    lxmin_m = math.log10(max(xmin_v, 1e-300)) if is_log_x else 0.0
                    xspan_m = (math.log10(max(xmax_v, 1e-300)) - lxmin_m) if is_log_x else ((xmax_v - xmin_v) or 1.0)
                    if abs(xspan_m) < 1e-12:
                        xspan_m = 1.0

                    def _hxpt(val: float) -> float:
                        if is_log_x:
                            return x0 + ((math.log10(max(val, 1e-300)) - lxmin_m) / xspan_m) * (x1 - x0)
                        return x0 + ((val - xmin_v) / xspan_m) * (x1 - x0)

                    n_s = max(1, len(y_cols))
                    h_leg_cats = list(bp.legend_cats) if getattr(bp, "legend_cats", None) is not None else (list(y_cols) if n_s > 1 else [])
                    if h_leg_cats:
                        leg_title = (bp.data_spec.legend or "").strip()
                        leg_y = pr.y + 24.5 + title_extra
                        cur_x = x0
                        if leg_title:
                            ax.text(cur_x, leg_y, f"{leg_title}:", fontsize=max(4.8, 6.0 * fs),
                                    fontweight="bold", color="#475569", ha="left", va="center", zorder=6)
                            cur_x += measure_text_pt(f"{leg_title}:", 6.2, bold=True) + 8.0
                        for cat in h_leg_cats:
                            col_hex = bp.color_map.get(cat, "#0072B2")
                            disp_c = _format_sci_label(cat)
                            iw = 10.0 + measure_text_pt(_plain_sci_text(disp_c), 6.2) + 11.0
                            if cur_x > x0 + 1.0 and cur_x + iw > pr.x2 - 8.0:
                                cur_x = x0
                                leg_y += 8.5
                            ax.add_patch(FancyBboxPatch(
                                (cur_x, leg_y - 3.0), 7.5, 6.0, boxstyle="round,pad=0,rounding_size=1.0",
                                facecolor=col_hex, edgecolor="#334155", linewidth=0.45 * fs, zorder=6,
                            ))
                            ax.text(cur_x + 10.0, leg_y, _to_mpl_mathtext(disp_c), fontsize=max(4.8, 6.0 * fs),
                                    color="#1E293B", ha="left", va="center", zorder=6)
                            cur_x += iw

                    ref_vs = list(getattr(bp, "ref_vlines", None) or [])
                    has_zero_v = any(abs(rv["value"]) < 1e-9 for rv in ref_vs)
                    xt_list = list(getattr(bp, "x_ticks", None) or [])
                    for tv in xt_list:
                        tx = _hxpt(tv)
                        if tx < x0 - 0.5 or tx > x1 + 0.5:
                            continue
                        near_rv = any(abs(tx - rv["x1"]) < 0.85 for rv in ref_vs)
                        if abs(tv - xmin_v) > 1e-9 and not near_rv:
                            ax.plot([tx, tx], [y0, y1], color="#E2E8F0", linewidth=0.60 * fs, linestyle="--", zorder=4)
                        ax.plot([tx, tx], [y1, y1 + 3.0], color="#334155", linewidth=0.70 * fs, zorder=5)
                        ax.text(tx, y1 + 5.5, _mpl_tick(tv, is_log_x), fontsize=max(4.8, 5.8 * fs),
                                color="#334155", ha="center", va="top", zorder=6)
                    if is_log_x and xmin_v > 0 and xmax_v > xmin_v:
                        e0_h = int(round(math.log10(xmin_v)))
                        e1_h = int(round(math.log10(xmax_v)))
                        if 0 < (e1_h - e0_h) <= 7 and len(xt_list) == (e1_h - e0_h) + 1:
                            for dec in range(e0_h, e1_h):
                                for mult in range(2, 10):
                                    mv = mult * (10.0 ** dec)
                                    if xmin_v < mv < xmax_v:
                                        mx = _hxpt(mv)
                                        ax.plot([mx, mx], [y1, y1 + 1.6], color="#64748B", linewidth=0.55 * fs, zorder=5)

                    ax.plot([x0, x0, x1], [y0, y1, y1], color="#334155", linewidth=0.75 * fs, zorder=5)
                    zx = _hxpt(xmin_v if is_log_x else min(max(xmin_v, 0.0), xmax_v))
                    if (not is_log_x) and xmin_v < 0 < xmax_v and not has_zero_v:
                        ax.plot([zx, zx], [y0, y1], color="#475569", linewidth=0.70 * fs, zorder=5)

                    x_axis_h = _to_mpl_mathtext(_format_sci_label(explicit_xlabel or pspec.unit or bp.data_spec.unit or (y_cols[0] if y_cols else "")))
                    y_axis_h = _to_mpl_mathtext(_format_sci_label(explicit_ylabel)) if explicit_ylabel else ""
                    if x_axis_h:
                        ax.text(0.5 * (x0 + x1), pr.y2 - 5.5, x_axis_h, fontsize=max(4.8, 6.2 * fs),
                                fontweight="bold", color="#1E293B", ha="center", va="center", zorder=6)
                    avail_cw = max(24.0, (x0 - pr.x) - (18.0 if y_axis_h else 10.0) - 5.5)
                    if y_axis_h:
                        max_cw = min(
                            avail_cw,
                            max((measure_text_pt(_plain_sci_text(str(rw.get(x_col, ""))), 6.3, bold=True) for rw in rows), default=24.0),
                        )
                        ax.text(max(pr.x + 10.5, x0 - 5.5 - max_cw - 7.5), 0.5 * (y0 + y1), y_axis_h,
                                fontsize=max(4.8, 6.1 * fs), fontweight="bold", color="#1E293B",
                                ha="center", va="center", rotation=90, zorder=6)

                    n_r = len(rows)
                    if n_r > 0:
                        band_y1 = y0 + float(getattr(bp, "hbar_top_pad", 0.0) or 0.0)
                        slot_h = max(20.0, y1 - band_y1) / n_r
                        bh = min(22.0, (slot_h * 0.66) / n_s)
                        for idx_m, rw in enumerate(rows):
                            klbl = str(rw.get(x_col, ""))
                            cy = band_y1 + (idx_m + 0.5) * slot_h
                            ax.plot([x0 - 3.0, x0], [cy, cy], color="#334155", linewidth=0.80 * fs, zorder=5)
                            cat_lns = _fit_hbar_cat_label(klbl, avail_cw, 6.3, slot_h)
                            disp_klbl = "\n".join(_to_mpl_mathtext(ln) for ln in cat_lns)
                            ax.text(x0 - 5.5, cy, disp_klbl, fontsize=max(4.8, 6.1 * fs),
                                    fontweight="bold", color="#1E293B", ha="right", va="center",
                                    linespacing=1.15, zorder=6)
                            for s_i, vc in enumerate(y_cols):
                                fv = _parse_float(rw.get(vc, ""))
                                if fv is None or (is_log_x and fv <= 0):
                                    continue
                                by = cy - (bh * n_s) * 0.5 + s_i * bh
                                vx = _hxpt(fv)
                                bx = min(vx, zx)
                                bw = max(0.8, abs(vx - zx))
                                cat_k = klbl if n_s == 1 else vc
                                col = bp.color_map.get(cat_k, "#0072B2")
                                ax.add_patch(FancyBboxPatch(
                                    (bx, by), bw, bh, boxstyle="round,pad=0,rounding_size=1.4",
                                    facecolor=col, alpha=0.88, edgecolor="#1E293B", linewidth=0.65 * fs, zorder=5,
                                ))
                                ev = 0.0
                                use_ec = err_cols[s_i] if s_i < len(err_cols) else (err_cols[0] if len(err_cols) == 1 and n_s == 1 else "")
                                if use_ec:
                                    ev_raw = _parse_float(rw.get(use_ec, ""))
                                    ev = abs(ev_raw) if ev_raw is not None else 0.0
                                eb_cy = by + bh * 0.5
                                r_edge, l_edge = bx + bw, bx
                                if ev > 0:
                                    ex1 = _hxpt(max(xmin_v, fv - ev))
                                    ex2 = _hxpt(min(xmax_v, fv + ev))
                                    cap = min(3.4, bh * 0.28)
                                    ax.plot([ex1, ex2], [eb_cy, eb_cy], color="#1E293B", linewidth=0.90 * fs, zorder=6)
                                    ax.plot([ex1, ex1], [eb_cy - cap, eb_cy + cap], color="#1E293B", linewidth=0.90 * fs, zorder=6)
                                    ax.plot([ex2, ex2], [eb_cy - cap, eb_cy + cap], color="#1E293B", linewidth=0.90 * fs, zorder=6)
                                    r_edge = max(r_edge, ex2)
                                    l_edge = min(l_edge, ex1)
                                if fv < 0:
                                    ax.text(max(x0 + 2.0, l_edge - 3.0), eb_cy, _format_num(fv),
                                            fontsize=max(4.5, 5.7 * fs), fontweight="bold", color="#0F172A",
                                            ha="right", va="center", zorder=7)
                                else:
                                    ax.text(min(pr.x2 - 3.0, r_edge + 3.5), eb_cy, _format_num(fv),
                                            fontsize=max(4.5, 5.7 * fs), fontweight="bold", color="#0F172A",
                                            ha="left", va="center", zorder=7)
                    _draw_ref_lines_mpl(bp)
                    continue

                y_axis_lbl = _to_mpl_mathtext(_format_sci_label(explicit_ylabel or pspec.unit or bp.data_spec.unit or (y_cols[0] if y_cols else "")))
                x_lbl_plain = _format_sci_label(explicit_xlabel) if explicit_xlabel else (
                    _format_sci_label(x_col).capitalize()
                    if (x_col.islower() and not re.search(r"\d", x_col))
                    else _format_sci_label(x_col)
                )
                x_axis_lbl = _to_mpl_mathtext(x_lbl_plain)

                is_log_y = (getattr(bp, "y_scale", "linear") == "log")
                ymin_v, ymax_v = bp.y_min, bp.y_max
                lymin_m = math.log10(max(ymin_v, 1e-300)) if is_log_y else 0.0
                yspan = (math.log10(max(ymax_v, 1e-300)) - lymin_m) if is_log_y else ((ymax_v - ymin_v) or 1.0)
                if abs(yspan) < 1e-12:
                    yspan = 1.0

                def _ypt(val: float) -> float:
                    if is_log_y:
                        return y1 - ((math.log10(max(val, 1e-300)) - lymin_m) / yspan) * (y1 - y0)
                    return y1 - ((val - ymin_v) / yspan) * (y1 - y0)

                color_by_col = _resolve_col_selector(getattr(pspec, "color_by", "") or "", bp.table) if getattr(pspec, "color_by", "") else ""
                # Data legend strip above plot area (reuses BoundPanel.legend_cats for 100% SVG/DT1 parity)
                if getattr(bp, "legend_cats", None) is not None:
                    categories = list(bp.legend_cats)
                elif chart_kind == "bar" and len(y_cols) == 1:
                    categories = [row.get(x_col, "") for row in rows if row.get(x_col, "")]
                elif chart_kind == "scatter" and color_by_col and len(y_cols) == 1:
                    categories = list(bp.color_map.keys())
                else:
                    categories = list(y_cols)
                if categories:
                    leg_title = (bp.data_spec.legend or "").strip()
                    cx_probe = x0 + (measure_text_pt(f"{leg_title}:", 6.2, bold=True) + 8.0 if leg_title else 0.0)
                    multi_leg = False
                    for cat in categories:
                        dc_p = _format_sci_label(cat) if (chart_kind != "bar" or len(y_cols) > 1) else cat
                        iw_p = 10.0 + measure_text_pt(_plain_sci_text(dc_p), 6.2) + 11.0
                        if cx_probe > x0 + 1.0 and cx_probe + iw_p > pr.x2 - 8.0:
                            multi_leg = True
                            break
                        cx_probe += iw_p
                    leg_y = pr.y + (22.5 if multi_leg else 24.5) + title_extra
                    leg_step = 8.5 if multi_leg else 9.5
                    cur_x = x0
                    if leg_title:
                        ax.text(cur_x, leg_y, f"{leg_title}:", fontsize=max(4.8, 6.0 * fs),
                                fontweight="bold", color="#475569", ha="left", va="center", zorder=6)
                        cur_x += measure_text_pt(f"{leg_title}:", 6.2, bold=True) + 8.0
                    for cat in categories:
                        col_hex = bp.color_map.get(cat, "#0072B2")
                        disp_cat_plain = _format_sci_label(cat) if (chart_kind != "bar" or len(y_cols) > 1) else cat
                        disp_cat = _to_mpl_mathtext(disp_cat_plain)
                        item_w = 10.0 + measure_text_pt(_plain_sci_text(disp_cat_plain), 6.2) + 11.0
                        if cur_x > x0 + 1.0 and cur_x + item_w > pr.x2 - 8.0:
                            cur_x = x0
                            leg_y += leg_step
                        ax.add_patch(FancyBboxPatch(
                            (cur_x, leg_y - 3.0), 7.5, 6.0, boxstyle="round,pad=0,rounding_size=1.0",
                            facecolor=col_hex, edgecolor="#334155", linewidth=0.45 * fs, zorder=6,
                        ))
                        ax.text(cur_x + 10.0, leg_y, disp_cat, fontsize=max(4.8, 6.0 * fs),
                                color="#1E293B", ha="left", va="center", zorder=6)
                        cur_x += item_w

                ref_hs = list(getattr(bp, "ref_hlines", None) or [])
                has_zero_h = any(abs(rh["value"]) < 1e-9 for rh in ref_hs)
                # Y ticks & horizontal dashed gridlines (reuse SVG's exact ticks for 100% route parity)
                if getattr(bp, "y_ticks", None):
                    ticks = list(bp.y_ticks)
                else:
                    _, _, ticks = _nice_axis_bounds(ymin_v, ymax_v, include_zero=(chart_kind == "bar"))
                vis_ticks = [tv for tv in ticks if ymin_v - 1e-9 <= tv <= ymax_v + 1e-9]
                if len(vis_ticks) < 2:
                    vis_ticks = [ymin_v + i * ((ymax_v - ymin_v) / 4.0) for i in range(5)]
                max_yt_w = max((measure_text_pt(_plain_sci_text(_format_tick_val(tv, is_log=is_log_y)), 6.2) for tv in vis_ticks), default=10.0)
                for tv in vis_ticks:
                    ty = _ypt(tv)
                    near_rh = any(abs(ty - rh["y1"]) < 0.85 for rh in ref_hs)
                    if abs(tv - ymin_v) > 1e-9 and not near_rh:
                        ax.plot([x0, x1], [ty, ty], color="#E2E8F0", linewidth=0.60 * fs, linestyle="--", zorder=4)
                    ax.plot([x0 - 3.0, x0], [ty, ty], color="#334155", linewidth=0.70 * fs, zorder=5)
                    ax.text(x0 - 5.5, ty, _mpl_tick(tv, is_log_y), fontsize=max(4.8, 6.0 * fs),
                            color="#334155", ha="right", va="center", zorder=6)
                if is_log_y and ymin_v > 0 and ymax_v > ymin_v:
                    e0_y = int(round(math.log10(ymin_v)))
                    e1_y = int(round(math.log10(ymax_v)))
                    if 0 < (e1_y - e0_y) <= 7 and len(vis_ticks) == (e1_y - e0_y) + 1:
                        for dec in range(e0_y, e1_y):
                            for mult in range(2, 10):
                                mv = mult * (10.0 ** dec)
                                if ymin_v < mv < ymax_v:
                                    my = _ypt(mv)
                                    ax.plot([x0 - 1.6, x0], [my, my], color="#64748B", linewidth=0.55 * fs, zorder=5)

                ax.plot([x0, x0, x1], [y0, y1, y1], color="#334155", linewidth=0.75 * fs, zorder=5)
                if (not is_log_y) and ymin_v < 0 < ymax_v and not has_zero_h:
                    zy = _ypt(0.0)
                    ax.plot([x0, x1], [zy, zy], color="#475569", linewidth=0.70 * fs, zorder=5)

                # Rotated Y-axis title & X-axis title
                if y_axis_lbl:
                    yl_x = max(pr.x + 10.5, x0 - 5.5 - max_yt_w - 8.5)
                    ax.text(yl_x, 0.5 * (y0 + y1), y_axis_lbl, fontsize=max(4.8, 6.1 * fs),
                            fontweight="bold", color="#1E293B", ha="center", va="center", rotation=90, zorder=6)
                if x_axis_lbl:
                    ax.text(0.5 * (x0 + x1), pr.y2 - 5.5, x_axis_lbl, fontsize=max(4.8, 6.2 * fs),
                            fontweight="bold", color="#1E293B", ha="center", va="center", zorder=6)

                n_m = max(1, len(rows))
                slot = (x1 - x0) / n_m
                if chart_kind == "scatter":
                    xmin_sc, xmax_sc = bp.x_min, bp.x_max
                    xspan_sc = (xmax_sc - xmin_sc) or 1.0

                    def _sxpt(xv: float) -> float:
                        return x0 + ((xv - xmin_sc) / xspan_sc) * (x1 - x0)

                    ref_vs = list(getattr(bp, "ref_vlines", None) or [])
                    for txv in (getattr(bp, "x_ticks", None) or []):
                        tx = _sxpt(txv)
                        if tx < x0 - 0.5 or tx > x1 + 0.5:
                            continue
                        near_rv = any(abs(tx - rv["x1"]) < 0.85 for rv in ref_vs)
                        if abs(txv - xmin_sc) > 1e-9 and not near_rv:
                            ax.plot([tx, tx], [y0, y1], color="#E2E8F0", linewidth=0.60 * fs, linestyle="--", zorder=4)
                        ax.plot([tx, tx], [y1, y1 + 3.0], color="#334155", linewidth=0.70 * fs, zorder=5)
                        ax.text(tx, y1 + 5.5, _format_num(txv), fontsize=max(4.8, 5.8 * fs),
                                color="#334155", ha="center", va="top", zorder=6)

                    markers_sc = ("o", "s", "D", "^")
                    if color_by_col and len(y_cols) == 1:
                        yc0 = y_cols[0]
                        ec0 = err_cols[0] if err_cols else ""
                        s_groups = [(i_g, g_nm, yc0, ec0) for i_g, g_nm in enumerate(categories)]
                    else:
                        s_groups = [(i_g, yc, yc, err_cols[i_g] if i_g < len(err_cols) else "") for i_g, yc in enumerate(y_cols)]
                    for s_i, g_nm, yc, ec in s_groups:
                        col = bp.color_map.get(g_nm, "#0072B2")
                        mk = markers_sc[s_i % len(markers_sc)]
                        sxs, sys_l = [], []
                        for rw in rows:
                            if color_by_col and len(y_cols) == 1 and (rw.get(color_by_col, "").strip() or yc) != g_nm:
                                continue
                            xv = _parse_float(rw.get(x_col, ""))
                            yv = _parse_float(rw.get(yc, ""))
                            if xv is None or yv is None:
                                continue
                            if is_log_y and yv <= 0:
                                continue
                            cx, cy = _sxpt(xv), _ypt(yv)
                            sxs.append(cx)
                            sys_l.append(cy)
                            if ec:
                                ev_raw = _parse_float(rw.get(ec, ""))
                                ev = abs(ev_raw) if ev_raw is not None else 0.0
                                if ev > 0:
                                    ey_hi = _ypt(min(ymax_v, yv + ev))
                                    ey_lo = _ypt(max(ymin_v, yv - ev))
                                    ax.plot([cx, cx], [ey_hi, ey_lo], color=col, linewidth=0.85 * fs, zorder=5)
                                    ax.plot([cx - 2.8, cx + 2.8], [ey_hi, ey_hi], color=col, linewidth=0.85 * fs, zorder=5)
                                    ax.plot([cx - 2.8, cx + 2.8], [ey_lo, ey_lo], color=col, linewidth=0.85 * fs, zorder=5)
                        if sxs:
                            ax.scatter(sxs, sys_l, s=(4.6 * fs) ** 2, c=col, marker=mk, edgecolors="none", alpha=0.90, zorder=6)

                    for ols_m in (getattr(bp, "scatter_ols", None) or []):
                        ax.plot(
                            [ols_m["x1"], ols_m["x2"]], [ols_m["y1"], ols_m["y2"]],
                            color=ols_m["color"], linewidth=1.15 * fs, linestyle="--", dashes=(4, 2.5), zorder=7,
                        )
                        if ols_m.get("pill"):
                            px, py, pw, ph = ols_m["pill"]
                            ax.add_patch(FancyBboxPatch(
                                (px, py), pw, ph, boxstyle="round,pad=0,rounding_size=1.6",
                                facecolor="#FFFFFF", alpha=0.93, edgecolor=ols_m["color"], linewidth=0.50 * fs, zorder=8,
                            ))
                            ax.text(
                                ols_m["tx"], ols_m["ty"], _to_mpl_mathtext(ols_m["label"]),
                                fontsize=max(4.4, 5.4 * fs), fontweight="bold", color=ols_m["color"],
                                ha="center", va="center", zorder=9,
                            )
                elif chart_kind == "line":
                    x_nums_m: list[Optional[float]] = [_parse_float(rw.get(x_col, "")) for rw in rows]
                    if all(v is not None for v in x_nums_m) and len(set(x_nums_m)) > 1:
                        raw_lo = min(v for v in x_nums_m if v is not None)
                        raw_hi = max(v for v in x_nums_m if v is not None)
                        xm_lo = min(raw_lo, bp.x_min) if getattr(bp, "x_max", 0.0) > getattr(bp, "x_min", 0.0) else raw_lo
                        xm_hi = max(raw_hi, bp.x_max) if getattr(bp, "x_max", 0.0) > getattr(bp, "x_min", 0.0) else raw_hi
                        pad_m = (x1 - x0) * 0.06
                        use_log_xm = (getattr(bp, "x_scale", "") == "log") or (raw_lo > 0.0 and (raw_hi / raw_lo) >= 100.0)
                        if use_log_xm and xm_lo > 0.0:
                            lxm_lo = math.log10(max(xm_lo, 1e-300))
                            lxm_sp = (math.log10(max(xm_hi, 1e-300)) - lxm_lo) or 1.0
                            _lxpt = lambda i_m: x0 + pad_m + ((math.log10(max(x_nums_m[i_m], 1e-300)) - lxm_lo) / lxm_sp) * ((x1 - x0) - 2.0 * pad_m)  # type: ignore[arg-type]
                        else:
                            xm_sp = (xm_hi - xm_lo) or 1.0
                            _lxpt = lambda i_m: x0 + pad_m + ((x_nums_m[i_m] - xm_lo) / xm_sp) * ((x1 - x0) - 2.0 * pad_m)  # type: ignore[operator]
                    else:
                        _lxpt = lambda i_m: x0 + (i_m + 0.5) * slot
                    # Pre-series X-tick loop so ticks always appear even if series 0 skips yv<=0 on scale=log (SVG parity)
                    for idx_m, rw in enumerate(rows):
                        cx_t = _lxpt(idx_m)
                        ax.plot([cx_t, cx_t], [y1, y1 + 3.0], color="#334155", linewidth=0.80 * fs, zorder=5)
                        ax.text(cx_t, y1 + 5.5, _to_mpl_mathtext(str(rw.get(x_col, ""))),
                                fontsize=max(4.8, 6.0 * fs), fontweight="bold", color="#1E293B", ha="center", va="top", zorder=6)
                    for s_i, yc in enumerate(y_cols):
                        col = bp.color_map.get(yc, "#0072B2")
                        use_ec = err_cols[s_i] if s_i < len(err_cols) else (err_cols[0] if len(err_cols) == 1 and len(y_cols) == 1 else "")
                        lxs, lys = [], []
                        for idx_m, rw in enumerate(rows):
                            yv = _parse_float(rw.get(yc, ""))
                            if yv is None or (is_log_y and yv <= 0):
                                continue
                            cx = _lxpt(idx_m)
                            cy = _ypt(yv)
                            lxs.append(cx)
                            lys.append(cy)
                            if use_ec:
                                ev_raw = _parse_float(rw.get(use_ec, ""))
                                ev = abs(ev_raw) if ev_raw is not None else 0.0
                                if ev > 0:
                                    ey_hi = _ypt(min(ymax_v, yv + ev))
                                    ey_lo = _ypt(max(ymin_v, yv - ev))
                                    ax.plot([cx, cx], [ey_hi, ey_lo], color=col, linewidth=0.85 * fs, zorder=5)
                                    ax.plot([cx - 3.2, cx + 3.2], [ey_hi, ey_hi], color=col, linewidth=0.85 * fs, zorder=5)
                                    ax.plot([cx - 3.2, cx + 3.2], [ey_lo, ey_lo], color=col, linewidth=0.85 * fs, zorder=5)
                        if lxs:
                            ax.plot(
                                lxs, lys, color=col, linewidth=1.4 * fs,
                                marker="o", markersize=3.6 * fs, markeredgewidth=0.0, zorder=6,
                            )
                else:
                    n_s = max(1, len(y_cols))
                    bw = min(42.0, (slot * 0.62) / n_s)
                    zero_y = _ypt(ymin_v if is_log_y else min(max(ymin_v, 0.0), ymax_v))
                    max_xt_m = max((measure_text_pt(str(rw.get(x_col, "")), 6.4, bold=True) for rw in rows), default=0.0)
                    rot_xt_m = bool(n_m > 1 and max_xt_m > slot - 2.5)
                    for idx_m, rw in enumerate(rows):
                        xlbl = str(rw.get(x_col, ""))
                        cx = x0 + (idx_m + 0.5) * slot
                        ax.plot([cx, cx], [y1, y1 + 3.0], color="#334155", linewidth=0.80 * fs, zorder=5)
                        if rot_xt_m:
                            ax.text(cx + 1.5, y1 + 5.0, _to_mpl_mathtext(xlbl), fontsize=max(4.5, 5.5 * fs),
                                    fontweight="bold", color="#1E293B", ha="right", va="top", rotation=28,
                                    rotation_mode="anchor", zorder=6)
                        else:
                            ax.text(cx, y1 + 5.5, _to_mpl_mathtext(xlbl), fontsize=max(4.8, 6.2 * fs),
                                    fontweight="bold", color="#1E293B", ha="center", va="top", zorder=6)
                        for s_i, yc in enumerate(y_cols):
                            yv = _parse_float(rw.get(yc, ""))
                            if yv is None or (is_log_y and yv <= 0):
                                continue
                            vy = _ypt(yv)
                            by = min(vy, zero_y)
                            bh = max(0.8, abs(zero_y - vy))
                            bx = cx - (bw * n_s) * 0.5 + s_i * bw
                            cat = xlbl if n_s == 1 else yc
                            col = bp.color_map.get(cat, "#0072B2")
                            ax.add_patch(FancyBboxPatch(
                                (bx, by), bw, bh,
                                boxstyle="round,pad=0,rounding_size=1.4",
                                facecolor=col, alpha=0.88, edgecolor="#1E293B", linewidth=0.65 * fs, zorder=5,
                            ))
                            ev = 0.0
                            use_ec = err_cols[s_i] if s_i < len(err_cols) else (err_cols[0] if len(err_cols) == 1 and n_s == 1 else "")
                            if use_ec:
                                ev_raw = _parse_float(rw.get(use_ec, ""))
                                ev = abs(ev_raw) if ev_raw is not None else 0.0
                            ex = bx + bw * 0.5
                            val_top_y = by
                            val_bot_y = by + bh
                            if ev > 0:
                                ey_hi = _ypt(min(ymax_v, yv + ev))
                                ey_lo = _ypt(max(ymin_v, yv - ev))
                                ax.plot([ex, ex], [ey_hi, ey_lo], color="#1E293B", linewidth=0.90 * fs, zorder=6)
                                ax.plot([ex - 3.8, ex + 3.8], [ey_hi, ey_hi], color="#1E293B", linewidth=0.90 * fs, zorder=6)
                                ax.plot([ex - 3.8, ex + 3.8], [ey_lo, ey_lo], color="#1E293B", linewidth=0.90 * fs, zorder=6)
                                val_top_y = min(ey_hi, by)
                                val_bot_y = max(ey_lo, by + bh)
                            if n_m * n_s <= 14:
                                if yv < 0:
                                    ax.text(ex, val_bot_y + 3.0, _format_num(yv), fontsize=max(4.6, 5.9 * fs),
                                            fontweight="bold", color="#0F172A", ha="center", va="top", zorder=7)
                                else:
                                    ax.text(ex, val_top_y - 3.0, _format_num(yv), fontsize=max(4.6, 5.9 * fs),
                                            fontweight="bold", color="#0F172A", ha="center", va="bottom", zorder=7)
                _draw_ref_lines_mpl(bp)

        # 5. Title, Panel a letter, schematic legend (with real arrowheads/T-bars/dots), caption
        if layout.title_rect and layout.title_lines:
            ax.text(
                layout.title_rect.x, layout.title_rect.cy, _to_mpl_mathtext("\n".join(layout.title_lines)),
                fontsize=max(6.0, layout.title_font_size * 0.96 * fs), fontweight="bold", color="#0F172A",
                ha="left", va="center", zorder=10,
            )
        if layout.schematic_letter:
            sr = layout.schematic_rect
            ax.text(
                sr.x + 8.0, sr.y + 11.5, layout.schematic_letter,
                fontsize=max(6.0, 10.2 * fs), fontweight="bold", color="#0F172A",
                ha="left", va="center", zorder=10,
            )
        if layout.legend_rect and layout.legend_items:
            lr = layout.legend_rect
            ax.add_patch(FancyBboxPatch(
                (lr.x, lr.y), lr.w, lr.h,
                boxstyle="round,pad=0,rounding_size=4",
                facecolor="#F8FAFC", edgecolor="#CBD5E1", linewidth=0.75 * fs, zorder=8,
            ))
            leg_fs = 6.5 if layout.width_mm <= 105.0 else 7.0
            for li in layout.legend_items:
                ym = li.rect.cy
                if li.kind == "edge":
                    lx1, lx2 = li.rect.x + 2.0, li.rect.x + 20.0
                    ax.plot([lx1, lx2 - 2.0], [ym, ym], color=li.stroke, linewidth=1.30 * fs,
                            linestyle="--" if li.dash else "-", zorder=9)
                    if li.op in ("->", "=>"):
                        tri = [(lx2, ym), (lx2 - 5.2, ym + 2.5), (lx2 - 5.2, ym - 2.5)]
                        ax.add_patch(Polygon(tri, closed=True, facecolor=li.stroke, edgecolor="none", zorder=10))
                    elif li.op == "..>":
                        tri = [(lx2, ym), (lx2 - 5.2, ym + 2.5), (lx2 - 5.2, ym - 2.5)]
                        ax.add_patch(Polygon(tri, closed=True, facecolor="#FFFFFF", edgecolor=li.stroke, linewidth=1.0 * fs, zorder=10))
                    elif li.op == "-|":
                        ax.plot([lx2 - 1.2, lx2 - 1.2], [ym - 3.6, ym + 3.6], color=li.stroke, linewidth=1.85 * fs, zorder=10)
                    elif li.op == "--":
                        ax.add_patch(Circle((lx1, ym), radius=1.8, facecolor=li.stroke, edgecolor="none", zorder=10))
                        ax.add_patch(Circle((lx2 - 2.0, ym), radius=1.8, facecolor=li.stroke, edgecolor="none", zorder=10))
                    elif li.op == "<->":
                        t_l = [(lx1, ym), (lx1 + 4.6, ym + 2.2), (lx1 + 4.6, ym - 2.2)]
                        t_r = [(lx2, ym), (lx2 - 4.6, ym + 2.2), (lx2 - 4.6, ym - 2.2)]
                        ax.add_patch(Polygon(t_l, closed=True, facecolor=li.stroke, edgecolor="none", zorder=10))
                        ax.add_patch(Polygon(t_r, closed=True, facecolor=li.stroke, edgecolor="none", zorder=10))
                    tx = li.rect.x + 24.0
                elif li.kind == "swatch_title":
                    ax.text(li.rect.x + 2.0, ym, _to_mpl_mathtext(li.label), fontsize=max(4.8, leg_fs * fs),
                            fontweight="bold", color="#475569", ha="left", va="center", zorder=9)
                    continue
                elif li.kind == "swatch":
                    sw_fill = getattr(li, "fill", "") or li.stroke
                    ax.add_patch(FancyBboxPatch(
                        (li.rect.x + 1.0, ym - 3.25), 8.5, 6.5, boxstyle="round,pad=0,rounding_size=1.2",
                        facecolor=sw_fill, edgecolor=li.stroke, linewidth=0.90 * fs, zorder=10,
                    ))
                    tx = li.rect.x + 12.5
                else:
                    ax.add_patch(Circle((li.rect.x + 4.0, ym), radius=2.2, facecolor=li.stroke, edgecolor="none", zorder=10))
                    tx = li.rect.x + 10.0
                ax.text(tx, ym, _to_mpl_mathtext(li.label), fontsize=max(4.8, leg_fs * fs),
                        color="#334155", ha="left", va="center", zorder=9)
        if layout.caption_rect and layout.caption_lines:
            ax.text(
                layout.caption_rect.x, layout.caption_rect.y + 2.0, _to_mpl_mathtext("\n".join(layout.caption_lines)),
                fontsize=max(4.8, layout.caption_font_size * 0.94 * fs), color="#334155", ha="left", va="top", zorder=10,
            )

        for fmt, out_p in targets.items():
            out_p.parent.mkdir(parents=True, exist_ok=True)
            if fmt == "png":
                fig.savefig(str(out_p), format="png", dpi=dpi, facecolor="#FFFFFF")
                inject_png_phys(out_p, dpi)
            elif fmt == "pdf":
                fig.savefig(str(out_p), format="pdf", facecolor="#FFFFFF")
            elif fmt in ("tiff", "tif"):
                fig.savefig(str(out_p), format="tiff", dpi=dpi, facecolor="#FFFFFF")
            elif fmt == "eps":
                fig.savefig(str(out_p), format="eps", facecolor="#FFFFFF")
            results[fmt] = out_p.is_file() and out_p.stat().st_size > 0
        plt.close(fig)
        return results, f"matplotlib-{ver}", ""
    except Exception as exc:
        return results, "", f"matplotlib_error: {exc}"


# ---------------------------------------------------------------------------
# Route 4: Pure-Python stdlib degraded fallback writers (PDF 1.4 & zlib PNG)
# ---------------------------------------------------------------------------

def _pdf_esc(s: str) -> str:
    # Keep printable ASCII for Base14 Helvetica fallback
    clean = "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in s)
    return clean.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _export_fallback_pdf(
    layout: FigureLayout,
    pdf_path: Path,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
) -> bool:
    """Write a minimal valid PDF 1.4 with vector rectangles and selectable Helvetica text (degraded)."""
    w, h = layout.width_pt, layout.height_pt
    eff_w_mm = float(w_mm) if (w_mm is not None and w_mm > 10.0) else layout.width_mm
    eff_h_mm = float(h_mm) if (h_mm is not None and h_mm > 10.0) else layout.height_mm
    out_w = eff_w_mm * PT_PER_MM
    out_h = eff_h_mm * PT_PER_MM
    scale_x = out_w / max(1.0, w)
    scale_y = out_h / max(1.0, h)
    cmds: list[str] = ["q", f"{scale_x:.6f} 0 0 {scale_y:.6f} 0 0 cm", "1 1 1 rg", f"0 0 {w:.2f} {h:.2f} re f"]

    def y_pdf(y_svg: float) -> float:
        return h - y_svg

    # Groups
    for g in layout.groups:
        r, gr, b = _hex_to_rgb(g.stroke, (100, 116, 139))
        cmds.append(f"{r/255:.3f} {gr/255:.3f} {b/255:.3f} RG 1 w [4 3] 0 d")
        cmds.append(f"{g.rect.x:.2f} {y_pdf(g.rect.y2):.2f} {g.rect.w:.2f} {g.rect.h:.2f} re S [] 0 d")
        cmds.append("0.1 0.1 0.2 rg BT /F1 8 Tf "
                    f"{g.header_rect.x + 6:.2f} {y_pdf(g.header_rect.cy) - 3:.2f} Td "
                    f"({_pdf_esc(' '.join(g.label_lines))}) Tj ET")

    # Nodes
    for n in layout.nodes:
        fr, fg, fb = _hex_to_rgb(n.fill, (241, 245, 249))
        sr, sg, sb = _hex_to_rgb(n.stroke, (51, 65, 85))
        cmds.append(f"{fr/255:.3f} {fg/255:.3f} {fb/255:.3f} rg {sr/255:.3f} {sg/255:.3f} {sb/255:.3f} RG 1.2 w")
        cmds.append(f"{n.rect.x:.2f} {y_pdf(n.rect.y2):.2f} {n.rect.w:.2f} {n.rect.h:.2f} re B")
        cmds.append("0.06 0.09 0.16 rg")
        for idx_l, ln in enumerate(n.lines):
            ly = n.rect.y + 12.0 + idx_l * n.line_height
            cmds.append(f"BT /F1 {max(6.0, n.font_size):.1f} Tf {n.rect.x + 6:.2f} {y_pdf(ly):.2f} Td ({_pdf_esc(ln)}) Tj ET")

    # Edges
    for e in layout.edges:
        if len(e.points) >= 2:
            sr, sg, sb = _hex_to_rgb(e.stroke, (37, 99, 235))
            cmds.append(f"{sr/255:.3f} {sg/255:.3f} {sb/255:.3f} RG 1.2 w")
            p0 = e.points[0]
            path_s = [f"{p0[0]:.2f} {y_pdf(p0[1]):.2f} m"]
            for pt in e.points[1:]:
                path_s.append(f"{pt[0]:.2f} {y_pdf(pt[1]):.2f} l")
            cmds.append(" ".join(path_s) + " S")
            if e.label_rect and e.label_text:
                cmds.append(f"0.15 0.20 0.30 rg BT /F1 7 Tf {e.label_rect.x + 2:.2f} {y_pdf(e.label_rect.cy) - 2:.2f} Td ({_pdf_esc(e.label_text)}) Tj ET")

    # Title & Caption
    if layout.title_rect and layout.title_lines:
        cmds.append(f"0.06 0.09 0.16 rg BT /F1 11 Tf {layout.title_rect.x:.2f} {y_pdf(layout.title_rect.cy):.2f} Td ({_pdf_esc(' '.join(layout.title_lines))}) Tj ET")
    if layout.caption_rect and layout.caption_lines:
        cmds.append(f"0.25 0.30 0.38 rg BT /F1 7 Tf {layout.caption_rect.x:.2f} {y_pdf(layout.caption_rect.y + 10):.2f} Td ({_pdf_esc(' '.join(layout.caption_lines))}) Tj ET")

    cmds.append("Q")
    stream = ("\n".join(cmds) + "\n").encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        f"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 {out_w:.2f} {out_h:.2f}] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n".encode("latin-1"),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"endstream endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(bytes(buf))
    return True


def _export_fallback_png(
    layout: FigureLayout,
    png_path: Path,
    dpi: int = 300,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
) -> bool:
    """Pure-Python stdlib degraded PNG writer drawing boxes, edges, and 5x7 bitmap labels."""
    eff_w_mm = float(w_mm) if (w_mm is not None and w_mm > 10.0) else layout.width_mm
    eff_h_mm = float(h_mm) if (h_mm is not None and h_mm > 10.0) else layout.height_mm
    w = max(64, int(round((eff_w_mm / MM_PER_INCH) * dpi)))
    h = max(64, int(round((eff_h_mm / MM_PER_INCH) * dpi)))
    sx = w / max(1.0, layout.width_pt)
    sy = h / max(1.0, layout.height_pt)

    buf = bytearray([255] * (w * h * 3))
    stride = w * 3

    def fill_rect(x1: int, y1: int, x2: int, y2: int, col: tuple[int, int, int]) -> None:
        x1, x2 = max(0, x1), min(w, x2)
        y1, y2 = max(0, y1), min(h, y2)
        if x1 >= x2 or y1 >= y2:
            return
        row_bytes = bytes(col) * (x2 - x1)
        for y in range(y1, y2):
            off = y * stride + x1 * 3
            buf[off : off + len(row_bytes)] = row_bytes

    def stroke_rect(x1: int, y1: int, x2: int, y2: int, col: tuple[int, int, int], t: int = 2) -> None:
        fill_rect(x1, y1, x2, y1 + t, col)
        fill_rect(x1, y2 - t, x2, y2, col)
        fill_rect(x1, y1, x1 + t, y2, col)
        fill_rect(x2 - t, y1, x2, y2, col)

    def draw_text(text: str, rx1: int, ry1: int, rx2: int, ry2: int, col: tuple[int, int, int] = (15, 23, 42)) -> None:
        s = text.upper().strip() or "LABEL"
        bw = max(8, rx2 - rx1 - 6)
        bh = max(8, ry2 - ry1 - 4)
        scale = max(1, min(3, bh // 9))
        cw = 6 * scale
        max_chars = max(1, bw // cw)
        s = s[:max_chars]
        tx = rx1 + max(3, (rx2 - rx1 - len(s) * cw) // 2)
        ty = ry1 + max(2, (ry2 - ry1 - 7 * scale) // 2)
        for ch in s:
            glyph = _FONT_5X7.get(ch, _FONT_5X7["-"])
            for row_i, bits in enumerate(glyph):
                for col_i in range(5):
                    if bits & (1 << (4 - col_i)):
                        fill_rect(
                            tx + col_i * scale,
                            ty + row_i * scale,
                            tx + (col_i + 1) * scale,
                            ty + (row_i + 1) * scale,
                            col,
                        )
            tx += cw

    for g in layout.groups:
        x1, y1, x2, y2 = int(g.rect.x * sx), int(g.rect.y * sy), int(g.rect.x2 * sx), int(g.rect.y2 * sy)
        fill_rect(x1, y1, x2, y2, _hex_to_rgb(g.fill, (248, 250, 252)))
        stroke_rect(x1, y1, x2, y2, _hex_to_rgb(g.stroke, (100, 116, 139)), t=max(2, int(sx)))
        hx1, hy1, hx2, hy2 = int(g.header_rect.x * sx), int(g.header_rect.y * sy), int(g.header_rect.x2 * sx), int(g.header_rect.y2 * sy)
        draw_text(" ".join(g.label_lines), hx1, hy1, hx2, hy2, _hex_to_rgb(g.header_text, (30, 41, 59)))

    for n in layout.nodes:
        x1, y1, x2, y2 = int(n.rect.x * sx), int(n.rect.y * sy), int(n.rect.x2 * sx), int(n.rect.y2 * sy)
        fill_rect(x1, y1, x2, y2, _hex_to_rgb(n.fill, (241, 245, 249)))
        stroke_rect(x1, y1, x2, y2, _hex_to_rgb(n.stroke, (37, 99, 235)), t=max(2, int(sx)))
        draw_text(" ".join(n.lines), x1, y1, x2, y2, _hex_to_rgb(n.text_color, (15, 23, 42)))

    for e in layout.edges:
        col = _hex_to_rgb(e.stroke, (37, 99, 235))
        t = max(2, int(round(1.5 * sx)))
        for i in range(len(e.points) - 1):
            ax, ay = int(e.points[i][0] * sx), int(e.points[i][1] * sy)
            bx, by = int(e.points[i + 1][0] * sx), int(e.points[i + 1][1] * sy)
            fill_rect(min(ax, bx), min(ay, by), max(ax, bx) + t, max(ay, by) + t, col)
        if e.label_rect and e.label_text:
            lx1, ly1 = int(e.label_rect.x * sx), int(e.label_rect.y * sy)
            lx2, ly2 = int(e.label_rect.x2 * sx), int(e.label_rect.y2 * sy)
            fill_rect(lx1, ly1, lx2, ly2, (255, 255, 255))
            draw_text(e.label_text, lx1, ly1, lx2, ly2, (30, 41, 59))

    png_path.parent.mkdir(parents=True, exist_ok=True)
    png_path.write_bytes(encode_rgb_png(w, h, bytes(buf), dpi=dpi))
    return True


# ---------------------------------------------------------------------------
# Unified multi-route exporter with measurement validation & degradation
# ---------------------------------------------------------------------------

def _disabled_set(disabled_routes: Optional[set[str]]) -> set[str]:
    out = {r.strip().lower() for r in (disabled_routes or set()) if r.strip()}
    env_val = os.environ.get("FIG_DISABLE_ROUTES", "")
    if env_val.strip():
        out.update(r.strip().lower() for r in env_val.split(",") if r.strip())
    return out


def export_figure(
    svg_path: Path,
    out_dir: Path,
    *,
    layout: Optional[FigureLayout] = None,
    bound_panels: Optional[list[Any]] = None,
    formats: Optional[list[str]] = None,
    dpi: int = 300,
    target_width_mm: Optional[float] = None,
    stem: str = "figure",
    disabled_routes: Optional[set[str]] = None,
) -> ExportBundle:
    """Export requested raster/vector formats through tested routes, validating each output before accepting."""
    disabled = _disabled_set(disabled_routes)
    req_fmts = [f.lower() for f in (formats or ["png", "pdf"]) if f.lower() != "svg"]
    nat_w, nat_h = _svg_dimensions_mm(svg_path, layout)
    w_mm, h_mm = nat_w, nat_h
    if target_width_mm is not None and target_width_mm > 10.0 and nat_w > 0 and abs(nat_w - target_width_mm) > 2.0:
        w_mm = float(target_width_mm)
        h_mm = round(w_mm * (nat_h / nat_w), 2)
    bundle = ExportBundle()

    extra_fmts = [f for f in req_fmts if f in ("tiff", "tif", "eps")]
    need_temp_png = any(f in ("tiff", "tif") for f in extra_fmts) and "png" not in req_fmts
    need_temp_pdf = ("eps" in extra_fmts) and "pdf" not in req_fmts
    png_target = (out_dir / f"{stem}.png") if "png" in req_fmts else ((out_dir / f".{stem}.tmp_tiff.png") if need_temp_png else None)
    pdf_target = (out_dir / f"{stem}.pdf") if "pdf" in req_fmts else ((out_dir / f".{stem}.tmp_eps.pdf") if need_temp_pdf else None)
    attempts_png: list[str] = []
    attempts_pdf: list[str] = []
    png_done: Optional[ExportItem] = None
    pdf_done: Optional[ExportItem] = None

    def _validate_png(path: Path) -> bool:
        m = measure_png(path, layout=layout, expected_width_mm=w_mm, expected_height_mm=h_mm, target_dpi=dpi)
        return bool(m.get("valid") and not m.get("blank"))

    def _validate_pdf(path: Path, require_embedded: bool = True) -> bool:
        m = measure_pdf(path)
        if not m.get("valid") or m.get("text_length", 0) <= 0:
            return False
        if require_embedded and (not m.get("fonts") or m.get("unembedded_fonts")):
            return False
        return True

    # Route 1: Chromium (Playwright) - handles both PNG and vector PDF in one browser launch
    if "chromium" not in disabled and (png_target or pdf_target):
        p_ok, d_ok, ver, err = _export_chromium(svg_path, png_target, pdf_target, w_mm, h_mm, dpi)
        if png_target:
            if p_ok and _validate_png(png_target):
                attempts_png.append(f"chromium({ver}):ok")
                png_done = ExportItem("png", png_target, True, "chromium", ver, False, "", list(attempts_png))
            else:
                attempts_png.append(f"chromium:{err or 'validation_failed'}")
                if png_target.is_file():
                    png_target.unlink()
        if pdf_target:
            if d_ok and _validate_pdf(pdf_target, require_embedded=True):
                attempts_pdf.append(f"chromium({ver}):ok")
                pdf_done = ExportItem("pdf", pdf_target, True, "chromium", ver, False, "", list(attempts_pdf))
            else:
                attempts_pdf.append(f"chromium:{err or 'pdf_validation_failed'}")
                if pdf_target.is_file():
                    pdf_target.unlink()

    # Route 1b: System Chromium/Chrome CLI fallback when Playwright failed/absent
    if (
        "chromium" not in disabled
        and "chromium_cli" not in disabled
        and ((png_target and not png_done) or (pdf_target and not pdf_done))
    ):
        need_p = png_target if (png_target and not png_done) else None
        need_d = pdf_target if (pdf_target and not pdf_done) else None
        p_ok, d_ok, ver, err = _export_chromium_cli(svg_path, need_p, need_d, w_mm, h_mm, dpi)
        if need_p:
            if p_ok and _validate_png(need_p):
                attempts_png.append(f"chromium_cli({ver}):ok")
                png_done = ExportItem("png", need_p, True, "chromium_cli", ver, False, "", list(attempts_png))
            elif err != "chromium_cli_not_found":
                attempts_png.append(f"chromium_cli:{err or 'validation_failed'}")
                if need_p.is_file():
                    need_p.unlink()
        if need_d:
            if d_ok and _validate_pdf(need_d, require_embedded=True):
                attempts_pdf.append(f"chromium_cli({ver}):ok")
                pdf_done = ExportItem("pdf", need_d, True, "chromium_cli", ver, False, "", list(attempts_pdf))
            elif err != "chromium_cli_not_found":
                attempts_pdf.append(f"chromium_cli:{err or 'pdf_validation_failed'}")
                if need_d.is_file():
                    need_d.unlink()

    # Route 1c: For external SVGs containing <marker> (when Chromium unavailable), prefer CairoSVG / rsvg-convert before PyMuPDF
    _svg_has_markers = False
    try:
        _svg_has_markers = "<marker" in svg_path.read_text(encoding="utf-8-sig", errors="replace").lower()
    except Exception:
        pass
    if (
        _svg_has_markers
        and "svg_tools" not in disabled
        and "pymupdf" not in disabled
        and ((png_target and not png_done) or (pdf_target and not pdf_done))
    ):
        need_p = png_target if (png_target and not png_done) else None
        need_d = pdf_target if (pdf_target and not pdf_done) else None
        p_ok, d_ok, ver, err = _export_svg_vector_tools(svg_path, need_p, need_d, w_mm, h_mm, dpi)
        if need_p and p_ok and _validate_png(need_p):
            attempts_png.append(f"svg_tools({ver}):ok")
            png_done = ExportItem("png", need_p, True, "svg_tools", ver, False, "", list(attempts_png))
        elif need_p and need_p.is_file():
            need_p.unlink()
        if need_d and d_ok and _validate_pdf(need_d, require_embedded=True):
            attempts_pdf.append(f"svg_tools({ver}):ok")
            pdf_done = ExportItem("pdf", need_d, True, "svg_tools", ver, False, "", list(attempts_pdf))
        elif need_d and need_d.is_file():
            need_d.unlink()

    # Route 2: PyMuPDF (fitz) with in-memory tspan/dash/marker/gradient fidelity preprocessors
    if "pymupdf" not in disabled and ((png_target and not png_done) or (pdf_target and not pdf_done)):
        need_p = png_target if (png_target and not png_done) else None
        need_d = pdf_target if (pdf_target and not pdf_done) else None
        p_ok, d_ok, ver, err = _export_pymupdf(svg_path, need_p, need_d, w_mm, h_mm, dpi)
        if need_p:
            if p_ok and _validate_png(need_p):
                attempts_png.append(f"pymupdf({ver}):ok")
                png_done = ExportItem("png", need_p, True, "pymupdf", ver, False, "", list(attempts_png))
            else:
                attempts_png.append(f"pymupdf:{err or 'validation_failed'}")
                if need_p.is_file():
                    need_p.unlink()
        if need_d:
            # Accept PyMuPDF PDF only if embedded fonts & selectable text pass; otherwise let matplotlib try
            strict_ok = d_ok and _validate_pdf(need_d, require_embedded=True)
            if strict_ok:
                attempts_pdf.append(f"pymupdf({ver}):ok")
                pdf_done = ExportItem("pdf", need_d, True, "pymupdf", ver, False, "", list(attempts_pdf))
            elif d_ok and _validate_pdf(need_d, require_embedded=False) and (layout is None or "matplotlib" in disabled):
                attempts_pdf.append(f"pymupdf({ver}):ok_no_embed_fallback")
                pdf_done = ExportItem("pdf", need_d, True, "pymupdf", ver, False, "", list(attempts_pdf))
            else:
                attempts_pdf.append(f"pymupdf:{err or 'pdf_font_or_text_check_failed'}")
                if need_d.is_file():
                    need_d.unlink()

    # Route 3: matplotlib (direct vector drawing from FigureLayout for missing PNG/PDF)
    if "matplotlib" not in disabled and layout is not None:
        mpl_targets: dict[str, Path] = {}
        if png_target and not png_done:
            mpl_targets["png"] = png_target
        if pdf_target and not pdf_done:
            mpl_targets["pdf"] = pdf_target
        if mpl_targets:
            res_map, ver, err = _export_matplotlib(layout, mpl_targets, dpi, bound_panels=bound_panels, w_mm=w_mm, h_mm=h_mm)
            if "png" in mpl_targets:
                if res_map.get("png") and _validate_png(mpl_targets["png"]):
                    attempts_png.append(f"matplotlib({ver}):ok")
                    png_done = ExportItem("png", mpl_targets["png"], True, "matplotlib", ver, False, "", list(attempts_png))
                else:
                    attempts_png.append(f"matplotlib:{err or 'validation_failed'}")
                    if mpl_targets["png"].is_file():
                        mpl_targets["png"].unlink()
            if "pdf" in mpl_targets:
                if res_map.get("pdf") and _validate_pdf(mpl_targets["pdf"], require_embedded=True):
                    attempts_pdf.append(f"matplotlib({ver}):ok")
                    pdf_done = ExportItem("pdf", mpl_targets["pdf"], True, "matplotlib", ver, False, "", list(attempts_pdf))
                else:
                    attempts_pdf.append(f"matplotlib:{err or 'validation_failed'}")
                    if mpl_targets["pdf"].is_file():
                        mpl_targets["pdf"].unlink()

    # Route 4: Pure-Python stdlib degraded fallback writers (generated layouts only)
    if "fallback" not in disabled and layout is not None:
        if png_target and not png_done:
            try:
                _export_fallback_png(layout, png_target, dpi=dpi, w_mm=w_mm, h_mm=h_mm)
                attempts_png.append("fallback(stdlib):ok_degraded")
                png_done = ExportItem("png", png_target, True, "fallback", "stdlib", True, "", list(attempts_png))
            except Exception as exc:
                attempts_png.append(f"fallback:{exc}")
        if pdf_target and not pdf_done:
            try:
                _export_fallback_pdf(layout, pdf_target, w_mm=w_mm, h_mm=h_mm)
                attempts_pdf.append("fallback(stdlib):ok_degraded")
                pdf_done = ExportItem("pdf", pdf_target, True, "fallback", "stdlib", True, "", list(attempts_pdf))
            except Exception as exc:
                attempts_pdf.append(f"fallback:{exc}")

    # Same-source TIFF & EPS derivation (works on BOTH build AND patch; falls back to matplotlib when needed)
    for ef in extra_fmts:
        ef_path = out_dir / f"{stem}.{ef}"
        ef_done: Optional[ExportItem] = None
        ef_attempts: list[str] = []
        if ef in ("tiff", "tif"):
            if png_done and png_done.ok and png_done.path and png_done.path.is_file():
                try:
                    from PIL import Image  # type: ignore

                    with Image.open(png_done.path) as im:
                        im_rgb = im.convert("RGB")
                        try:
                            im_rgb.save(ef_path, format="TIFF", dpi=(dpi, dpi), compression="tiff_lzw")
                        except Exception:
                            im_rgb.save(ef_path, format="TIFF", dpi=(dpi, dpi))
                    if ef_path.is_file() and ef_path.stat().st_size > 100:
                        ef_attempts.append(f"same_source({png_done.route}+pillow):ok")
                        ef_done = ExportItem(ef, ef_path, True, f"{png_done.route}+pillow", png_done.route_version or "pillow", png_done.degraded, "", ef_attempts)
                except Exception as exc:
                    ef_attempts.append(f"same_source_pillow:{exc}")
        elif ef == "eps":
            if pdf_done and pdf_done.ok and pdf_done.path and pdf_done.path.is_file():
                pdftops_bin = shutil.which("pdftops")
                gs_bin = shutil.which("gs") or shutil.which("gswin64c") or shutil.which("gswin32c")
                if pdftops_bin:
                    try:
                        pr = subprocess.run([pdftops_bin, "-eps", str(pdf_done.path), str(ef_path)], capture_output=True, timeout=30, check=False)
                        if pr.returncode == 0 and ef_path.is_file() and ef_path.stat().st_size > 100:
                            ef_attempts.append(f"same_source({pdf_done.route}+pdftops):ok")
                            ef_done = ExportItem(ef, ef_path, True, f"{pdf_done.route}+pdftops", pdf_done.route_version or "pdftops", pdf_done.degraded, "", ef_attempts)
                    except Exception as exc:
                        ef_attempts.append(f"pdftops:{exc}")
                if ef_done is None and gs_bin:
                    try:
                        pr = subprocess.run(
                            [gs_bin, "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=eps2write", f"-sOutputFile={ef_path}", str(pdf_done.path)],
                            capture_output=True, timeout=30, check=False,
                        )
                        if pr.returncode == 0 and ef_path.is_file() and ef_path.stat().st_size > 100:
                            ef_attempts.append(f"same_source({pdf_done.route}+gs):ok")
                            ef_done = ExportItem(ef, ef_path, True, f"{pdf_done.route}+gs", pdf_done.route_version or "gs", pdf_done.degraded, "", ef_attempts)
                    except Exception as exc:
                        ef_attempts.append(f"gs:{exc}")
                if ef_done is None and not pdftops_bin and not gs_bin:
                    ef_attempts.append("eps:pdftops_and_gs_not_found")
        if ef_done is None and "matplotlib" not in disabled and layout is not None:
            res_ef, ver_ef, err_ef = _export_matplotlib(layout, {ef: ef_path}, dpi, bound_panels=bound_panels, w_mm=w_mm, h_mm=h_mm)
            ok_ef = bool(res_ef.get(ef)) and ef_path.is_file() and ef_path.stat().st_size > 100
            ef_attempts.append(f"matplotlib:{'ok' if ok_ef else (err_ef or 'fail')}")
            ef_done = ExportItem(ef, ef_path if ok_ef else None, ok_ef, "matplotlib" if ok_ef else "none", ver_ef if ok_ef else "", False, "" if ok_ef else (err_ef or "matplotlib_failed"), ef_attempts)
        if ef_done is None:
            ef_done = ExportItem(ef, None, False, "none", "", False, "; ".join(ef_attempts) or "no route available", ef_attempts)
        bundle.items[ef] = ef_done

    # Clean up temporary intermediate renders created solely for TIFF/EPS derivation
    if need_temp_png and png_target is not None and png_target.is_file():
        try:
            png_target.unlink()
        except OSError:
            pass
    if need_temp_pdf and pdf_target is not None and pdf_target.is_file():
        try:
            pdf_target.unlink()
        except OSError:
            pass

    # Finalize PNG & PDF items and log honest run_failures if any requested export failed
    if "png" in req_fmts and png_target:
        if png_done is None:
            png_done = ExportItem("png", None, False, "none", "", False, "all PNG routes failed or disabled", attempts_png)
            bundle.run_failures.append({
                "kind": "export_failed", "format": "png",
                "reason": png_done.error, "attempts": attempts_png,
                "impact": "PNG deliverable missing; editable SVG still preserved",
            })
        bundle.items["png"] = png_done

    if "pdf" in req_fmts and pdf_target:
        if pdf_done is None:
            pdf_done = ExportItem("pdf", None, False, "none", "", False, "all PDF routes failed or disabled", attempts_pdf)
            bundle.run_failures.append({
                "kind": "export_failed", "format": "pdf",
                "reason": pdf_done.error, "attempts": attempts_pdf,
                "impact": "PDF deliverable missing; editable SVG still preserved",
            })
        bundle.items["pdf"] = pdf_done

    for ef in extra_fmts:
        if ef in bundle.items and not bundle.items[ef].ok:
            bundle.run_failures.append({
                "kind": "export_failed", "format": ef,
                "reason": bundle.items[ef].error,
                "impact": f"{ef.upper()} deliverable missing",
            })

    return bundle


# ---------------------------------------------------------------------------
# Side-by-side Before/After comparison image for source-preserving edits
# ---------------------------------------------------------------------------

def make_before_after_png(before_png: Path, after_png: Path, out_png: Path, dpi: int = 150) -> bool:
    """Create a side-by-side Before vs After comparison PNG (Pillow fast path or pure-Python fallback)."""
    if not before_png.is_file() or not after_png.is_file():
        return False
    out_png.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw  # type: ignore

        with Image.open(before_png) as b_im, Image.open(after_png) as a_im:
            b_rgb = b_im.convert("RGB")
            a_rgb = a_im.convert("RGB")
            # Normalize BOTH before and after images to the exact same visual width (even if v1 preview is 150 DPI vs v2 300 DPI)
            target_w = min(1000, max(b_rgb.width, a_rgb.width))
            if b_rgb.width != target_w and b_rgb.width > 0:
                sb = target_w / b_rgb.width
                b_rgb = b_rgb.resize((target_w, max(1, int(round(b_rgb.height * sb)))), Image.LANCZOS)
            if a_rgb.width != target_w and a_rgb.width > 0:
                sa = target_w / a_rgb.width
                a_rgb = a_rgb.resize((target_w, max(1, int(round(a_rgb.height * sa)))), Image.LANCZOS)
            header_h = 34
            gap = 16
            cw = b_rgb.width + gap + a_rgb.width + 20
            ch = max(b_rgb.height, a_rgb.height) + header_h + 16
            canvas = Image.new("RGB", (cw, ch), (248, 250, 252))
            draw = ImageDraw.Draw(canvas)
            draw.rectangle([0, 0, cw, header_h], fill=(15, 23, 42))
            draw.text((14, 10), "BEFORE (original / v1)", fill=(255, 255, 255))
            draw.text((10 + b_rgb.width + gap + 4, 10), "AFTER (edited / v2)", fill=(167, 243, 208))
            canvas.paste(b_rgb, (10, header_h + 8))
            canvas.paste(a_rgb, (10 + b_rgb.width + gap, header_h + 8))
            draw.line([(10 + b_rgb.width + gap // 2, header_h), (10 + b_rgb.width + gap // 2, ch)], fill=(148, 163, 184), width=2)
            canvas.save(str(out_png), format="PNG")
        inject_png_phys(out_png, dpi)
        return True
    except Exception:
        pass

    # Pure-Python fallback: horizontal concat of decoded RGB arrays
    try:
        bw, bh, brgb = decode_png_rgb_pure_python(before_png)
        aw, ah, argb = decode_png_rgb_pure_python(after_png)
        gap = 8
        cw = bw + gap + aw
        ch = max(bh, ah)
        out = bytearray([245] * (cw * ch * 3))
        for y in range(bh):
            out[y * cw * 3 : y * cw * 3 + bw * 3] = brgb[y * bw * 3 : (y + 1) * bw * 3]
        for y in range(ah):
            dst = y * cw * 3 + (bw + gap) * 3
            out[dst : dst + aw * 3] = argb[y * aw * 3 : (y + 1) * aw * 3]
        out_png.write_bytes(encode_rgb_png(cw, ch, bytes(out), dpi=dpi))
        return True
    except Exception:
        return False

"""Multi-route export engine (Chromium, PyMuPDF, matplotlib, stdlib fallback)."""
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

from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as _xml_esc

from .layout import FigureLayout, PlacedEdge, PlacedGroup, PlacedNode, Rect
from .measure import MM_PER_INCH, PT_PER_MM, decode_png_rgb_pure_python, measure_pdf, measure_png, measure_svg
from .svgin import _split_css_decls, parse_svg_css_classes

_FONT_5X7 = {
    "A": [0x0E,0x11,0x11,0x1F,0x11,0x11,0x11], "B": [0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E], "C": [0x0E,0x11,0x10,0x10,0x10,0x11,0x0E], "D": [0x1E,0x11,0x11,0x11,0x11,0x11,0x1E],
    "E": [0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F], "F": [0x1F,0x10,0x10,0x1E,0x10,0x10,0x10], "G": [0x0E,0x11,0x10,0x17,0x11,0x11,0x0F], "H": [0x11,0x11,0x11,0x1F,0x11,0x11,0x11],
    "I": [0x0E,0x04,0x04,0x04,0x04,0x04,0x0E], "J": [0x07,0x02,0x02,0x02,0x12,0x12,0x0C], "K": [0x11,0x12,0x14,0x18,0x14,0x12,0x11], "L": [0x10,0x10,0x10,0x10,0x10,0x10,0x1F],
    "M": [0x11,0x1B,0x15,0x15,0x11,0x11,0x11], "N": [0x11,0x19,0x15,0x13,0x11,0x11,0x11], "O": [0x0E,0x11,0x11,0x11,0x11,0x11,0x0E], "P": [0x1E,0x11,0x11,0x1E,0x10,0x10,0x10],
    "Q": [0x0E,0x11,0x11,0x11,0x15,0x12,0x0D], "R": [0x1E,0x11,0x11,0x1E,0x14,0x12,0x11], "S": [0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E], "T": [0x1F,0x04,0x04,0x04,0x04,0x04,0x04],
    "U": [0x11,0x11,0x11,0x11,0x11,0x11,0x0E], "V": [0x11,0x11,0x11,0x11,0x11,0x0A,0x04], "W": [0x11,0x11,0x11,0x15,0x15,0x1B,0x11], "X": [0x11,0x11,0x0A,0x04,0x0A,0x11,0x11],
    "Y": [0x11,0x11,0x0A,0x04,0x04,0x04,0x04], "Z": [0x1F,0x01,0x02,0x04,0x08,0x10,0x1F], "0": [0x0E,0x11,0x13,0x15,0x19,0x11,0x0E], "1": [0x04,0x0C,0x04,0x04,0x04,0x04,0x0E],
    "2": [0x0E,0x11,0x01,0x02,0x04,0x08,0x1F], "3": [0x1E,0x01,0x01,0x0E,0x01,0x01,0x1E], "4": [0x02,0x06,0x0A,0x12,0x1F,0x02,0x02], "5": [0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E],
    "6": [0x0E,0x10,0x10,0x1E,0x11,0x11,0x0E], "7": [0x1F,0x01,0x02,0x04,0x08,0x08,0x08], "8": [0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E], "9": [0x0E,0x11,0x11,0x0F,0x01,0x01,0x0E],
    "-": [0x00,0x00,0x00,0x1F,0x00,0x00,0x00], ".": [0x00,0x00,0x00,0x00,0x00,0x0C,0x0C], "/": [0x01,0x02,0x02,0x04,0x08,0x08,0x10], " ": [0x00,0x00,0x00,0x00,0x00,0x00,0x00],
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
        return {"format": self.fmt, "path": str(self.path) if self.path and self.ok else "", "ok": self.ok, "route": self.route, "route_version": self.route_version, "degraded": self.degraded, "error": self.error, "attempts": list(self.attempts)}


@dataclass
class ExportBundle:
    items: dict[str, ExportItem] = field(default_factory=dict)
    run_failures: list[dict[str, Any]] = field(default_factory=list)
    dom_raw: Optional[dict[str, Any]] = None

    def path_of(self, fmt: str) -> Optional[Path]:
        it = self.items.get(fmt)
        return it.path if (it and it.ok and it.path) else None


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
    dom_eval_js: Optional[str] = None,
) -> tuple[bool, bool, str, str, Optional[dict[str, Any]]]:
    """Return (png_ok, pdf_ok, version_str, err_msg, dom_raw)."""
    try:
        import playwright  # type: ignore
        from playwright.sync_api import sync_playwright  # type: ignore

        ver = getattr(playwright, "__version__", "unknown")
        html, vw, vh, scale, w_in, h_in = _build_svg_html_wrapper(svg_path, w_mm, h_mm, dpi)

        png_ok = False
        pdf_ok = False
        dom_raw: Optional[dict[str, Any]] = None
        with sync_playwright() as p:
            browser = p.chromium.launch(args=list(CHROMIUM_LAUNCH_ARGS), timeout=35000)
            try:
                page = browser.new_page(viewport={"width": vw, "height": vh}, device_scale_factor=scale)
                page.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.url.startswith(("http://", "https://"))
                    else route.continue_(),
                )
                page.set_content(html, wait_until="load", timeout=30000)
                if dom_eval_js:
                    try:
                        ev = page.evaluate(dom_eval_js)
                        if isinstance(ev, dict) and "vb" in ev:
                            dom_raw = ev
                    except Exception:
                        dom_raw = None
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
        return png_ok, pdf_ok, f"playwright-{ver}", "", dom_raw
    except Exception as exc:
        return False, False, "", f"chromium_error: {exc}", None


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
# ---------------------------------------------------------------------------

_UNI_SUB_MAP = str.maketrans("0123456789+-=()x", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₓ")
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
        return "".join(seg for seg, _ in runs)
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
    """Merge inline sub/superscript <tspan>s into anchored line tspans for MuPDF."""
    def _fix_text_el(m: re.Match[str]) -> str:
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        if "<tspan" not in body.lower():
            return m.group(0)
        m_pfs = re.search(r'\bfont-size=["\']([0-9.]+)', open_tag)
        parent_fs = float(m_pfs.group(1)) if m_pfs else 8.0
        tspans = list(re.finditer(r"<tspan\b([^>]*)>(.*?)</tspan>", body, flags=re.S | re.I))
        if len(tspans) <= 1:
            return m.group(0)
        outside = re.sub(r"<tspan\b[^>]*>.*?</tspan>", "", body, flags=re.S | re.I)
        if outside.strip():
            return m.group(0)
        if all(re.search(r"\b[xy]\s*=", ts.group(1)) for ts in tspans):
            return m.group(0)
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
                is_small = (ts_fs is not None) and (ts_fs < cur_line_fs * 0.92)
                if is_small and dy_val > 0.35:
                    if content and all(ch in "0123456789+-=()x" for ch in content):
                        conv = content.translate(_UNI_SUB_MAP)
                    elif len(content) >= 3 and content[0].isupper():
                        conv = "_" + content
                    else:
                        conv = content
                elif is_small and dy_val < -0.35:
                    if content and all(ch in "0123456789+-−=()n*" for ch in content):
                        conv = content.translate(_UNI_SUP_MAP)
                    elif len(content) >= 2 and all(ch.isascii() for ch in content) and any(ch.isalpha() for ch in content):
                        conv = "^" + content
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
        elif kind == "path":
            md = re.search(r'\bd\s*=\s*["\']([^"\']+)["\']', tag)
            if not md:
                return tag
            d_raw = md.group(1)
            m_fill = re.search(r'(?<![\w-])fill\s*(?:=\s*["\']([^"\']+)["\']|:\s*([^;"\']+))', tag, flags=re.I)
            fill_v = ((m_fill.group(1) or m_fill.group(2)).strip().lower()) if m_fill else ""
            if fill_v and fill_v not in ("none", "transparent"):
                return tag
            if not fill_v and re.search(r"[Zz]", d_raw):
                return tag
            if re.search(r"[SsTtAa]", d_raw):
                return tag
            toks = re.findall(r"[MmLlHhVvQqCcZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d_raw)
            if not toks:
                return tag
            ti, cmd, cx, cy, sx, sy = 0, "", 0.0, 0.0, 0.0, 0.0
            subpaths: list[list[tuple[float, float]]] = []
            cur_pts: list[tuple[float, float]] = []
            try:
                while ti < len(toks):
                    if toks[ti].isalpha():
                        cmd = toks[ti]
                        ti += 1
                    elif not cmd:
                        break
                    if cmd in ("M", "m"):
                        nx, ny = float(toks[ti]), float(toks[ti + 1]); ti += 2
                        if cmd == "m":
                            nx, ny = cx + nx, cy + ny
                        if len(cur_pts) >= 2:
                            subpaths.append(cur_pts)
                        cx, cy, sx, sy = nx, ny, nx, ny
                        cur_pts = [(cx, cy)]
                        cmd = "L" if cmd == "M" else "l"
                    elif cmd in ("L", "l"):
                        nx, ny = float(toks[ti]), float(toks[ti + 1]); ti += 2
                        if cmd == "l":
                            nx, ny = cx + nx, cy + ny
                        cx, cy = nx, ny
                        cur_pts.append((cx, cy))
                    elif cmd in ("H", "h"):
                        nx = float(toks[ti]); ti += 1
                        cx = cx + nx if cmd == "h" else nx
                        cur_pts.append((cx, cy))
                    elif cmd in ("V", "v"):
                        ny = float(toks[ti]); ti += 1
                        cy = cy + ny if cmd == "v" else ny
                        cur_pts.append((cx, cy))
                    elif cmd in ("Q", "q"):
                        qx, qy, nx, ny = float(toks[ti]), float(toks[ti + 1]), float(toks[ti + 2]), float(toks[ti + 3]); ti += 4
                        if cmd == "q":
                            qx, qy, nx, ny = cx + qx, cy + qy, cx + nx, cy + ny
                        for st in range(1, 13):
                            t = st / 12.0; mt = 1.0 - t
                            cur_pts.append((mt * mt * cx + 2 * mt * t * qx + t * t * nx, mt * mt * cy + 2 * mt * t * qy + t * t * ny))
                        cx, cy = nx, ny
                    elif cmd in ("C", "c"):
                        x1, y1, x2, y2, nx, ny = (float(toks[ti + j]) for j in range(6)); ti += 6
                        if cmd == "c":
                            x1, y1, x2, y2, nx, ny = cx + x1, cy + y1, cx + x2, cy + y2, cx + nx, cy + ny
                        for st in range(1, 17):
                            t = st / 16.0; mt = 1.0 - t
                            cur_pts.append((
                                mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * nx,
                                mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * ny,
                            ))
                        cx, cy = nx, ny
                    elif cmd in ("Z", "z"):
                        if cur_pts and (abs(cx - sx) > 1e-4 or abs(cy - sy) > 1e-4):
                            cur_pts.append((sx, sy))
                        cx, cy = sx, sy
                        cmd = ""
                    else:
                        return tag
                if len(cur_pts) >= 2:
                    subpaths.append(cur_pts)
            except Exception:
                return tag
            d_parts = [_dash_polyline_to_path_d(sp, pat) for sp in subpaths]
            d_str = " ".join(dp for dp in d_parts if dp)
            if not d_str:
                return tag
            open_body = re.sub(r"</path>\s*$", "", tag, flags=re.I).rstrip()
            open_body = open_body[:-2] if open_body.endswith("/>") else open_body[:-1]
            inner = _clean_dash_attrs(open_body[1 + len(kind) :], ("d",))
            if not re.search(r'\bfill\s*=', inner, flags=re.I):
                inner += ' fill="none"'
            return f'<path d="{d_str}"{inner}/>'
        d_str = _dash_polyline_to_path_d(pts, pat)
        if not d_str:
            return tag
        open_body = re.sub(rf"</{kind}>\s*$", "", tag, flags=re.I).rstrip()
        open_body = open_body[:-2] if open_body.endswith("/>") else open_body[:-1]
        inner = _clean_dash_attrs(open_body[1 + len(kind) :], drop)
        if not re.search(r'\bfill\s*=', inner, flags=re.I):
            inner += ' fill="none"'
        return f'<path d="{d_str}"{inner}/>'

    return re.sub(
        r"<(line|polyline|rect|path)\b[^>]*stroke-dasharray[^>]*?(?:/>|>\s*</\1>)",
        _repl_el,
        svg_text,
        flags=re.S | re.I,
    )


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
    marker_kinds: dict[str, tuple[str, str]] = {}
    for mm in re.finditer(r"<marker\b([^>]*)>(.*?)</marker>", svg_text, flags=re.S | re.I):
        attrs, body = mm.group(1), mm.group(2)
        m_id = re.search(r'\bid\s*=\s*["\']([^"\']+)["\']', attrs)
        if not m_id:
            continue
        mid = m_id.group(1).strip()
        low, bl = mid.lower(), body.lower()
        is_ls = ("<line" in bl and "<polygon" not in bl and "<path" not in bl)
        is_cd = (("<circle" in bl or "<ellipse" in bl) and "<polygon" not in bl and "<path" not in bl and "<line" not in bl)
        mk = "stop" if (is_ls or any(k in low for k in ("stop", "tbar", "bar", "inhib", "blunt")) or re.search(r"(?:^|[_-])inh(?:$|[_-])", low)) else ("dot" if (is_cd or any(k in low for k in ("dot", "circle", "oval"))) else "arrow")
        m_col = ""
        for _mc in re.finditer(r'(?<![\w-])(?:stroke|fill)\s*(?:=\s*["\']|:\s*)(#[0-9a-fA-F]{3,6}|rgb\([^)]+\))', body, flags=re.I):
            _cv = _mc.group(1).strip()
            if re.sub(r"\s+", "", _cv).lower() not in ("#fff", "#ffff", "#ffffff", "rgb(255,255,255)", "rgb(100%,100%,100%)"):
                m_col = _cv
                break
        marker_kinds[mid] = (mk, m_col)
    if not marker_kinds:
        return svg_text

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
            tx, ty = tip[0] - ux * sw * 0.75, tip[1] - uy * sw * 0.75
            x1, y1 = tx + px * hw, ty + py * hw
            x2, y2 = tx - px * hw, ty - py * hw
            return f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{col}" stroke-width="{max(sw * 1.35, min(2.2, vb_max * 0.0014)):.2f}"{t_attr}/>'
        if kind == "dot":
            dr = max(sw * 1.4, min(2.5, vb_max * 0.0015))
            return f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{dr:.2f}" fill="{col}" stroke="none"{t_attr}/>'
        alen = max(sw * 4.6, min(7.5, vb_max * 0.0045))
        ahw = alen * 0.45
        ax, ay = tip[0] + ux * (alen * 0.25), tip[1] + uy * (alen * 0.25)
        bx, by = ax - ux * alen, ay - uy * alen
        p1x, p1y = bx + px * ahw, by + py * ahw
        p2x, p2y = bx - px * ahw, by - py * ahw
        return f'<polygon points="{ax:.2f},{ay:.2f} {p1x:.2f},{p1y:.2f} {p2x:.2f},{p2y:.2f}" fill="{col}" stroke="none"{t_attr}/>'

    _mk_ref_pat = r'url\((?:&quot;|&apos;|["\'])?#([^)\"\'&]+)(?:&quot;|&apos;|["\'])?\)'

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
        m_st_attr = re.search(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", tag, flags=re.S | re.I)
        st_body = m_st_attr.group(2) if m_st_attr else ""

        def _resolve_marker_ref(prop_name: str) -> Optional[str]:
            if st_body:
                css_found = False
                css_val: Optional[str] = None
                for decl in _split_css_decls(st_body):
                    if ":" not in decl:
                        continue
                    dk, dv = decl.split(":", 1)
                    if dk.strip().lower() != prop_name:
                        continue
                    dv_s = re.sub(r"\s*!important\s*$", "", dv.strip(), flags=re.I)
                    if dv_s.lower() == "none":
                        css_found, css_val = True, None
                    else:
                        m_cr = re.search(_mk_ref_pat, dv_s, flags=re.I)
                        if m_cr:
                            css_found, css_val = True, m_cr.group(1).strip()
                if css_found:
                    return css_val
            m_xml = re.search(rf"(?<![\w-]){prop_name}\s*=\s*[\"']{_mk_ref_pat}", tag, flags=re.I)
            return m_xml.group(1).strip() if m_xml else None

        end_ref = _resolve_marker_ref("marker-end")
        start_ref = _resolve_marker_ref("marker-start")
        if not end_ref and not start_ref:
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
        if end_ref and end_ref in marker_kinds:
            mk_k, mk_c = marker_kinds[end_ref]
            extras.append(_make_head(mk_k, p1, t1, sw, mk_c or col, tfm))
        if start_ref and start_ref in marker_kinds:
            mk_k, mk_c = marker_kinds[start_ref]
            extras.append(_make_head(mk_k, p0, (-t0[0], -t0[1]), sw, mk_c or col, tfm))
        extras = [e for e in extras if e]
        if not extras:
            return tag
        cleaned = re.sub(r'\s*(?<![\w-])marker-(?:end|start)\s*=\s*["\'][^"\']*["\']', "", tag, flags=re.I)
        cleaned = re.sub(r"marker-(?:end|start)\s*:\s*(?:[^;&\"']|&[A-Za-z0-9#]+;)+;?", "", cleaned, flags=re.I)
        return cleaned + "".join(extras)

    return re.sub(
        r"<(path|line|polyline)\b[^>]*marker-(?:end|start)[^>]*?(?:/>|>\s*</\1>)",
        _repl_el,
        svg_text,
        flags=re.S | re.I,
    )


_XML_ATTR_RE = re.compile(r"""\s+([A-Za-z_][\w:.-]*)\s*=\s*(?:("([^"]*)")|('([^']*)'))""")


def _close_polygons_for_pymupdf(svg_text: str) -> str:
    if "<polygon" not in svg_text.lower(): return svg_text
    def _cp(m: re.Match[str]) -> str:
        at, tail = m.group(1), m.group(2)
        if at is None: return m.group(0)
        mp = next((a for a in _XML_ATTR_RE.finditer(at) if a.group(1).lower() == "points"), None)
        if not mp: return m.group(0)
        pv = mp.group(3) if mp.group(3) is not None else (mp.group(5) or "")
        ns = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", pv)
        if len(ns) < 6: return m.group(0)
        d = f"M {ns[0]},{ns[1]} " + " ".join(f"L {ns[i]},{ns[i+1]}" for i in range(2, len(ns)-1, 2)) + " Z"
        return "<path" + at[:mp.start()] + f' d="{d}"' + at[mp.end():] + ("/>" if tail == "/>" else tail[:tail.rfind("</")] + "</path>")
    return re.sub(r"""<!--.*?-->|<polygon\b((?:[^/>"']|/(?!>)|"[^"]*"|'[^']*')*)(/>|>.*?</polygon\s*>)""", _cp, svg_text, flags=re.S | re.I)

def _export_svg_vector_tools(svg_path: Path, png_path: Optional[Path], pdf_path: Optional[Path], w_mm: float, h_mm: float, dpi: int) -> tuple[bool, bool, str, str]:
    w_px, h_px, png_ok, pdf_ok = max(64, int(round((w_mm / MM_PER_INCH) * dpi))), max(64, int(round((h_mm / MM_PER_INCH) * dpi))), False, False
    try:
        import cairosvg  # type: ignore
        ver = getattr(cairosvg, "__version__", "cairosvg")
        if png_path is not None:
            png_path.parent.mkdir(parents=True, exist_ok=True)
            cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), output_width=w_px, output_height=h_px, background_color="#FFFFFF")
            if png_path.is_file() and png_path.stat().st_size > 0: inject_png_phys(png_path, dpi); png_ok = True
        if pdf_path is not None:
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path), dpi=72.0, output_width=w_mm*(72.0/MM_PER_INCH), output_height=h_mm*(72.0/MM_PER_INCH))
            pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
        if png_ok or pdf_ok: return png_ok, pdf_ok, f"cairosvg-{ver}", ""
    except Exception: pass
    if (rsvg := shutil.which("rsvg-convert")):
        try:
            if png_path is not None:
                png_path.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run([rsvg, "-w", str(w_px), "-h", str(h_px), "-b", "white", "-o", str(png_path), str(svg_path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
                if png_path.is_file() and png_path.stat().st_size > 0: inject_png_phys(png_path, dpi); png_ok = True
            if pdf_path is not None:
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run([rsvg, "-f", "pdf", "-w", f"{w_mm*(72.0/MM_PER_INCH):.2f}", "-h", f"{h_mm*(72.0/MM_PER_INCH):.2f}", "-a", "-o", str(pdf_path), str(svg_path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
                pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
            if png_ok or pdf_ok: return png_ok, pdf_ok, "rsvg-convert", ""
        except Exception: pass
    return False, False, "", "svg_vector_tools_unavailable"


def _inline_css_for_pymupdf(svg_text: str) -> str:
    if "<style" not in svg_text.lower() or "class" not in svg_text.lower(): return svg_text
    try: css = parse_svg_css_classes(ET.fromstring(svg_text))
    except Exception: return svg_text
    if not css: return svg_text
    _is_pr = lambda k: k in ("fill", "stroke", "opacity", "color", "visibility", "display") or k.startswith(("fill-", "stroke-", "font-", "text-", "marker-"))
    def _add(m: re.Match[str]) -> str:
        t = m.group(0)
        if t[1] == "!" or t[:6].lower() == "<style" or "class" not in t.lower(): return t
        ats = list(_XML_ATTR_RE.finditer(t))
        cls_v, sty_m = "", None
        for a in ats:
            an = a.group(1).lower()
            if an == "class": cls_v = a.group(3) if a.group(3) is not None else (a.group(5) or "")
            elif an == "style": sty_m = a
        if not cls_v: return t
        cs_, mg = set(cls_v.split()), {}
        for cn, pr in css.items():
            if cn in cs_: mg.update(pr)
        if not mg: return t
        cs = ((sty_m.group(3) if sty_m.group(3) is not None else (sty_m.group(5) or "")).strip()) if sty_m else ""
        ex = {d.split(":", 1)[0].strip().lower() for d in _split_css_decls(cs) if ":" in d}
        ad = ";".join(f"{k}:{v}" for k, v in mg.items() if k not in ex)
        ea = _xml_esc(ad, {'"': "&quot;", "'": "&apos;"}) if ad else ""
        rm = {id(a) for a in ats if a.group(1).lower() in mg and _is_pr(a.group(1).lower())}
        if not ea and not rm: return t
        out, pos = [], 0
        for a in ats:
            if id(a) in rm: out.append(t[pos:a.start()]); pos = a.end()
            elif a is sty_m and ea:
                q = '"' if a.group(2) is not None else "'"
                out.append(t[pos:a.start()] + f" style={q}{ea};{cs}{q}" if cs else t[pos:a.start()] + f" style={q}{ea}{q}"); pos = a.end()
        out.append(t[pos:])
        res = "".join(out)
        if sty_m is None and ea:
            ins = -2 if res.endswith("/>") else -1
            res = res[:ins] + f' style="{ea}"' + res[ins:]
        return res
    return re.sub(r"""<!--.*?-->|<style\b[^>]*>.*?</style>|<!\[CDATA\[.*?\]\]>|<[A-Za-z][\w:-]*\b(?:[^>"']|"[^"]*"|'[^']*')*>""", _add, svg_text, flags=re.S | re.I)


def _export_pymupdf(svg_path: Path, png_path: Optional[Path], pdf_path: Optional[Path], w_mm: float, h_mm: float, dpi: int) -> tuple[bool, bool, str, str]:
    try:
        try: import pymupdf as fitz  # type: ignore
        except ImportError: import fitz  # type: ignore
        ver_str = str(getattr(fitz, "VersionBind", getattr(fitz, "__doc__", "fitz"))).splitlines()[0][:32]
        raw_svg = svg_path.read_text(encoding="utf-8-sig", errors="replace")
        flat_svg = _flatten_svg_gradients_for_pymupdf(_inline_css_for_pymupdf(_normalize_legacy_svg_css_for_render(raw_svg)))
        flat_svg = _expand_dasharray_for_pymupdf(_close_polygons_for_pymupdf(_expand_markers_for_pymupdf(_merge_inline_tspans_for_pymupdf(flat_svg))))
        doc = fitz.open(stream=flat_svg.encode("utf-8"), filetype="svg")
        page = doc[0]; zoom = max(64, int(round((w_mm / MM_PER_INCH) * dpi))) / max(1.0, page.rect.width)
        png_ok = pdf_ok = False
        if png_path is not None:
            png_path.parent.mkdir(parents=True, exist_ok=True)
            page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).save(str(png_path))
            inject_png_phys(png_path, dpi); png_ok = png_path.is_file() and png_path.stat().st_size > 0
        if pdf_path is not None:
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            pdf_bytes = doc.convert_to_pdf(); src_pdf = fitz.open("pdf", pdf_bytes)
            src_w_mm = src_pdf[0].rect.width / (72.0 / MM_PER_INCH)
            if w_mm > 10.0 and h_mm > 10.0 and abs(src_w_mm - w_mm) > 2.0:
                out_pdf = fitz.open(); w_pt, h_pt = w_mm*(72.0/MM_PER_INCH), h_mm*(72.0/MM_PER_INCH)
                out_pdf.new_page(width=w_pt, height=h_pt).show_pdf_page(fitz.Rect(0, 0, w_pt, h_pt), src_pdf, 0)
                try: out_pdf.subset_fonts(); out_pdf.save(str(pdf_path), garbage=4, deflate=True)
                except Exception: out_pdf.save(str(pdf_path), deflate=True)
                out_pdf.close()
            else:
                try: src_pdf.subset_fonts(); src_pdf.save(str(pdf_path), garbage=4, deflate=True)
                except Exception: pdf_path.write_bytes(pdf_bytes)
            src_pdf.close(); pdf_ok = pdf_path.is_file() and pdf_path.stat().st_size > 0
        doc.close(); return png_ok, pdf_ok, f"pymupdf-{ver_str}", ""
    except Exception as exc: return False, False, "", f"pymupdf_error: {exc}"

def _select_mpl_font_stack(primary: str, has_cjk: bool) -> list[str]:
    import matplotlib.font_manager as fm  # type: ignore
    latin_base = ["Arial", "Liberation Sans", "Helvetica", "DejaVu Sans"]
    p = (primary or "Arial").strip()
    if p and p.lower() not in ("arial", "liberation sans", "helvetica", "dejavu sans", "sans-serif"): latin_base = [p] + latin_base
    if not has_cjk: return latin_base
    cjk_c = ("WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "Microsoft YaHei", "PingFang SC", "SimHei", "IPAGothic")
    reg = {f.name for f in fm.fontManager.ttflist}; cjk_found = [c for c in cjk_c if c in reg]
    if not cjk_found:
        for fp in ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
            if Path(fp).is_file():
                try:
                    fm.fontManager.addfont(fp); nm = fm.FontProperties(fname=fp).get_name()
                    if nm and nm not in cjk_found: cjk_found.append(nm)
                except Exception: continue

    if not cjk_found:
        for f in fm.fontManager.ttflist:
            if any(k in f.name for k in ("WenQuanYi", "Noto Sans CJK", "Source Han", "YaHei", "SimHei", "IPAGothic", "IPAPGothic")):
                if f.name not in cjk_found:
                    cjk_found.append(f.name)

    return cjk_found + [f for f in latin_base if f not in cjk_found]


def _export_matplotlib(layout: FigureLayout, targets: dict[str, Path], dpi: int, bound_panels: Optional[list[Any]] = None, w_mm: Optional[float] = None, h_mm: Optional[float] = None) -> tuple[dict[str, bool], str, str]:
    results = {k: False for k in targets}
    try:
        import logging, matplotlib  # type: ignore
        matplotlib.use("Agg"); logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.colors import to_rgba  # type: ignore
        from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, Polygon, Rectangle  # type: ignore
        from .svgout import _PTM_BADGE_STYLES
        from .layout import measure_text_pt
        ver = getattr(matplotlib, "__version__", "unknown")
        plt.rcParams.update({"pdf.fonttype": 42, "ps.fonttype": 42, "font.family": "sans-serif", "axes.unicode_minus": False})
        cjk_chunks = list(layout.title_lines or []) + list(layout.caption_lines or []) + [n.spec.label for n in layout.nodes] + [g.spec.label for g in layout.groups] + [e.label_text for e in layout.edges] + [li.label for li in (layout.legend_items or [])]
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

        def _tx(x: float, y: float, s: str, sz: float, col: str = "#1E293B", ha: str = "center", va: str = "center", b: bool = False, z: float = 6, msz: float = 4.6, **kw: Any) -> None:
            ax.text(x, y, s, fontsize=max(msz, sz * fs), fontweight="bold" if b else "normal", color=col, ha=ha, va=va, zorder=z, **kw)
        def _ln(xs: list[float], ys: list[float], col: str = "#334155", lw: float = 0.8, z: float = 5, ls: str = "-") -> None:
            ax.plot(xs, ys, color=col, linewidth=lw * fs, linestyle=ls, zorder=z)
        def _fb(x: float, y: float, w: float, h: float, rd: float, fc: str, ec: str = "none", lw: float = 0.0, z: float = 1, al: float = 1.0, ls: str = "-") -> None:
            ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={rd:.1f}", facecolor=fc, alpha=al, edgecolor=ec, linewidth=lw * fs, linestyle=ls, zorder=z))

        def _rpxy(pts: list[tuple[float, float]], rad: float = 6.0) -> tuple[list[float], list[float]]:
            if len(pts) < 3: return [p[0] for p in pts], [p[1] for p in pts]
            ox, oy = [pts[0][0]], [pts[0][1]]
            for i in range(1, len(pts) - 1):
                p0, p1, p2 = pts[i-1], pts[i], pts[i+1]
                d1, d2 = math.hypot(p1[0]-p0[0], p1[1]-p0[1]), math.hypot(p2[0]-p1[0], p2[1]-p1[1])
                rr = min(rad, d1*0.42, d2*0.42)
                if rr < 0.8 or d1 < 1e-3 or d2 < 1e-3: ox.append(p1[0]); oy.append(p1[1]); continue
                q1x, q1y, q2x, q2y = p1[0]-(p1[0]-p0[0])/d1*rr, p1[1]-(p1[1]-p0[1])/d1*rr, p1[0]+(p2[0]-p1[0])/d2*rr, p1[1]+(p2[1]-p1[1])/d2*rr
                for k in range(7):
                    t = k / 6.0; u = 1.0 - t
                    ox.append(u*u*q1x + 2*u*t*p1[0] + t*t*q2x); oy.append(u*u*q1y + 2*u*t*p1[1] + t*t*q2y)
            return ox + [pts[-1][0]], oy + [pts[-1][1]]

        if layout.schematic_letter:
            sr = layout.schematic_rect; _fb(sr.x, sr.y, sr.w, sr.h, 4.0, "#FFFFFF", z=0)
        for g in layout.groups:
            r, hr, gs = g.rect, g.header_rect, (getattr(g, "style", "") or "").strip().lower()
            is_b = gs in ("bilayer", "membrane")
            rad, hrad = (10.0, 5.0) if gs == "nucleus" else ((5.0, 3.5) if gs == "slab" else (7.0, 4.0))
            fl, al, hbg, htc = ("#FCFBF7", 0.45, "#F3ECE0", "#5C4930") if is_b else (g.fill, 0.68 if gs == "slab" else 0.72, g.header_bg, g.header_text)
            bs, blw, bls = ("#B59E82", 0.75, "--") if is_b else ((g.stroke, 1.0, "--") if gs == "nucleus" else ((g.stroke, 1.05, "-") if gs == "slab" else (g.stroke, 1.0, "--" if g.spec.gtype == "compartment" else "-")))
            _fb(r.x, r.y, r.w, r.h, rad, fl, z=1, al=al)
            if gs == "nucleus":
                _fb(hr.x+4.2, hr.y+4.2, max(1.0, hr.w-8.4), max(1.0, hr.h-4.2), hrad, hbg, z=2)
                _fb(r.x+3.0, r.y+3.0, max(2.0, r.w-6.0), max(2.0, r.h-6.0), 7.5, "none", g.stroke, 0.72, 2.6, al=0.70, ls="--")
            else:
                _fb(hr.x+0.6, hr.y+0.6, max(1.0, hr.w-1.2), max(1.0, hr.h-0.6), hrad, hbg, z=2)
            if is_b:
                bcy = g.bilayer_cy if g.bilayer_cy is not None else (hr.y2 + (r.y2 - hr.y2) * 0.5)
                m_obs = [n.rect for n in layout.nodes if n.spec.group == g.spec.id and n.rect.y - 3.0 <= bcy + 8.5 and n.rect.y2 + 3.0 >= bcy - 8.5]
                _fb(r.x+2.5, bcy-6.5, max(4.0, r.w-5.0), 13.0, 3.0, "#EFE6D5", z=1.4, al=0.72); _ln([r.x+4.0, r.x2-4.0], [bcy, bcy], "#A68B6B", 0.6, 1.5, "--")
                lx = r.x + 6.0
                while lx <= r.x2 - 6.0:
                    if not any(nr.x - 3.5 <= lx <= nr.x2 + 3.5 for nr in m_obs):
                        for sg in (-1.0, 1.0):
                            _ln([lx-0.8, lx-1.3, lx-0.7], [bcy+sg*4.8, bcy+sg*2.6, bcy+sg*0.8], "#9C8468", 0.6, 1.5)
                            _ln([lx+0.8, lx+1.3, lx+0.7], [bcy+sg*4.8, bcy+sg*2.6, bcy+sg*0.8], "#9C8468", 0.6, 1.5)
                            ax.add_patch(Circle((lx, bcy+sg*6.8), radius=1.95, facecolor="#E6D6BC", edgecolor="#8C7355", linewidth=0.6*fs, zorder=1.6))
                    lx += 6.2
            elif gs == "slab":
                sy = r.y2 - 9.5
                _fb(r.x+0.6, sy, max(1.0, r.w-1.2), 8.9, 3.5, g.header_bg, z=1.7); _ln([r.x+0.6, r.x2-0.6], [sy, sy], g.stroke, 0.85, 1.8)
                sx = r.x + 7.0
                while sx <= r.x2 - 7.0:
                    ax.add_patch(Circle((sx, sy+3.0), radius=1.25, facecolor=g.stroke, edgecolor="none", alpha=0.45, zorder=1.9))
                    if sx + 4.0 <= r.x2 - 7.0:
                        ax.add_patch(Circle((sx+4.0, sy+6.5), radius=1.25, facecolor=g.stroke, edgecolor="none", alpha=0.28, zorder=1.9))
                    sx += 8.0
            _fb(r.x, r.y, r.w, r.h, rad, "none", bs, blw, 3, ls=bls)
            ha = {"start": "left", "end": "right", "middle": "center"}.get(g.header_align, "left")
            _tx(hr.x+8.5 if ha=="left" else (hr.x2-8.5 if ha=="right" else hr.cx), hr.cy + (1.0 if gs == "nucleus" else 0.0), _to_mpl_mathtext("\n".join(g.label_lines)), g.font_size*0.94, htc, ha, "center", True, 4, 5.0)
        for n in layout.nodes:
            r, sh = n.rect, (getattr(n, "shape", "rect") or "rect").lower()
            if sh == "ellipse": ax.add_patch(Ellipse((r.cx, r.cy), r.w, r.h, facecolor=n.fill, edgecolor=n.stroke, linewidth=1.05*fs, zorder=4))
            elif sh == "diamond": ax.add_patch(Polygon([(r.cx, r.y), (r.x2, r.cy), (r.cx, r.y2), (r.x, r.cy)], closed=True, facecolor=n.fill, edgecolor=n.stroke, linewidth=1.05*fs, zorder=4))
            elif sh == "hexagon":
                ch = min(9.0, r.w*0.16, r.h*0.46)
                ax.add_patch(Polygon([(r.x+ch, r.y), (r.x2-ch, r.y), (r.x2, r.cy), (r.x2-ch, r.y2), (r.x+ch, r.y2), (r.x, r.cy)], closed=True, facecolor=n.fill, edgecolor=n.stroke, linewidth=1.05*fs, zorder=4))
            else: _fb(r.x, r.y, r.w, r.h, min(r.h*0.5, r.w*0.45) if sh == "pill" else min(n.rx, r.h*0.45), n.fill, n.stroke, 1.05, 4)
            ab = n.show_accent_bar and sh == "rect"
            if ab: ax.add_patch(FancyBboxPatch((r.x+0.8, r.y+2.6), 2.8, max(2.0, r.h-5.2), boxstyle="round,pad=0,rounding_size=1.2", facecolor=n.accent, edgecolor="none", zorder=4.5))
            nls = n.lines or [n.spec.label]; ys0 = r.y + (r.h - len(nls)*n.line_height)*0.5 + n.line_height*0.5
            cxt, aw, tlc = r.cx + (1.4 if ab else 0.0), max(16.0, r.w*(0.68 if sh == "diamond" else 1.0) - (10.0 if ab else 8.0)), getattr(n, "title_line_count", 1)
            for li, ln in enumerate(nls):
                isf = li < tlc; bsz = n.font_size if isf else n.detail_font_size; ew = measure_text_pt(ln, bsz, bold=isf) * 1.14
                _tx(cxt, ys0 + li*n.line_height, _to_mpl_mathtext(ln), bsz*0.94*(min(1.0, aw/ew) if ew > aw else 1.0), n.text_color if isf else "#374151", b=isf, z=5)
            if (pr_ := (getattr(n, "ptm", "") or "").strip()):
                from .svgout import _ptm_rim_y
                bh = 9.4; bxr = (r.cx+r.w*0.30) if sh == "diamond" else (r.x2-(6.0 if sh in ("ellipse", "pill", "hexagon") else 2.5))
                tgs = [t.strip() for t in re.split(r"[,;|]+", pr_) if t.strip()][:4]
                raw_w = [max(10.5, len(tg)*3.8+5.2) for tg in tgs]
                tot_raw = sum(raw_w) + 2.5 * max(0, len(tgs) - 1)
                sc_p = min(1.0, max(12.0, bxr - (r.x + 2.0)) / max(1.0, tot_raw))
                bx = bxr - tot_raw * sc_p
                for tg, rw_ in zip(tgs, raw_w):
                    bf, bs, bt = _PTM_BADGE_STYLES.get(tg.lower(), ("#F1F5F9", "#475569", "#1E293B")); bw = rw_*sc_p
                    byt = _ptm_rim_y(r, sh, bx + bw * 0.5, bh)
                    _fb(bx, byt, bw, bh, bh*0.5, bf, bs, 0.65, 5.5); _tx(bx+bw*0.5, byt+bh*0.5, tg, max(4.4, 5.4*sc_p), bt, b=True, z=5.8, msz=4.0); bx += bw + 2.5*sc_p
        for e in layout.edges:
            if len(e.points) < 2: continue
            pts_e = list(e.points)
            x1, y1 = pts_e[-2]; x2, y2 = pts_e[-1]; seg = math.hypot(x2 - x1, y2 - y1) or 1.0
            ux, uy = (x2 - x1) / seg, (y2 - y1) / seg; px, py = -uy, ux
            if e.spec.op == "..>" and seg > 6.5: pts_e[-1] = (x2 - ux * 6.5, y2 - uy * 6.5)
            xs, ys = _rpxy(pts_e, 6.0)
            _ln(xs, ys, e.stroke, e.stroke_width, 6, "--" if e.dash else "-")
            if e.spec.op in ("->", "=>", "..>", "<->"):
                bx, by = x2 - ux * 7.0, y2 - uy * 7.0
                ax.add_patch(Polygon([(x2, y2), (bx + px * 3.2, by + py * 3.2), (bx - px * 3.2, by - py * 3.2)], closed=True, facecolor="#FFFFFF" if e.spec.op == "..>" else e.stroke, edgecolor=e.stroke, linewidth=1.1 * fs, zorder=7))
                if e.spec.op == "<->":
                    sx0, sy0 = e.points[0]; sx1, sy1 = e.points[1]; sg = math.hypot(sx0 - sx1, sy0 - sy1) or 1.0
                    sux, suy = (sx0 - sx1) / sg, (sy0 - sy1) / sg; spx, spy = -suy, sux; sbx, sby = sx0 - sux * 7.0, sy0 - suy * 7.0
                    ax.add_patch(Polygon([(sx0, sy0), (sbx + spx * 3.2, sby + spy * 3.2), (sbx - spx * 3.2, sby - spy * 3.2)], closed=True, facecolor=e.stroke, edgecolor=e.stroke, linewidth=1.1 * fs, zorder=7))
            elif e.spec.op == "-|":
                bx, by = x2 - ux * 1.4, y2 - uy * 1.4; _ln([bx + px * 4.6, bx - px * 4.6], [by + py * 4.6, by - py * 4.6], e.stroke, max(1.8, e.stroke_width * 1.3), 7)
            elif e.spec.op == "--":
                s0x, s0y = e.points[0]; s1x, s1y = e.points[1]; s0l = math.hypot(s1x - s0x, s1y - s0y) or 1.0
                ax.add_patch(Circle((s0x + (s1x - s0x) / s0l * 2.0, s0y + (s1y - s0y) / s0l * 2.0), radius=2.0, facecolor=e.stroke, edgecolor="none", zorder=7))
                ax.add_patch(Circle((x2 - ux * 2.0, y2 - uy * 2.0), radius=2.0, facecolor=e.stroke, edgecolor="none", zorder=7))
            if e.label_rect and e.label_text:
                lr = e.label_rect; _fb(lr.x, lr.y, lr.w, lr.h, 2.0, "#FFFFFF", "none", 0.0, 8, 0.92)
                _tx(lr.cx, lr.cy, _to_mpl_mathtext("\n".join(e.label_lines)), e.label_font_size * 0.90, "#1F2937", z=9, msz=4.8)

        if bound_panels:
            from .data import _clip_line_to_box, _format_bar_val, _format_sci_label, _format_tick_val, _nice_axis_bounds, _parse_float, _quantile, _resolve_col_selector, _series_bar_dp
            _MK = ("o", "s", "D", "^")
            def _xtk(cx: float, y1v: float, lbl: str, rot: bool) -> None:
                _ln([cx, cx], [y1v, y1v + 3.0])
                if rot: _tx(cx + 1.5, y1v + 5.0, _to_mpl_mathtext(lbl), 5.5, "#1E293B", "right", "top", b=True, rotation=28, rotation_mode="anchor")
                else: _tx(cx, y1v + 5.5, _to_mpl_mathtext(lbl), 6.2, "#1E293B", "center", "top", b=True)
            def _eb(cp: float, p1: float, p2: float, col: str, cap: float, hz: bool = False) -> None:
                if hz: _ln([p1, p2], [cp, cp], col, 0.9, 6); _ln([p1, p1], [cp - cap, cp + cap], col, 0.9, 6); _ln([p2, p2], [cp - cap, cp + cap], col, 0.9, 6)
                else: _ln([cp, cp], [p1, p2], col, 0.9, 6); _ln([cp - cap, cp + cap], [p1, p1], col, 0.9, 6); _ln([cp - cap, cp + cap], [p2, p2], col, 0.9, 6)
            def _mtks(v0: float, v1: float, fp: float, fn: Any, horiz: bool) -> None:
                for d in range(int(round(math.log10(max(v0, 1e-12)))), int(round(math.log10(max(v1, 1e-11))))):
                    for m in range(2, 10):
                        mv = m * (10.0 ** d)
                        if v0 < mv < v1:
                            p = fn(mv)
                            if horiz: _ln([p, p], [fp, fp + 1.6], "#64748B", 0.45, 5)
                            else: _ln([fp - 1.6, fp], [p, p], "#64748B", 0.45, 5)
            for bp in bound_panels:
                pr, pspec = bp.panel.rect, bp.panel.spec; ck = (pspec.chart or "bar").lower()
                ax.add_patch(FancyBboxPatch((pr.x, pr.y), pr.w, pr.h, boxstyle="round,pad=0,rounding_size=4", facecolor="#FFFFFF", edgecolor="none", linewidth=0.0, zorder=3))
                xc = _resolve_col_selector(pspec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
                ys = pspec.y or bp.data_spec.value or (bp.table.columns[1] if len(bp.table.columns) > 1 else "")
                ycs = [_resolve_col_selector(c.strip(), bp.table) for c in ys.split(",") if c.strip()]
                es = pspec.err or bp.data_spec.err or ""; ecs = [_resolve_col_selector(c.strip(), bp.table) for c in es.split(",") if c.strip()] if es else []
                cbr = (getattr(pspec, "color_by", "") or pspec.extra.get("color_by") or "").strip(); cbc = _resolve_col_selector(cbr, bp.table) if cbr else ""
                eyl = (getattr(pspec, "ylabel", "") or pspec.extra.get("ylabel") or pspec.extra.get("y_label") or "").strip()
                exl = (getattr(pspec, "xlabel", "") or pspec.extra.get("xlabel") or pspec.extra.get("x_label") or "").strip()
                traw = pspec.title or (f"{_format_sci_label(eyl or pspec.unit or ys)} by {_format_sci_label(exl or xc)}" if (eyl or pspec.unit or ys) else bp.panel.title)
                if ck == "hbar": xal, yal = _to_mpl_mathtext(_format_sci_label(exl or pspec.unit or bp.data_spec.unit or (ycs[0] if ycs else ""))), ""
                else:
                    yal = _to_mpl_mathtext(_format_sci_label(eyl or pspec.unit or bp.data_spec.unit or (ycs[0] if ycs else "")))
                    xal = _to_mpl_mathtext(_format_sci_label(exl) if exl else (_format_sci_label(xc).capitalize() if (xc.islower() and not re.search(r"\d", xc)) else _format_sci_label(xc)))
                _tx(pr.x + 8.0, pr.y + 11.5, bp.panel.letter, 10.2, "#0F172A", "left", b=True, z=4)
                _tx(pr.x + 22.0, pr.y + 11.5, _to_mpl_mathtext(traw), 7.6, "#1E293B", "left", b=True, z=4)
                pl = bp.plot_rect; x0, x1, y0, y1, rows = pl.x, pl.x2, pl.y, pl.y2, bp.table.rows
                ymn, ymx = bp.y_min, bp.y_max; ysp = (ymx - ymn) or 1.0
                ylg, xlg = (getattr(bp, "y_scale", "linear") == "log"), (getattr(bp, "x_scale", "linear") == "log")
                vlg = xlg if ck == "hbar" else ylg
                ly0 = math.log10(max(ymn, 1e-12)) if vlg else 0.0; lysp = (math.log10(max(ymx, 1e-11)) - ly0) or 1.0 if vlg else 1.0
                _ypt = (lambda v: y1 - ((math.log10(max(v, ymn)) - ly0) / lysp) * (y1 - y0)) if ylg else (lambda v: y1 - ((v - ymn) / ysp) * (y1 - y0))
                _hxpt = (lambda v: x0 + ((math.log10(max(v, ymn)) - ly0) / lysp) * (x1 - x0)) if xlg else (lambda v: x0 + ((v - ymn) / ysp) * (x1 - x0))
                blg = bool(ck == "box" and len(ycs) == 1); _ry = lambda rw: any(_parse_float(rw.get(yc, "")) is not None for yc in ycs)
                if ck in ("bar", "hbar") and len(ycs) == 1: cats = list(dict.fromkeys(rw.get(xc, "") for rw in rows if rw.get(xc, "") and _ry(rw)))
                elif blg: cats = list(dict.fromkeys(rw.get(xc, "") for rw in rows if rw.get(xc, "") and _ry(rw)))
                elif ck == "scatter" and cbc: cats = list(dict.fromkeys(rw.get(cbc, "") for rw in rows if rw.get(cbc, "") and _ry(rw)))
                else: cats = list(ycs)
                lcats = [] if getattr(bp, "hide_legend", False) else list(cats)
                if lcats:
                    lt, sww = (bp.data_spec.legend or "").strip(), (13.0 if ck == "line" else 10.0)
                    cxp = x0 + (measure_text_pt(f"{lt}:", 6.2, bold=True) + 8.0 if lt else 0.0); ml = False
                    for c in lcats:
                        iw = sww + measure_text_pt(_format_sci_label(c) if (ck not in ("bar", "hbar") or len(ycs) > 1) else c, 6.2) + 11.0
                        if cxp > x0 + 1.0 and cxp + iw > pr.x2 - 8.0: ml = True; break
                        cxp += iw
                    ly_m, ls_m, cx = pr.y + (22.5 if ml else 24.5), (8.5 if ml else 9.5), x0
                    if lt: _tx(cx, ly_m, f"{lt}:", 6.0, "#475569", "left", b=True); cx += measure_text_pt(f"{lt}:", 6.2, bold=True) + 8.0
                    for ci, c in enumerate(lcats):
                        ch = bp.color_map.get(c, "#0072B2"); dp = _format_sci_label(c) if (ck not in ("bar", "hbar") or len(ycs) > 1) else c
                        iw = sww + measure_text_pt(dp, 6.2) + 11.0
                        if cx > x0 + 1.0 and cx + iw > pr.x2 - 8.0: cx, ly_m = x0, ly_m + ls_m
                        if ck == "line": _ln([cx, cx + 11.0], [ly_m, ly_m], ch, 1.3, 6); ax.plot([cx + 5.5], [ly_m], color=ch, marker=_MK[ci % 4], markersize=3.4 * fs, markeredgewidth=0.0, zorder=7)
                        elif ck == "scatter": ax.plot([cx + 4.0], [ly_m], color=ch, marker=_MK[ci % 4], markersize=3.8 * fs, markeredgewidth=0.0, linestyle="none", zorder=7)
                        else: ax.add_patch(Rectangle((cx, ly_m - 3.0), 7.5, 6.0, facecolor=ch, edgecolor="#334155", linewidth=0.45 * fs, zorder=6))
                        _tx(cx + sww, ly_m, _to_mpl_mathtext(dp), 6.0, "#1E293B", "left"); cx += iw
                tks = list(bp.y_ticks) if getattr(bp, "y_ticks", None) else _nice_axis_bounds(ymn, ymx, include_zero=(ck in ("bar", "hbar", "stacked_bar")))[2]
                vtks = [tv for tv in tks if ymn - 1e-6 <= tv <= ymx + 1e-6] or [ymn + i * ysp / 4.0 for i in range(5)]
                mytw = max((measure_text_pt(_format_tick_val(tv, vlg), 6.2) for tv in vtks), default=12.0)
                if ck != "hbar":
                    for tv in vtks:
                        ty = _ypt(tv)
                        if abs(ty - y1) > 1.5: _ln([x0, x1], [ty, ty], "#EEF2F6", 0.45, 3.2)
                        _ln([x0 - 3.0, x0], [ty, ty], "#334155", 0.7); _tx(x0 - 5.5, ty, _to_mpl_mathtext(_format_tick_val(tv, ylg)), 6.0, "#334155", "right")
                    if ylg: _mtks(ymn, ymx, x0, _ypt, False)
                else:
                    for tv in vtks:
                        tx = _hxpt(tv)
                        if abs(tx - x0) > 1.5: _ln([tx, tx], [y0, y1], "#EEF2F6", 0.45, 3.2)
                        _ln([tx, tx], [y1, y1 + 3.0], "#334155", 0.7); _tx(tx, y1 + 5.5, _to_mpl_mathtext(_format_tick_val(tv, xlg)), 6.0, "#334155", "center", "top")
                    if xlg: _mtks(ymn, ymx, y1, _hxpt, True)
                _ln([x0, x0, x1], [y0, y1, y1], "#334155", 0.75)
                hlm, vlm = list(getattr(bp, "hlines_meta", None) or []), list(getattr(bp, "vlines_meta", None) or [])
                if ck != "hbar" and not ylg and ymn < 0 < ymx and not any(abs(v) < 1e-9 for v, _ in hlm): zy = _ypt(0.0); _ln([x0, x1], [zy, zy], "#475569", 0.7)
                if ck == "hbar" and not xlg and ymn < 0 < ymx and not any(abs(v) < 1e-9 for v, _ in vlm): zx = _hxpt(0.0); _ln([zx, zx], [y0, y1], "#475569", 0.7)
                if yal: _tx(max(pr.x + 10.5, x0 - 5.5 - mytw - 9.0), 0.5 * (y0 + y1), yal, 7.0, "#1E293B", b=True, rotation=90)
                if xal: _tx(0.5 * (x0 + x1), pr.y2 - 5.5, xal, 7.0, "#1E293B", b=True)
                nm = max(1, len(rows)); sl = (x1 - x0) / nm; ccx: dict[str, float] = {}; ctp: dict[str, float] = {}
                _vb = dict(facecolor="#FFFFFF", alpha=0.96, edgecolor="none", boxstyle="round,pad=0.18") if (hlm or vlm) else None
                xml, xmh = getattr(bp, "x_min", None), getattr(bp, "x_max", None)
                xpm = (x1 - x0) * (0.04 if xlg else 0.05) if ck in ("line", "scatter") else 0.0
                lxm0 = math.log10(max(xml, 1e-12)) if (xlg and xml is not None) else 0.0
                lxmsp = (math.log10(max(xmh, 1e-11)) - lxm0) or 1.0 if (xlg and xmh is not None) else 1.0
                def _nx(xv: float) -> float:
                    assert xml is not None and xmh is not None
                    us = max(10.0, (x1 - x0) - 2.0 * xpm)
                    return (x0 + xpm + ((math.log10(max(xv, xml)) - lxm0) / lxmsp) * us) if xlg else (x0 + xpm + ((xv - xml) / ((xmh - xml) or 1.0)) * us)
                if ck in ("line", "scatter"):
                    xns = [_parse_float(rw.get(xc, "")) for rw in rows]; hnx = (xml is not None and xmh is not None and all(v is not None for v in xns))
                    _lx = (lambda i: _nx(xns[i])) if hnx else (lambda i: x0 + (i + 0.5) * sl)  # type: ignore[arg-type]
                    xts = list(getattr(bp, "x_ticks", None) or [])
                    if hnx and xts:
                        for tv in xts: px = _nx(tv); _ln([px, px], [y1, y1 + 3.0]); _tx(px, y1 + 5.5, _to_mpl_mathtext(_format_tick_val(tv, xlg)), 6.0, "#1E293B", "center", "top")
                        if xlg and xml is not None and xmh is not None: _mtks(xml, xmh, y1, _nx, True)
                    else:
                        for im, rw in enumerate(rows): cx = _lx(im); _ln([cx, cx], [y1, y1 + 3.0]); _tx(cx, y1 + 5.5, _to_mpl_mathtext(str(rw.get(xc, ""))), 6.0, "#1E293B", "center", "top")
                    for si, yc in enumerate(ycs):
                        col = bp.color_map.get(yc, "#0072B2"); uec = ecs[si] if (ck == "line" and si < len(ecs)) else ""; lxs, lys = [], []
                        for im, rw in enumerate(rows):
                            yv = _parse_float(rw.get(yc, ""))
                            if yv is None: continue
                            cx, cy = _lx(im), _ypt(yv); lxs.append(cx); lys.append(cy)
                            cp = bp.color_map.get(rw.get(cbc, ""), col) if (ck == "scatter" and cbc) else col
                            shi = cats.index(rw.get(cbc, "")) if (ck == "scatter" and cbc and rw.get(cbc, "") in cats) else si
                            if uec:
                                ev = abs(_parse_float(rw.get(uec, "")) or 0.0)
                                if ev > 0: _eb(cx, _ypt(min(ymx, yv + ev)), _ypt(max((ymn * 1.001) if ylg else ymn, yv - ev)), cp, 3.2)
                            if ck == "scatter": ax.plot([cx], [cy], color=cp, marker=_MK[shi % 4], markersize=3.8 * fs, markeredgewidth=0.0, linestyle="none", zorder=6)
                        if ck == "line" and lxs: ax.plot(lxs, lys, color=col, linewidth=1.4 * fs, marker=_MK[si % 4], markersize=3.7 * fs, markeredgewidth=0.0, zorder=6)
                    ols = getattr(bp, "ols_meta", None)
                    if ck == "scatter" and ols and hnx and xml is not None and xmh is not None:
                        if not xlg and not ylg:
                            cl = _clip_line_to_box(ols["slope"], ols["intercept"], xml, xmh, ymn, ymx)
                            if cl: _ln([_nx(cl[0]), _nx(cl[2])], [_ypt(cl[1]), _ypt(cl[3])], "#334155", 1.0, 7, "--")
                        else:
                            fxs, fys = [], []
                            for k in range(25):
                                xf = (10.0 ** (lxm0 + k / 24.0 * lxmsp)) if xlg else (xml + k / 24.0 * (xmh - xml)); yf = ols["slope"] * xf + ols["intercept"]
                                if ymn <= yf <= ymx: fxs.append(_nx(xf)); fys.append(_ypt(yf))
                            if len(fxs) >= 2: _ln(fxs, fys, "#334155", 1.0, 7, "--")
                        _tx((x0 + 5.0) if ols["slope"] >= 0 else max(x0 + 5.0, x1 - 46.0), y0 + 9.0, _to_mpl_mathtext(f"R^2 = {ols['r2']:.3f}"), 5.9, "#1E293B", "left", b=True, z=8, bbox=dict(facecolor="#FFFFFF", alpha=0.88, edgecolor="#CBD5E1", boxstyle="round,pad=0.2", linewidth=0.5 * fs))
                elif ck == "hbar":
                    ns = max(1, len(ycs)); n_vl = sum(1 for _, l in vlm if l)
                    hbt = min((y1 - y0) * 0.30, 13.0 if n_vl == 1 else 21.5) if n_vl else 0.0
                    sh = (y1 - y0 - hbt) / nm; bh = min(22.0, (sh * 0.64) / ns); zx = _hxpt(ymn if xlg else min(max(ymn, 0.0), ymx))
                    hdp = [_series_bar_dp([fv for rw in rows for fv in [_parse_float(rw.get(yc, ""))] if fv is not None]) for yc in ycs]
                    for im, rw in enumerate(rows):
                        kl, cy = str(rw.get(xc, "")), y0 + hbt + (im + 0.5) * sh; _ln([x0 - 3.0, x0], [cy, cy]); _tx(x0 - 5.5, cy, _to_mpl_mathtext(kl), 6.0, "#1E293B", "right", b=True)
                        for si, yc in enumerate(ycs):
                            yv = _parse_float(rw.get(yc, ""))
                            if yv is None: continue
                            vx = _hxpt(yv); bx, bw, by = min(vx, zx), (0.0 if abs(vx - zx) < 1e-6 else max(0.5, abs(vx - zx))), cy - (bh * ns) * 0.5 + si * bh
                            ax.add_patch(Rectangle((bx, by), bw, bh, facecolor=bp.color_map.get(kl if ns == 1 else yc, "#0072B2"), alpha=0.88, edgecolor="#1E293B", linewidth=0.65 * fs, zorder=5))
                            ev = abs(_parse_float(rw.get(ecs[si], "")) or 0.0) if si < len(ecs) else 0.0; ex, exl = bx + bw, bx
                            if ev > 0: ex1, ex2 = _hxpt(max((ymn * 1.001) if xlg else ymn, yv - ev)), _hxpt(min(ymx, yv + ev)); _eb(by + bh * 0.5, ex1, ex2, "#1E293B", 3.0, True); ex, exl = max(ex, ex2), min(exl, ex1)
                            if nm * ns <= 14: _tx((ex + 3.5) if yv >= 0 else max(x0 + 3.0, exl - 3.5), by + bh * 0.5, _format_bar_val(yv, hdp[si]), 5.8, "#0F172A", "left" if yv >= 0 else "right", b=True, z=7, bbox=_vb)
                elif ck == "stacked_bar":
                    bw = min(40.0, sl * 0.58)
                    has_ps = any(sum(1 for yc in ycs if (_parse_float(rw.get(yc, "")) or 0.0) > 1e-12) >= 2 for rw in rows)
                    has_ns = any(sum(1 for yc in ycs if (_parse_float(rw.get(yc, "")) or 0.0) < -1e-12) >= 2 for rw in rows)
                    rotm = bool(nm > 1 and max((measure_text_pt(str(rw.get(xc, "")), 6.4, bold=True) for rw in rows), default=0.0) > sl - 2.5)
                    for im, rw in enumerate(rows):
                        xl, cx = str(rw.get(xc, "")), x0 + (im + 0.5) * sl; ccx[xl], ctp[xl] = cx, y1; _xtk(cx, y1, xl, rotm)
                        pa = na = 0.0; npc = nnc = 0
                        for yc in ycs:
                            yv = _parse_float(rw.get(yc, ""))
                            if yv is None: continue
                            if yv >= 0: yt, yb = _ypt(pa + yv), _ypt(pa); pa += yv; npc += (1 if abs(yv) > 1e-12 else 0); ctp[xl] = min(ctp[xl], yt)
                            else: yt, yb = _ypt(na), _ypt(na + yv); na += yv; nnc += 1
                            ax.add_patch(Rectangle((cx - bw * 0.5, yt), bw, max(0.0, yb - yt), facecolor=bp.color_map.get(yc, "#0072B2"), alpha=0.88, edgecolor="#1E293B", linewidth=0.6 * fs, zorder=5))
                        if has_ps and npc >= 1: tp_y = max(y0 + 6.0, _ypt(pa) - 3.5); ctp[xl] = min(ctp[xl], tp_y - 6.0); _tx(cx, tp_y, _format_tick_val(pa, False), 5.8, "#0F172A", "center", "baseline", b=True, z=7, bbox=_vb)
                        if has_ns and nnc >= 1: _tx(cx, min(y1 - 2.0, _ypt(na) + 3.0), _format_tick_val(na, False), 5.8, "#0F172A", "center", "top", b=True, z=7, bbox=_vb)
                elif ck == "box":
                    glst = [(c, [v for rw in rows if rw.get(xc, "") == c for v in [_parse_float(rw.get(ycs[0], ""))] if v is not None]) for c in cats] if blg else [(yc, [v for rw in rows for v in [_parse_float(rw.get(yc, ""))] if v is not None]) for yc in ycs]
                    slb = (x1 - x0) / max(1, len(glst)); bw = min(34.0, slb * 0.46)
                    rotm = bool(len(glst) > 1 and max((measure_text_pt(gl, 6.4, bold=True) for gl, _ in glst), default=0.0) > slb - 2.5)
                    for gi, (gl, vs) in enumerate(glst):
                        cx, col = x0 + (gi + 0.5) * slb, bp.color_map.get(gl, "#0072B2"); ccx[gl], ctp[gl] = cx, y1; _xtk(cx, y1, gl, rotm)
                        if vs:
                            q1, med, q3 = _quantile(vs, 0.25), _quantile(vs, 0.5), _quantile(vs, 0.75); iqr = q3 - q1
                            wl, wh = min((v for v in vs if v >= q1 - 1.5 * iqr), default=min(vs)), max((v for v in vs if v <= q3 + 1.5 * iqr), default=max(vs))
                            yq1, ym, yq3, ywl, ywh = _ypt(q1), _ypt(med), _ypt(q3), _ypt(wl), _ypt(wh); cap = bw * 0.30; ctp[gl] = min(ywh, _ypt(max(vs)) - 3.0)
                            _ln([cx, cx], [ywh, yq3], "#334155", 0.85); _ln([cx, cx], [yq1, ywl], "#334155", 0.85)
                            _ln([cx - cap, cx + cap], [ywh, ywh], "#334155", 0.85); _ln([cx - cap, cx + cap], [ywl, ywl], "#334155", 0.85)
                            ax.add_patch(Rectangle((cx - bw * 0.5, yq3), bw, max(0.8, yq1 - yq3), facecolor=to_rgba(col, 0.24), edgecolor=col, linewidth=1.05 * fs, zorder=5))
                            _ln([cx - bw * 0.5, cx + bw * 0.5], [ym, ym], "#0F172A", 1.35, 6)
                            for pi, v in enumerate(vs): ax.plot([cx + (0.0 if len(vs) <= 1 else (((pi % 5) - 2.0) / 2.0) * (bw * 0.24))], [_ypt(v)], color=col, marker="o", markersize=3.4 * fs, markeredgewidth=0.0, linestyle="none", zorder=7)
                else:
                    ns = max(1, len(ycs)); bw = min(42.0, (sl * 0.62) / ns); zy = _ypt(ymn if ylg else min(max(ymn, 0.0), ymx))
                    bdp = [_series_bar_dp([fv for rw in rows for fv in [_parse_float(rw.get(yc, ""))] if fv is not None]) for yc in ycs]
                    rotm = bool(nm > 1 and max((measure_text_pt(str(rw.get(xc, "")), 6.4, bold=True) for rw in rows), default=0.0) > sl - 2.5)
                    for im, rw in enumerate(rows):
                        xl, cx = str(rw.get(xc, "")), x0 + (im + 0.5) * sl; ccx[xl], ctp[xl] = cx, y1; _xtk(cx, y1, xl, rotm)
                        for si, yc in enumerate(ycs):
                            yv = _parse_float(rw.get(yc, ""))
                            if yv is None: continue
                            vy = _ypt(yv); by, bh, bx = min(vy, zy), max(0.8, abs(zy - vy)), cx - (bw * ns) * 0.5 + si * bw
                            ax.add_patch(Rectangle((bx, by), bw, bh, facecolor=bp.color_map.get(xl if ns == 1 else yc, "#0072B2"), alpha=0.88, edgecolor="#1E293B", linewidth=0.65 * fs, zorder=5))
                            ev = abs(_parse_float(rw.get(ecs[si], "")) or 0.0) if si < len(ecs) else 0.0; ex = bx + bw * 0.5; vt, vb = by, by + bh
                            if ev > 0: eh, el = _ypt(min(ymx, yv + ev)), _ypt(max((ymn * 1.001) if ylg else ymn, yv - ev)); _eb(ex, eh, el, "#1E293B", 3.8); vt, vb = min(eh, by), max(el, by + bh)
                            ctp[xl] = min(ctp[xl], vt)
                            if nm * ns <= 14:
                                vly = (vb + 3.0) if yv < 0 else max(y0 + 6.0, vt - 3.5)
                                if yv >= 0: ctp[xl] = min(ctp[xl], vly - 6.0)
                                _tx(ex, vly, _format_bar_val(yv, bdp[si]), 5.9, "#0F172A", "center", "top" if yv < 0 else "baseline", b=True, z=7, bbox=_vb)
                for si, (ca, cb, slb) in enumerate(getattr(bp, "sig_meta", None) or []):
                    xa, xb = ccx.get(ca), ccx.get(cb)
                    if xa is None or xb is None or abs(xb - xa) < 1.0: continue
                    lx, hx = min(xa, xb), max(xa, xb); bys = max(y0 + 8.0, min((v for k, v in ctp.items() if lx - 1 <= ccx.get(k, -1e9) <= hx + 1), default=y0 + 20.0) - 4.0)
                    _ln([lx, lx, hx, hx], [bys + 3.0, bys, bys, bys + 3.0], "#1E293B", 0.75, 8); _tx(0.5 * (lx + hx), bys - 2.0, slb, 6.0, "#0F172A", "center", "bottom", b=True, z=8)
                    for ck2 in list(ctp):
                        if lx - 1 <= ccx.get(ck2, -1e9) <= hx + 1: ctp[ck2] = min(ctp[ck2], bys - 8.5)
                _hb = dict(facecolor="#FFFFFF", alpha=0.92, edgecolor="none", pad=1.0)
                for hv, hl in hlm:
                    if ck != "hbar" and ymn - 1e-9 <= hv <= ymx + 1e-9:
                        hy = _ypt(hv); _ln([x0, x1], [hy, hy], "#64748B", 0.8, 3.6, "--")
                        if hl: below = (hy - 4.0 < y0 + 6.0); _tx(x1 - 3.0, hy + 4.0 if below else hy - 3.0, _to_mpl_mathtext(hl), 5.6, "#334155", "right", "top" if below else "bottom", z=9, bbox=_hb)
                vux: list[tuple[float, float, float]] = []
                for vv, vl in vlm:
                    vx = (_hxpt(vv) if (ck == "hbar" and ymn - 1e-9 <= vv <= ymx + 1e-9) else (_nx(vv) if (ck in ("line", "scatter") and xml is not None and xmh is not None and xml - 1e-9 <= vv <= xmh + 1e-9) else None))
                    if vx is not None:
                        _ln([vx, vx], [y0, y1], "#64748B", 0.8, 3.6, "--")
                        if vl:
                            tw = measure_text_pt(vl, 5.8) * 1.12 + 1.5; lx = min(x1 - tw - 3.0, max(x0 + 3.0, vx + 3.0)); ly = y0 + 6.5
                            while any(lx < ox2 + 2.0 and lx + tw > ox1 - 2.0 and abs(ly - oy) < 8.5 for ox1, ox2, oy in vux): ly += 9.5
                            vux.append((lx, lx + tw, ly)); _tx(lx, ly, _to_mpl_mathtext(vl), 5.6, "#334155", "left", z=9, bbox=_hb)

        if layout.title_rect and layout.title_lines:
            _tx(layout.title_rect.x, layout.title_rect.cy, _to_mpl_mathtext("\n".join(layout.title_lines)), layout.title_font_size * 0.96, "#0F172A", "left", "center", True, 10, 6.0)
        if layout.schematic_letter:
            sr = layout.schematic_rect; _tx(sr.x + 8.0, sr.y + 11.5, layout.schematic_letter, 10.2, "#0F172A", "left", "center", True, 10, 6.0)
        if layout.legend_rect and layout.legend_items:
            lr = layout.legend_rect; _ln([lr.x + 2.0, lr.x2 - 2.0], [lr.y + 0.5, lr.y + 0.5], "#E2E8F0", 0.60, 8)
            lfs = 6.5 if layout.width_mm <= 105.0 else 7.0
            for li in layout.legend_items:
                ym = li.rect.cy
                if li.kind == "edge":
                    lx1, lx2 = li.rect.x + 2.0, li.rect.x + 20.0
                    _ln([lx1, (lx2 - 5.2) if li.op == "..>" else (lx2 - 2.0)], [ym, ym], li.stroke, 1.30, 9, "--" if li.dash else "-")
                    if li.op in ("->", "=>", "..>"):
                        ax.add_patch(Polygon([(lx2, ym), (lx2 - 5.2, ym + 2.5), (lx2 - 5.2, ym - 2.5)], closed=True, facecolor="#FFFFFF" if li.op == "..>" else li.stroke, edgecolor=li.stroke if li.op == "..>" else "none", linewidth=1.0 * fs, zorder=10))
                    elif li.op == "-|": _ln([lx2 - 1.2, lx2 - 1.2], [ym - 3.6, ym + 3.6], li.stroke, 1.85, 10)
                    elif li.op == "--":
                        ax.add_patch(Circle((lx1, ym), radius=1.8, facecolor=li.stroke, edgecolor="none", zorder=10))
                        ax.add_patch(Circle((lx2 - 2.0, ym), radius=1.8, facecolor=li.stroke, edgecolor="none", zorder=10))
                    elif li.op == "<->":
                        ax.add_patch(Polygon([(lx1, ym), (lx1 + 4.6, ym + 2.2), (lx1 + 4.6, ym - 2.2)], closed=True, facecolor=li.stroke, edgecolor="none", zorder=10))
                        ax.add_patch(Polygon([(lx2, ym), (lx2 - 4.6, ym + 2.2), (lx2 - 4.6, ym - 2.2)], closed=True, facecolor=li.stroke, edgecolor="none", zorder=10))
                    tx = li.rect.x + 24.0
                elif li.kind == "swatch_title":
                    _tx(li.rect.x + 2.0, ym, _to_mpl_mathtext(li.label), lfs, "#475569", "left", "center", True, 9, 4.8); continue
                elif li.kind == "swatch":
                    ax.add_patch(Rectangle((li.rect.x + 1.5, ym - 3.0), 8.0, 6.0, facecolor=(li.fill or li.stroke), edgecolor=li.stroke, linewidth=0.80 * fs, zorder=10)); tx = li.rect.x + 12.5
                else:
                    _fb(li.rect.x + 0.5, ym - 4.4, 19.5, 8.8, 2.2, "#F1F5F9", "#94A3B8", 0.55, 9.5)
                    _tx(li.rect.x + 10.25, ym, "LOF", 5.0, "#334155", "center", "center", True, 10, 4.2)
                    tx = li.rect.x + 23.0
                _tx(tx, ym, _to_mpl_mathtext(li.label), lfs, "#334155", "left", "center", False, 9, 4.8)
        if layout.caption_rect and layout.caption_lines:
            _tx(layout.caption_rect.x, layout.caption_rect.y + 2.0, _to_mpl_mathtext("\n".join(layout.caption_lines)), layout.caption_font_size * 0.94, "#334155", "left", "top", False, 10, 4.8)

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
# ---------------------------------------------------------------------------

def _pdf_esc(s: str) -> str:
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


def _export_fallback_png(layout: FigureLayout, png_path: Path, dpi: int = 300, w_mm: Optional[float] = None, h_mm: Optional[float] = None) -> bool:
    """Pure-Python stdlib degraded PNG writer drawing boxes, edges, and 5x7 bitmap labels."""
    ew = float(w_mm) if (w_mm is not None and w_mm > 10.0) else layout.width_mm
    eh = float(h_mm) if (h_mm is not None and h_mm > 10.0) else layout.height_mm
    w, h = max(64, int(round((ew / MM_PER_INCH) * dpi))), max(64, int(round((eh / MM_PER_INCH) * dpi)))
    sx, sy = w / max(1.0, layout.width_pt), h / max(1.0, layout.height_pt)
    buf, stride = bytearray([255] * (w * h * 3)), w * 3
    def fill_rect(x1: int, y1: int, x2: int, y2: int, col: tuple[int, int, int]) -> None:
        x1, x2, y1, y2 = max(0, x1), min(w, x2), max(0, y1), min(h, y2)
        if x1 >= x2 or y1 >= y2: return
        rb = bytes(col) * (x2 - x1)
        for y in range(y1, y2): off = y * stride + x1 * 3; buf[off : off + len(rb)] = rb
    def stroke_rect(x1: int, y1: int, x2: int, y2: int, col: tuple[int, int, int], t: int = 2) -> None:
        fill_rect(x1, y1, x2, y1 + t, col); fill_rect(x1, y2 - t, x2, y2, col); fill_rect(x1, y1, x1 + t, y2, col); fill_rect(x2 - t, y1, x2, y2, col)
    def draw_text(text: str, rx1: int, ry1: int, rx2: int, ry2: int, col: tuple[int, int, int] = (15, 23, 42)) -> None:
        s = text.upper().strip() or "LABEL"; sc = max(1, min(3, max(8, ry2 - ry1 - 4) // 9)); cw = 6 * sc
        s = s[:max(1, max(8, rx2 - rx1 - 6) // cw)]; tx = rx1 + max(3, (rx2 - rx1 - len(s) * cw) // 2); ty = ry1 + max(2, (ry2 - ry1 - 7 * sc) // 2)
        for ch in s:
            for ri, bits in enumerate(_FONT_5X7.get(ch, _FONT_5X7["-"])):
                for ci in range(5):
                    if bits & (1 << (4 - ci)): fill_rect(tx + ci * sc, ty + ri * sc, tx + (ci + 1) * sc, ty + (ri + 1) * sc, col)
            tx += cw
    for g in layout.groups:
        x1, y1, x2, y2 = int(g.rect.x*sx), int(g.rect.y*sy), int(g.rect.x2*sx), int(g.rect.y2*sy)
        fill_rect(x1, y1, x2, y2, _hex_to_rgb(g.fill, (248, 250, 252))); stroke_rect(x1, y1, x2, y2, _hex_to_rgb(g.stroke, (100, 116, 139)), t=max(2, int(sx)))
        draw_text(" ".join(g.label_lines), int(g.header_rect.x*sx), int(g.header_rect.y*sy), int(g.header_rect.x2*sx), int(g.header_rect.y2*sy), _hex_to_rgb(g.header_text, (30, 41, 59)))
    for n in layout.nodes:
        x1, y1, x2, y2 = int(n.rect.x*sx), int(n.rect.y*sy), int(n.rect.x2*sx), int(n.rect.y2*sy)
        fill_rect(x1, y1, x2, y2, _hex_to_rgb(n.fill, (241, 245, 249))); stroke_rect(x1, y1, x2, y2, _hex_to_rgb(n.stroke, (37, 99, 235)), t=max(2, int(sx)))
        draw_text(" ".join(n.lines), x1, y1, x2, y2, _hex_to_rgb(n.text_color, (15, 23, 42)))
    for e in layout.edges:
        col, t = _hex_to_rgb(e.stroke, (37, 99, 235)), max(2, int(round(1.5 * sx)))
        for i in range(len(e.points) - 1):
            ax, ay, bx, by = int(e.points[i][0]*sx), int(e.points[i][1]*sy), int(e.points[i+1][0]*sx), int(e.points[i+1][1]*sy)
            fill_rect(min(ax, bx), min(ay, by), max(ax, bx) + t, max(ay, by) + t, col)
        if e.label_rect and e.label_text:
            lx1, ly1, lx2, ly2 = int(e.label_rect.x*sx), int(e.label_rect.y*sy), int(e.label_rect.x2*sx), int(e.label_rect.y2*sy)
            fill_rect(lx1, ly1, lx2, ly2, (255, 255, 255)); draw_text(e.label_text, lx1, ly1, lx2, ly2, (30, 41, 59))
    png_path.parent.mkdir(parents=True, exist_ok=True); png_path.write_bytes(encode_rgb_png(w, h, bytes(buf), dpi=dpi)); return True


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
    dom_eval_js: Optional[str] = None,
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

    _svg_has_dark_bg = False
    if layout is None:
        try:
            _svg_head = svg_path.read_text(encoding="utf-8-sig", errors="replace")[:4000]
            _dark_col = r"(?:#0{3}(?:0{3})?\b|#0[0-9a-f]{5}\b|#1[0-9a-f]{5}\b|black\b|rgb\(\s*[0-2]?\d\s*,\s*[0-2]?\d\s*,\s*[0-2]?\d\s*\))"
            _svg_has_dark_bg = bool(
                re.search(rf"<svg\b[^>]*background(?:-color)?\s*:\s*{_dark_col}", _svg_head, flags=re.I | re.S)
                or re.search(rf"<rect\b[^>]*\bfill\s*(?:=\s*[\"']|:\s*){_dark_col}", _svg_head, flags=re.I | re.S)
            )
        except Exception:
            _svg_has_dark_bg = False

    def _validate_png(path: Path, *, check_black: bool = True) -> bool:
        m = measure_png(path, layout=layout, expected_width_mm=w_mm, expected_height_mm=h_mm, target_dpi=dpi)
        if not (m.get("valid") and not m.get("blank")):
            return False
        if check_black and float(m.get("black_frac", 0.0)) > 0.55:
            return False
        return True

    def _validate_pdf(path: Path, require_embedded: bool = True, require_no_missing: bool = False) -> bool:
        m = measure_pdf(path)
        if not m.get("valid") or m.get("text_length", 0) <= 0:
            return False
        if require_embedded and (not m.get("fonts") or m.get("unembedded_fonts")):
            return False
        if require_no_missing and int(m.get("missing_glyphs") or 0) > 0:
            return False
        return True

    _chr_pdf_bak: Optional[tuple[bytes, str]] = None
    if "chromium" not in disabled and (png_target or pdf_target):
        p_ok, d_ok, ver, err, dom_raw = _export_chromium(svg_path, png_target, pdf_target, w_mm, h_mm, dpi, dom_eval_js=dom_eval_js)
        if dom_raw is not None:
            bundle.dom_raw = dom_raw
        if png_target:
            if p_ok and _validate_png(png_target, check_black=(layout is not None)):
                attempts_png.append(f"chromium({ver}):ok")
                png_done = ExportItem("png", png_target, True, "chromium", ver, False, "", list(attempts_png))
            else:
                attempts_png.append(f"chromium:{err or 'validation_failed'}")
                if png_target.is_file():
                    png_target.unlink()
        if pdf_target:
            if d_ok and _validate_pdf(pdf_target, require_embedded=True, require_no_missing=("pymupdf" not in disabled)):
                attempts_pdf.append(f"chromium({ver}):ok")
                pdf_done = ExportItem("pdf", pdf_target, True, "chromium", ver, False, "", list(attempts_pdf))
            else:
                if d_ok and pdf_target.is_file() and _validate_pdf(pdf_target, require_embedded=True, require_no_missing=False):
                    _chr_pdf_bak = (pdf_target.read_bytes(), ver)
                attempts_pdf.append(f"chromium:{err or 'pdf_validation_failed'}")
                if pdf_target.is_file():
                    pdf_target.unlink()

    if (
        "chromium" not in disabled
        and "chromium_cli" not in disabled
        and ((png_target and not png_done) or (pdf_target and not pdf_done))
    ):
        need_p = png_target if (png_target and not png_done) else None
        need_d = pdf_target if (pdf_target and not pdf_done) else None
        p_ok, d_ok, ver, err = _export_chromium_cli(svg_path, need_p, need_d, w_mm, h_mm, dpi)
        if need_p:
            if p_ok and _validate_png(need_p, check_black=(layout is not None)):
                attempts_png.append(f"chromium_cli({ver}):ok")
                png_done = ExportItem("png", need_p, True, "chromium_cli", ver, False, "", list(attempts_png))
            elif err != "chromium_cli_not_found":
                attempts_png.append(f"chromium_cli:{err or 'validation_failed'}")
                if need_p.is_file():
                    need_p.unlink()
        if need_d:
            if d_ok and _validate_pdf(need_d, require_embedded=True, require_no_missing=("pymupdf" not in disabled)):
                attempts_pdf.append(f"chromium_cli({ver}):ok")
                pdf_done = ExportItem("pdf", need_d, True, "chromium_cli", ver, False, "", list(attempts_pdf))
            elif err != "chromium_cli_not_found":
                if _chr_pdf_bak is None and d_ok and need_d.is_file() and _validate_pdf(need_d, require_embedded=True, require_no_missing=False):
                    _chr_pdf_bak = (need_d.read_bytes(), ver)
                attempts_pdf.append(f"chromium_cli:{err or 'pdf_validation_failed'}")
                if need_d.is_file():
                    need_d.unlink()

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
        if need_p and p_ok and _validate_png(need_p, check_black=(layout is not None or not _svg_has_dark_bg)):
            attempts_png.append(f"svg_tools({ver}):ok")
            png_done = ExportItem("png", need_p, True, "svg_tools", ver, False, "", list(attempts_png))
        elif need_p and need_p.is_file():
            need_p.unlink()
        if need_d and d_ok and _validate_pdf(need_d, require_embedded=True):
            attempts_pdf.append(f"svg_tools({ver}):ok")
            pdf_done = ExportItem("pdf", need_d, True, "svg_tools", ver, False, "", list(attempts_pdf))
        elif need_d and need_d.is_file():
            need_d.unlink()

    if "pymupdf" not in disabled and ((png_target and not png_done) or (pdf_target and not pdf_done)):
        need_p = png_target if (png_target and not png_done) else None
        need_d = pdf_target if (pdf_target and not pdf_done) else None
        p_ok, d_ok, ver, err = _export_pymupdf(svg_path, need_p, need_d, w_mm, h_mm, dpi)
        if need_p:
            if p_ok and _validate_png(need_p, check_black=(layout is not None or not _svg_has_dark_bg)):
                attempts_png.append(f"pymupdf({ver}):ok")
                png_done = ExportItem("png", need_p, True, "pymupdf", ver, False, "", list(attempts_png))
            else:
                attempts_png.append(f"pymupdf:{err or 'validation_failed'}")
                if need_p.is_file():
                    need_p.unlink()
        if need_d:
            strict_ok = d_ok and _validate_pdf(need_d, require_embedded=True)
            if strict_ok:
                attempts_pdf.append(f"pymupdf({ver}):ok")
                pdf_done = ExportItem("pdf", need_d, True, "pymupdf", ver, False, "", list(attempts_pdf))
            elif _chr_pdf_bak is not None:
                need_d.write_bytes(_chr_pdf_bak[0])
                attempts_pdf.append(f"chromium({_chr_pdf_bak[1]}):restored_embedded")
                pdf_done = ExportItem("pdf", need_d, True, "chromium", _chr_pdf_bak[1], False, "", list(attempts_pdf))
            elif d_ok and _validate_pdf(need_d, require_embedded=False) and (layout is None or "matplotlib" in disabled):
                attempts_pdf.append(f"pymupdf({ver}):ok_no_embed_fallback")
                pdf_done = ExportItem("pdf", need_d, True, "pymupdf", ver, False, "", list(attempts_pdf))
            else:
                attempts_pdf.append(f"pymupdf:{err or 'pdf_font_or_text_check_failed'}")
                if need_d.is_file():
                    need_d.unlink()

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
# ---------------------------------------------------------------------------

def make_difference_png(before_png: Path, after_png: Path, diff_out: Path, dpi: int = 150) -> dict[str, Any]:
    if not before_png.is_file() or not after_png.is_file(): return {"ok": False}
    diff_out.parent.mkdir(parents=True, exist_ok=True)
    _ret = lambda nc, tot, b: {"ok": True, "path": str(diff_out), "changed_pixels": nc, "total_pixels": max(1, tot), "changed_frac": round(nc/max(1, tot), 5), "changed_pixel_bounds": b}
    try:
        from PIL import Image, ImageChops, ImageOps  # type: ignore
        def _rgb_w(im: Any) -> Any:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA"); bg = Image.new("RGB", rgba.size, (255, 255, 255)); bg.paste(rgba, mask=rgba.split()[-1]); return bg
            return im.convert("RGB")
        with Image.open(before_png) as bi, Image.open(after_png) as ai:
            br, ar = _rgb_w(bi), _rgb_w(ai); tw = min(1200, max(br.width, ar.width))
            if br.width != tw and br.width > 0: br = br.resize((tw, max(1, int(round(br.height*tw/br.width)))), Image.LANCZOS)
            th = br.height
            if ar.size != (tw, th): ar = ar.resize((tw, th), Image.LANCZOS)
            dr, dg, db = ImageChops.difference(br, ar).split()
            m = ImageChops.lighter(ImageChops.lighter(dr, dg), db).point(lambda v: 255 if v > 12 else 0)
            bb, nc = m.getbbox(), int(m.histogram()[255])
            Image.composite(Image.new("RGB", (tw, th), (220, 38, 38)), ImageOps.grayscale(ar).point(lambda g: 175+(g*80)//255).convert("RGB"), m).save(str(diff_out), format="PNG")
        inject_png_phys(diff_out, dpi)
        return _ret(nc, tw*th, [bb[0], bb[1], bb[2]-1, bb[3]-1] if bb else [])
    except Exception: pass
    try:
        bw, bh, bp = decode_png_rgb_pure_python(before_png); aw, ah, ap = decode_png_rgb_pure_python(after_png)
        w, h = max(1, min(bw, aw)), max(1, min(bh, ah)); out = bytearray(w*h*3); x1, y1, x2, y2, nc = w, h, -1, -1, 0
        for y in range(h):
            by, ay = (y*bh)//h, (y*ah)//h
            for x in range(w):
                bx, ax = (x*bw)//w, (x*aw)//w
                bi, ai, oi = (by*bw+bx)*3, (ay*aw+ax)*3, (y*w+x)*3
                if max(abs(bp[bi]-ap[ai]), abs(bp[bi+1]-ap[ai+1]), abs(bp[bi+2]-ap[ai+2])) > 12:
                    out[oi:oi+3] = b"\xdc\x26\x26"; nc += 1; x1, y1, x2, y2 = min(x1, x), min(y1, y), max(x2, x), max(y2, y)
                else: out[oi:oi+3] = bytes([175 + ((ap[ai]+ap[ai+1]+ap[ai+2])//3)*80//255])*3
        diff_out.write_bytes(encode_rgb_png(w, h, bytes(out), dpi=dpi))
        return _ret(nc, w*h, [x1, y1, x2, y2] if nc else [])
    except Exception: return {"ok": False}


def make_before_after_png(before_png: Path, after_png: Path, out_png: Path, dpi: int = 150, diff_out: Optional[Path] = None) -> bool:
    """Create a side-by-side Before vs After comparison PNG (Pillow fast path or pure-Python fallback)."""
    if not before_png.is_file() or not after_png.is_file():
        return False
    out_png.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw  # type: ignore

        with Image.open(before_png) as b_im, Image.open(after_png) as a_im:
            b_rgb = b_im.convert("RGB")
            a_rgb = a_im.convert("RGB")
            target_w = min(1000, max(b_rgb.width, a_rgb.width))
            if b_rgb.width != target_w and b_rgb.width > 0:
                sb = target_w / b_rgb.width
                b_rgb = b_rgb.resize((target_w, max(1, int(round(b_rgb.height * sb)))), Image.LANCZOS)
            if a_rgb.width != target_w and a_rgb.width > 0:
                sa = target_w / a_rgb.width
                a_rgb = a_rgb.resize((target_w, max(1, int(round(a_rgb.height * sa)))), Image.LANCZOS)
            from PIL import ImageFont  # type: ignore
            gap = 16
            cw = b_rgb.width + gap + a_rgb.width + 20
            hdr_sz = max(18, min(28, int(round(cw / 82.0))))
            header_h = hdr_sz + 18
            ch = max(b_rgb.height, a_rgb.height) + header_h + 16
            canvas = Image.new("RGB", (cw, ch), (248, 250, 252))
            draw = ImageDraw.Draw(canvas)
            hdr_font = None
            for fp in (
                "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ):
                if Path(fp).is_file():
                    try: hdr_font = ImageFont.truetype(fp, hdr_sz); break
                    except Exception: pass
            draw.rectangle([0, 0, cw, header_h], fill=(15, 23, 42))
            draw.text((14, 9), "BEFORE (original / v1)", fill=(255, 255, 255), font=hdr_font)
            draw.text((10 + b_rgb.width + gap + 4, 9), "AFTER (edited / v2)", fill=(167, 243, 208), font=hdr_font)
            canvas.paste(b_rgb, (10, header_h + 8))
            canvas.paste(a_rgb, (10 + b_rgb.width + gap, header_h + 8))
            draw.line([(10 + b_rgb.width + gap // 2, header_h), (10 + b_rgb.width + gap // 2, ch)], fill=(148, 163, 184), width=2)
            canvas.save(str(out_png), format="PNG")
        inject_png_phys(out_png, dpi)
        if diff_out is not None:
            make_difference_png(before_png, after_png, diff_out, dpi=dpi)
        return True
    except Exception:
        pass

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
        if diff_out is not None:
            make_difference_png(before_png, after_png, diff_out, dpi=dpi)
        return True
    except Exception:
        return False

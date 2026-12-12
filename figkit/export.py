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

from .dom_audit import _ctm, _pt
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


def _svg_dimensions_mm(svg_path: Path, layout: Optional[Any]) -> tuple[float, float]:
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
            try:
                browser = p.chromium.launch(args=list(CHROMIUM_LAUNCH_ARGS), timeout=35000)
            except Exception as exc_launch:
                sys_bin = _find_chromium_cli()
                if not sys_bin:
                    raise exc_launch
                browser = p.chromium.launch(executable_path=sys_bin, args=list(CHROMIUM_LAUNCH_ARGS), timeout=35000)
            try:
                page = browser.new_page(viewport={"width": vw, "height": vh}, device_scale_factor=scale)
                page.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.url.startswith(("http://", "https://", "file://"))
                    else route.continue_(),
                )
                page.set_content(html, wait_until="load", timeout=30000)
                try:
                    page.evaluate("() => (document.fonts && document.fonts.ready) ? document.fonts.ready.then(() => true) : true")
                except Exception:
                    pass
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
    """Flatten inline sub/superscript <tspan dy> runs (flat or nested inside line <tspan x=...>) to Unicode for MuPDF."""
    if "<tspan" not in svg_text.lower():
        return svg_text

    def _parse_fs_units(fs_s: str, ref_fs: float) -> float:
        s = (fs_s or "").strip().lower()
        if not s:
            return ref_fs
        if s.endswith("%"):
            return (_svg_num(s[:-1], 100.0) / 100.0) * ref_fs
        if s.endswith("em"):
            return _svg_num(s[:-2], 1.0) * ref_fs
        if s.endswith("pt"):
            return _svg_num(s[:-2], ref_fs) * (4.0 / 3.0)
        return _svg_num(s, ref_fs)

    def _parse_dy_units(dy_s: str, ref_fs: float) -> float:
        s = (dy_s or "").strip().lower()
        if not s:
            return 0.0
        if s.endswith("em"):
            return _svg_num(s[:-2], 0.0) * ref_fs
        if s.endswith("%"):
            return (_svg_num(s[:-1], 0.0) / 100.0) * ref_fs
        if s.endswith("pt"):
            return _svg_num(s[:-2], 0.0) * (4.0 / 3.0)
        return _svg_num(s, 0.0)

    def _fmt_xml_attr(k: str, v: str) -> str:
        if k.startswith("{"):
            ns, local = k[1:].split("}", 1)
            if ns == "http://www.w3.org/XML/1998/namespace":
                k_out = f"xml:{local}"
            elif ns == "http://www.w3.org/1999/xlink":
                k_out = f"xlink:{local}"
            else:
                # Drop editor-only namespaced attributes (sodipodi/inkscape) in temporary MuPDF buffer
                return ""
        else:
            k_out = k
        return f' {k_out}="{_xml_esc(v, {chr(34): "&quot;"})}"'

    # Collect root <svg> xmlns declarations so editor-prefixed attributes (sodipodi:role, xlink:href) parse cleanly
    _ns_decls = {
        "xmlns": "http://www.w3.org/2000/svg",
        "xmlns:xlink": "http://www.w3.org/1999/xlink",
        "xmlns:sodipodi": "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd",
        "xmlns:inkscape": "http://www.inkscape.org/namespaces/inkscape",
    }
    m_svg_open = re.search(r"<svg\b([^>]*)>", svg_text, flags=re.S | re.I)
    if m_svg_open:
        for nm, nv in re.findall(r"""(xmlns(?::[A-Za-z0-9_-]+)?)\s*=\s*["']([^"']+)["']""", m_svg_open.group(1)):
            _ns_decls[nm] = nv
    _wrap_ns_attrs = "".join(f' {k}="{_xml_esc(v, {chr(34): "&quot;"})}"' for k, v in _ns_decls.items())

    def _convert_inline_children(el: ET.Element, parent_fs: float) -> Optional[str]:
        """If el has inline (non-anchored) sub/sup <tspan> children, return flattened XML body string; else None."""
        kids = list(el)
        if not kids:
            return None
        has_script_inline = False
        probe_dy = 0.0
        for ch in kids:
            if not ch.tag.lower().endswith("tspan"):
                continue
            if "x" in ch.attrib or "y" in ch.attrib:
                return None
            dy_v = _parse_dy_units(ch.attrib.get("dy") or "", parent_fs)
            if abs(dy_v) >= parent_fs * 0.65:
                # Multi-line tspan (e.g. dy="1.2em"): never flatten lines together!
                return None
            probe_dy += dy_v
            fs_s = (ch.attrib.get("font-size") or "").strip()
            ts_fs = _parse_fs_units(fs_s, parent_fs) if fs_s else parent_fs
            bshift = (ch.attrib.get("baseline-shift") or "").strip().lower()
            if (ts_fs < parent_fs * 0.92 and abs(probe_dy) > 0.35) or bshift in ("sub", "super"):
                has_script_inline = True
        if not has_script_inline:
            return None

        buf: list[str] = []
        if el.text:
            buf.append(el.text.replace("\u200b", ""))
        cum_dy = 0.0
        for ch in kids:
            if not ch.tag.lower().endswith("tspan"):
                continue
            ct = "".join(ch.itertext()).replace("\u200b", "")
            dy_v = _parse_dy_units(ch.attrib.get("dy") or "", parent_fs)
            cum_dy += dy_v
            fs_s = (ch.attrib.get("font-size") or "").strip()
            ts_fs = _parse_fs_units(fs_s, parent_fs) if fs_s else parent_fs
            bshift = (ch.attrib.get("baseline-shift") or "").strip().lower()
            is_small = ts_fs < parent_fs * 0.92
            if (is_small and cum_dy > 0.35) or bshift == "sub":
                if ct and all(c in "0123456789+-=()x" for c in ct):
                    buf.append(ct.translate(_UNI_SUB_MAP))
                elif len(ct) >= 3 and ct[0].isupper():
                    buf.append("_" + ct)
                else:
                    buf.append(ct)
            elif (is_small and cum_dy < -0.35) or bshift == "super":
                if ct and all(c in "0123456789+-−=()n*" for c in ct):
                    buf.append(ct.translate(_UNI_SUP_MAP))
                elif len(ct) >= 2 and all(c.isascii() for c in ct) and any(c.isalpha() for c in ct):
                    buf.append("^" + ct)
                else:
                    buf.append(ct)
            else:
                buf.append(ct)
            if ch.tail:
                buf.append(ch.tail.replace("\u200b", ""))
        return _xml_esc("".join(buf))

    def _ser_el(node: ET.Element) -> str:
        tname = node.tag.rsplit("}", 1)[-1] if "}" in node.tag else node.tag
        attrs_s = "".join(_fmt_xml_attr(k, v) for k, v in node.attrib.items())
        inner = [_xml_esc(node.text)] if node.text else []
        for sub in list(node):
            inner.append(_ser_el(sub))
            if sub.tail:
                inner.append(_xml_esc(sub.tail))
        return f"<{tname}{attrs_s}>{''.join(inner)}</{tname}>"

    def _fix_text_el(m: re.Match[str]) -> str:
        raw_t = m.group(0)
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        if "<tspan" not in body.lower():
            return raw_t
        m_pfs = re.search(r'font-size\s*(?:=\s*["\']|:\s*)([0-9.]+)', open_tag, flags=re.I)
        parent_fs = float(m_pfs.group(1)) if m_pfs else 8.0
        try:
            wrap = ET.fromstring(f"<svg{_wrap_ns_attrs}>{raw_t}</svg>")
            t_el = wrap[0]
        except Exception:
            return raw_t
        # Case 1: direct inline sub/sup <tspan> children inside <text>
        direct_flat = _convert_inline_children(t_el, parent_fs)
        if direct_flat is not None:
            return open_tag + direct_flat + close_tag
        # Case 2: line <tspan x=...> children whose own children are inline sub/sup <tspan>s
        changed = False
        rebuilt_lines: list[str] = []
        if t_el.text:
            rebuilt_lines.append(_xml_esc(t_el.text))
        for ch in list(t_el):
            if ch.tag.lower().endswith("tspan"):
                lfs = _parse_fs_units(ch.attrib.get("font-size") or "", parent_fs)
                inner_flat = _convert_inline_children(ch, lfs)
                if inner_flat is not None:
                    changed = True
                    attrs_s = "".join(_fmt_xml_attr(k, v) for k, v in ch.attrib.items())
                    rebuilt_lines.append(f"<tspan{attrs_s}>{inner_flat}</tspan>")
                else:
                    rebuilt_lines.append(_ser_el(ch))
            if ch.tail:
                rebuilt_lines.append(_xml_esc(ch.tail))
        if changed:
            return open_tag + "".join(rebuilt_lines) + close_tag
        return raw_t

    return re.sub(r"(<text\b[^>]*>)(.*?)(</text>)", _fix_text_el, svg_text, flags=re.S | re.I)


def _normalize_fonts_for_pymupdf(svg_text: str) -> str:
    """Normalize numeric bold weights and quoted font-family lists inside style attrs so MuPDF keeps bold sans-serif."""
    def _fix_st(m: re.Match[str]) -> str:
        q, body = m.group(1), m.group(2)
        b2 = re.sub(r"\bfont-weight\s*:\s*[6789]00\b", "font-weight: bold", body, flags=re.I)
        b2 = re.sub(
            r"(font-family\s*:\s*)((?:&apos;|&quot;|[^;])+)",
            lambda fm: fm.group(1) + fm.group(2).replace("'", "").replace("&apos;", "").replace("&quot;", ""),
            b2,
            flags=re.I,
        )
        return f"style={q}{b2}{q}"
    out = re.sub(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", _fix_st, svg_text, flags=re.S | re.I)
    out = re.sub(r"""font-weight\s*=\s*(["'])[6789]00\1""", r'font-weight="bold"', out, flags=re.I)
    return out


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
            has_stroke_none = bool(
                re.search(r'(?<![\w-])stroke\s*=\s*["\']none["\']', tag, flags=re.I)
                or re.search(r'(?<![\w-])stroke\s*:\s*none\b', tag, flags=re.I)
                or not re.search(r'(?<![\w-])stroke\s*(?:=|:)', tag, flags=re.I)
            )
            if has_stroke_none:
                return tag
            rx = _attr_f(tag, "rx", 0.0)
            ry = _attr_f(tag, "ry", rx)
            pts = _rounded_rect_perimeter(
                _attr_f(tag, "x"), _attr_f(tag, "y"),
                _attr_f(tag, "width"), _attr_f(tag, "height"),
                rx, ry,
            )
            has_fill_none = bool(
                re.search(r'(?<![\w-])fill\s*=\s*["\']none["\']', tag, flags=re.I)
                or re.search(r'(?<![\w-])fill\s*:\s*none\b', tag, flags=re.I)
            )
            if not has_fill_none:
                d_str_r = _dash_polyline_to_path_d(pts, pat)
                if not d_str_r:
                    return tag
                # Split filled dashed <rect> into fill-only <rect stroke="none"/> + dashed border <path fill="none"/>
                open_body_r = re.sub(r"</rect>\s*$", "", tag, flags=re.I).rstrip()
                open_body_r = open_body_r[:-2] if open_body_r.endswith("/>") else open_body_r[:-1]
                fill_attrs = open_body_r[5:]
                fill_attrs = re.sub(r'\s*(?<![\w-])stroke(?:-[a-z-]+)?\s*=\s*["\'][^"\']*["\']', "", fill_attrs, flags=re.I)
                fill_attrs = re.sub(
                    r'(style\s*=\s*["\'])([^"\']*)(["\'])',
                    lambda sm: sm.group(1) + re.sub(r'(?<![\w-])stroke(?:-[a-z-]+)?\s*:\s*[^;"\']+;?', "", sm.group(2), flags=re.I) + sm.group(3),
                    fill_attrs,
                    flags=re.I,
                )
                fill_rect = f'<rect{fill_attrs} stroke="none"/>'
                dash_inner = _clean_dash_attrs(open_body_r[5:], ("x", "y", "width", "height", "rx", "ry", "fill", "fill-opacity", "id"))
                dash_inner = re.sub(
                    r'(style\s*=\s*["\'])([^"\']*)(["\'])',
                    lambda sm: sm.group(1) + re.sub(r'(?<![\w-])fill(?:-opacity)?\s*:\s*[^;"\']+;?', "", sm.group(2), flags=re.I) + sm.group(3),
                    dash_inner,
                    flags=re.I,
                )
                return f'{fill_rect}\n<path d="{d_str_r}"{dash_inner} fill="none"/>'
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
        flat_svg = _normalize_fonts_for_pymupdf(_expand_dasharray_for_pymupdf(_close_polygons_for_pymupdf(_expand_markers_for_pymupdf(_merge_inline_tspans_for_pymupdf(flat_svg)))))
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


def _parse_svg_color_safe(col: str, default: Optional[str] = None) -> Optional[str]:
    c = (col or "").strip()
    if not c or c.lower() in ("none", "transparent") or c.lower().startswith("url("):
        return default
    return c


def _svg_num(val: Optional[str], dflt: float = 0.0) -> float:
    if not val:
        return dflt
    m = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", str(val))
    return float(m.group(1)) if m else dflt


def _svg_viewbox(root: ET.Element) -> tuple[float, float, float, float]:
    vb = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", root.attrib.get("viewBox", ""))]
    if len(vb) == 4 and vb[2] > 0 and vb[3] > 0:
        return vb[0], vb[1], vb[2], vb[3]
    return 0.0, 0.0, max(100.0, _svg_num(root.attrib.get("width"), 510.0)), max(80.0, _svg_num(root.attrib.get("height"), 320.0))


def _export_matplotlib(
    svg_path: Path,
    targets: dict[str, Path],
    dpi: int,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
) -> tuple[dict[str, bool], str, str]:
    """Generic SVG-to-Matplotlib vector/raster fallback renderer (zero layout.py coupling, CJK-safe)."""
    results = {k: False for k in targets}
    try:
        import logging, matplotlib  # type: ignore

        matplotlib.use("Agg", force=True)
        logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.colors import to_rgba  # type: ignore
        from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, PathPatch, Polygon, Rectangle  # type: ignore
        from matplotlib.path import Path as MplPath  # type: ignore
        from .svgin import _DEFS_CONTAINERS, _ltag, _parse_path_points, _parse_polyline_points, _resolve_el_style, extract_svg_element_text

        ver = getattr(matplotlib, "__version__", "unknown")
        # Inline CSS, flatten SVG gradients, and expand external <marker> arrowheads in-memory for faithful Matplotlib fallback
        raw_svg_s = svg_path.read_text(encoding="utf-8", errors="replace")
        try:
            raw_svg_s = _flatten_svg_gradients_for_pymupdf(_inline_css_for_pymupdf(_normalize_legacy_svg_css_for_render(raw_svg_s)))
            raw_svg_s = _expand_markers_for_pymupdf(raw_svg_s)
        except Exception:
            pass
        root = ET.fromstring(raw_svg_s)
        vx, vy, vw, vh = _svg_viewbox(root)
        css = parse_svg_css_classes(root)
        pm = {c: pr for pr in root.iter() for c in pr}
        defs_by_id = {el.attrib["id"]: el for el in root.iter() if el.attrib.get("id")}
        all_txt = " ".join(extract_svg_element_text(el) for el in root.iter() if _ltag(el.tag) == "text")
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", all_txt))
        plt.rcParams.update({
            "pdf.fonttype": 42, "ps.fonttype": 42, "font.family": "sans-serif",
            "axes.unicode_minus": False, "mathtext.default": "regular",
            "font.sans-serif": _select_mpl_font_stack("Arial", has_cjk=has_cjk),
        })

        nat_w, nat_h = _svg_dimensions_mm(svg_path, None)
        ew = float(w_mm) if (w_mm is not None and w_mm > 10.0) else nat_w
        eh = float(h_mm) if (h_mm is not None and h_mm > 10.0) else nat_h
        fig = plt.figure(figsize=(ew / MM_PER_INCH, eh / MM_PER_INCH), dpi=dpi)
        ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
        ax.set_xlim(vx, vx + vw)
        ax.set_ylim(vy + vh, vy)
        ax.axis("off")
        fig.patch.set_facecolor("#FFFFFF")
        ax.set_facecolor("#FFFFFF")
        pt_scale = (ew * PT_PER_MM) / max(1.0, vw)

        def _is_hidden(el: ET.Element) -> bool:
            cur: Optional[ET.Element] = el
            while cur is not None:
                if _ltag(cur.tag) in _DEFS_CONTAINERS:
                    return True
                st = _resolve_el_style(cur, css)
                if st.get("display", "").lower() == "none" or st.get("visibility", "").lower() == "hidden" or _svg_num(st.get("opacity"), 1.0) <= 0.01:
                    return True
                cur = pm.get(cur)
            return False

        def _eff_style(el: ET.Element) -> dict[str, str]:
            chain: list[ET.Element] = []
            cur: Optional[ET.Element] = el
            while cur is not None:
                chain.append(cur)
                cur = pm.get(cur)
            merged: dict[str, str] = {}
            for nd in reversed(chain):
                for k, v in _resolve_el_style(nd, css).items():
                    if k != "opacity" or nd is el:
                        merged[k] = v
            return merged

        def _ls(dash_s: str) -> Any:
            ds = (dash_s or "").strip()
            if not ds or ds.lower() == "none":
                return "-"
            nums = [float(x) for x in re.findall(r"[0-9.]+", ds)]
            return (0, tuple(max(1.0, n) for n in nums[:4])) if len(nums) >= 2 else "--"

        def _split_subpaths(d_str: str) -> list[tuple[list[tuple[float, float]], bool]]:
            """Parse SVG path into distinct subpaths, sampling Q/C/S/T/A curves cleanly without crashing."""
            toks = re.findall(r"[MmLlHhVvCcQqSsTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d_str or "")
            subpaths: list[tuple[list[tuple[float, float]], bool]] = []
            pts: list[tuple[float, float]] = []
            cx, cy, sx0, sy0 = 0.0, 0.0, 0.0, 0.0
            last_ctrl: Optional[tuple[float, float]] = None
            last_cmd = ""
            cmd = ""
            i = 0
            def _nf() -> float:
                nonlocal i
                if i >= len(toks) or toks[i].isalpha():
                    raise ValueError("missing numeric operand")
                v = float(toks[i]); i += 1; return v
            def _nf_flag() -> int:
                nonlocal i
                if i >= len(toks) or toks[i].isalpha():
                    raise ValueError("missing arc flag")
                tok = toks[i]
                if tok[0] in ("0", "1"):
                    if len(tok) > 1:
                        toks[i] = tok[1:]
                        return int(tok[0])
                    i += 1
                    return int(tok[0])
                return 1 if _nf() else 0
            while i < len(toks):
                if toks[i].isalpha():
                    cmd = toks[i]; i += 1
                    if cmd in ("Z", "z"):
                        if pts:
                            subpaths.append((pts, True))
                            pts = []
                        cx, cy = sx0, sy0
                        last_ctrl = None
                        last_cmd = cmd
                    continue
                if cmd in ("M", "m") and i + 1 < len(toks):
                    if pts:
                        subpaths.append((pts, False))
                    x, y = _nf(), _nf()
                    if cmd == "m": x += cx; y += cy
                    cx, cy, sx0, sy0 = x, y, x, y
                    pts = [(cx, cy)]
                    last_ctrl = None; last_cmd = cmd
                    cmd = "L" if cmd == "M" else "l"
                elif cmd in ("L", "l") and i + 1 < len(toks):
                    x, y = _nf(), _nf()
                    if cmd == "l": x += cx; y += cy
                    cx, cy = x, y; pts.append((cx, cy)); last_ctrl = None; last_cmd = cmd
                elif cmd in ("H", "h") and i < len(toks):
                    x = _nf(); cx = (cx + x) if cmd == "h" else x; pts.append((cx, cy)); last_ctrl = None; last_cmd = cmd
                elif cmd in ("V", "v") and i < len(toks):
                    y = _nf(); cy = (cy + y) if cmd == "v" else y; pts.append((cx, cy)); last_ctrl = None; last_cmd = cmd
                elif cmd in ("Q", "q") and i + 3 < len(toks):
                    x1, y1, x2, y2 = _nf(), _nf(), _nf(), _nf()
                    if cmd == "q": x1 += cx; y1 += cy; x2 += cx; y2 += cy
                    x0, y0 = cx, cy
                    for stp in range(1, 7):
                        t = stp / 6.0; mt = 1.0 - t
                        pts.append((mt*mt*x0 + 2*mt*t*x1 + t*t*x2, mt*mt*y0 + 2*mt*t*y1 + t*t*y2))
                    last_ctrl = (x1, y1); last_cmd = cmd; cx, cy = x2, y2
                elif cmd in ("T", "t") and i + 1 < len(toks):
                    x2, y2 = _nf(), _nf()
                    if cmd == "t": x2 += cx; y2 += cy
                    x1, y1 = (2*cx - last_ctrl[0], 2*cy - last_ctrl[1]) if (last_ctrl and last_cmd in ("Q", "q", "T", "t")) else (cx, cy)
                    x0, y0 = cx, cy
                    for stp in range(1, 7):
                        t = stp / 6.0; mt = 1.0 - t
                        pts.append((mt*mt*x0 + 2*mt*t*x1 + t*t*x2, mt*mt*y0 + 2*mt*t*y1 + t*t*y2))
                    last_ctrl = (x1, y1); last_cmd = cmd; cx, cy = x2, y2
                elif cmd in ("C", "c") and i + 5 < len(toks):
                    x1, y1, x2, y2, x3, y3 = _nf(), _nf(), _nf(), _nf(), _nf(), _nf()
                    if cmd == "c": x1 += cx; y1 += cy; x2 += cx; y2 += cy; x3 += cx; y3 += cy
                    x0, y0 = cx, cy
                    for stp in range(1, 7):
                        t = stp / 6.0; mt = 1.0 - t
                        pts.append((mt**3*x0 + 3*mt*mt*t*x1 + 3*mt*t*t*x2 + t**3*x3, mt**3*y0 + 3*mt*mt*t*y1 + 3*mt*t*t*y2 + t**3*y3))
                    last_ctrl = (x2, y2); last_cmd = cmd; cx, cy = x3, y3
                elif cmd in ("S", "s") and i + 3 < len(toks):
                    x2, y2, x3, y3 = _nf(), _nf(), _nf(), _nf()
                    if cmd == "s": x2 += cx; y2 += cy; x3 += cx; y3 += cy
                    x1, y1 = (2*cx - last_ctrl[0], 2*cy - last_ctrl[1]) if (last_ctrl and last_cmd in ("C", "c", "S", "s")) else (cx, cy)
                    x0, y0 = cx, cy
                    for stp in range(1, 7):
                        t = stp / 6.0; mt = 1.0 - t
                        pts.append((mt**3*x0 + 3*mt*mt*t*x1 + 3*mt*t*t*x2 + t**3*x3, mt**3*y0 + 3*mt*mt*t*y1 + 3*mt*t*t*y2 + t**3*y3))
                    last_ctrl = (x2, y2); last_cmd = cmd; cx, cy = x3, y3
                elif cmd in ("A", "a") and i + 4 < len(toks):
                    try:
                        rx_a, ry_a, rot_a = _nf(), _nf(), _nf()
                        la_a, sw_a = _nf_flag(), _nf_flag()
                        ex, ey = _nf(), _nf()
                    except ValueError:
                        break
                    if cmd == "a":
                        ex += cx
                        ey += cy
                    rx_a, ry_a = abs(rx_a), abs(ry_a)
                    if rx_a < 1e-9 or ry_a < 1e-9 or (abs(cx - ex) < 1e-9 and abs(cy - ey) < 1e-9):
                        pts.append((ex, ey))
                    else:
                        # W3C SVG 1.1 F.6.5 endpoint-to-center elliptical arc sampling
                        phi = math.radians(rot_a % 360.0)
                        cphi, sphi = math.cos(phi), math.sin(phi)
                        dx2, dy2 = (cx - ex) * 0.5, (cy - ey) * 0.5
                        x1p = cphi * dx2 + sphi * dy2
                        y1p = -sphi * dx2 + cphi * dy2
                        lam = (x1p * x1p) / (rx_a * rx_a) + (y1p * y1p) / (ry_a * ry_a)
                        if lam > 1.0:
                            s_lam = math.sqrt(lam)
                            rx_a *= s_lam
                            ry_a *= s_lam
                        rx2, ry2 = rx_a * rx_a, ry_a * ry_a
                        x1p2, y1p2 = x1p * x1p, y1p * y1p
                        den = rx2 * y1p2 + ry2 * x1p2
                        num = max(0.0, rx2 * ry2 - den)
                        fac = math.sqrt(num / den) if den > 1e-12 else 0.0
                        if (1 if la_a else 0) == (1 if sw_a else 0):
                            fac = -fac
                        cxp = fac * (rx_a * y1p / ry_a)
                        cyp = fac * (-ry_a * x1p / rx_a)
                        cx_c = cphi * cxp - sphi * cyp + (cx + ex) * 0.5
                        cy_c = sphi * cxp + cphi * cyp + (cy + ey) * 0.5
                        ux1, uy1 = (x1p - cxp) / rx_a, (y1p - cyp) / ry_a
                        ux2, uy2 = (-x1p - cxp) / rx_a, (-y1p - cyp) / ry_a
                        def _vec_ang(ax0: float, ay0: float, bx0: float, by0: float) -> float:
                            dot = ax0 * bx0 + ay0 * by0
                            mag = max(1e-12, math.hypot(ax0, ay0) * math.hypot(bx0, by0))
                            ang = math.acos(max(-1.0, min(1.0, dot / mag)))
                            return -ang if (ax0 * by0 - ay0 * bx0) < 0.0 else ang
                        th1 = _vec_ang(1.0, 0.0, ux1, uy1)
                        dth = _vec_ang(ux1, uy1, ux2, uy2)
                        if not sw_a and dth > 0.0:
                            dth -= 2.0 * math.pi
                        elif sw_a and dth < 0.0:
                            dth += 2.0 * math.pi
                        n_stp = max(8, min(36, int(math.ceil(abs(dth) / (math.pi / 12.0)))))
                        for k_stp in range(1, n_stp + 1):
                            th = th1 + dth * (k_stp / n_stp)
                            cth, sth = math.cos(th), math.sin(th)
                            px_a = cphi * (rx_a * cth) - sphi * (ry_a * sth) + cx_c
                            py_a = sphi * (rx_a * cth) + cphi * (ry_a * sth) + cy_c
                            pts.append((px_a, py_a))
                    cx, cy = ex, ey; last_ctrl = None; last_cmd = cmd
                else:
                    i += 1
            if pts:
                subpaths.append((pts, False))
            return subpaths

        def _rgba_or_none(col: Optional[str], alpha_v: float) -> Any:
            if not col or alpha_v <= 0.001:
                return "none"
            try:
                return to_rgba(col, max(0.0, min(1.0, alpha_v)))
            except Exception:
                return col

        def _mpl_parse_unit(val_s: Optional[str], ref_fs: float, dflt: float) -> float:
            s = (val_s or "").strip().lower()
            if not s:
                return dflt
            if s.endswith("%"):
                return (_svg_num(s[:-1], dflt) / 100.0) * ref_fs
            if s.endswith("em"):
                return _svg_num(s[:-2], 0.0) * ref_fs
            if s.endswith("pt"):
                return _svg_num(s[:-2], dflt) * (4.0 / 3.0)
            return _svg_num(s, dflt)

        _UNI_SUB_REV = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₓ", "0123456789+-=()x")
        _UNI_SUP_REV = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ", "0123456789+-=()n")
        _UNI_SUB_RE = re.compile(r"[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₓ]+")
        _UNI_SUP_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ]+")

        def _uni_scripts_to_mpl(txt_s: str) -> str:
            if not txt_s or "$" in txt_s:
                return txt_s
            out_s = _UNI_SUB_RE.sub(lambda m: f"$\\mathregular{{_{{{m.group(0).translate(_UNI_SUB_REV)}}}}}$", txt_s)
            out_s = _UNI_SUP_RE.sub(lambda m: f"$\\mathregular{{^{{{m.group(0).translate(_UNI_SUP_REV)}}}}}$", out_s)
            return out_s

        def _svg_inline_to_mpl(node: ET.Element, parent_fs_u: float) -> str:
            """Format explicit inline sub/sup <tspan dy> and Unicode sub/sup into Matplotlib mathtext (preserving spaces)."""
            kids = [ch for ch in list(node) if _ltag(ch.tag) == "tspan" and "x" not in ch.attrib and "y" not in ch.attrib]
            if not kids:
                return _uni_scripts_to_mpl(extract_svg_element_text(node).replace("\u200b", ""))
            parts: list[str] = []
            if node.text:
                parts.append(_uni_scripts_to_mpl(re.sub(r"[\r\n\t ]+", " ", node.text.replace("\u200b", ""))))
            cum_dy = 0.0
            for ch in list(node):
                if _ltag(ch.tag) != "tspan":
                    continue
                ct = re.sub(r"[\r\n\t ]+", " ", "".join(ch.itertext()).replace("\u200b", ""))
                dy_v = _mpl_parse_unit(ch.attrib.get("dy"), parent_fs_u, 0.0) if "dy" in ch.attrib else 0.0
                cum_dy += dy_v
                ts_fs = _mpl_parse_unit(ch.attrib.get("font-size"), parent_fs_u, parent_fs_u) if "font-size" in ch.attrib else parent_fs_u
                bshift = (ch.attrib.get("baseline-shift") or "").strip().lower()
                is_small = ts_fs < parent_fs_u * 0.92
                is_sub = (is_small and cum_dy > 0.35) or bshift == "sub"
                is_sup = (is_small and cum_dy < -0.35) or bshift == "super"
                ct_core = ct.strip()
                if (is_sub or is_sup) and ct_core and "$" not in ct_core:
                    safe = ct_core.replace("\u2212", "-")
                    if re.match(r"^[A-Za-z0-9.+\-*(),/\s%δ]+$", safe):
                        lead_sp = " " if ct.startswith(" ") else ""
                        trail_sp = " " if ct.endswith(" ") else ""
                        mt_seg = safe.replace("%", r"\%").replace("δ", r"\delta ")
                        op_s = "_" if is_sub else "^"
                        parts.append(f"{lead_sp}$\\mathregular{{{op_s}{{{mt_seg}}}}}${trail_sp}")
                    else:
                        parts.append(_uni_scripts_to_mpl(ct))
                else:
                    parts.append(_uni_scripts_to_mpl(ct))
                if ch.tail:
                    parts.append(_uni_scripts_to_mpl(re.sub(r"[\r\n\t ]+", " ", ch.tail.replace("\u200b", ""))))
            return "".join(parts)

        def _draw_geom(tg: str, el: ET.Element, st: dict[str, str], m: list[float], zv: float) -> None:
            ms = max(0.2, math.hypot(m[0], m[1]) or 1.0)
            default_fill = "#000000" if tg in ("text", "rect", "circle", "ellipse", "polygon", "path") and "fill" not in st else "none"
            fc = _parse_svg_color_safe(st.get("fill", default_fill), None)
            ec = _parse_svg_color_safe(st.get("stroke", "none"), None)
            lw = max(0.35, _svg_num(st.get("stroke-width"), 1.0) * ms * pt_scale) if ec else 0.0
            base_op = max(0.0, min(1.0, _svg_num(st.get("opacity"), 1.0)))
            f_op = base_op * max(0.0, min(1.0, _svg_num(st.get("fill-opacity"), 1.0)))
            s_op = base_op * max(0.0, min(1.0, _svg_num(st.get("stroke-opacity"), 1.0)))
            fcol = _rgba_or_none(fc, f_op)
            ecol = _rgba_or_none(ec, s_op)
            ls = _ls(st.get("stroke-dasharray", ""))
            if tg == "rect":
                x, y, w, h = _svg_num(el.attrib.get("x")), _svg_num(el.attrib.get("y")), _svg_num(el.attrib.get("width")), _svg_num(el.attrib.get("height"))
                if w <= 0 or h <= 0:
                    return
                p0, p1 = _pt(m, x, y), _pt(m, x + w, y + h)
                rx = _svg_num(el.attrib.get("rx")) * ms
                x0, y0, rw, rh = min(p0[0], p1[0]), min(p0[1], p1[1]), abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
                rx_eff = min(rx, rw * 0.495, rh * 0.495)
                if rx_eff >= 1.5:
                    patch = FancyBboxPatch((x0, y0), rw, rh, boxstyle=f"round,pad=0,rounding_size={rx_eff}",
                                           facecolor=fcol, edgecolor=ecol, linewidth=lw, linestyle=ls, zorder=zv)
                else:
                    patch = Rectangle((x0, y0), rw, rh, facecolor=fcol, edgecolor=ecol, linewidth=lw, linestyle=ls, zorder=zv)
                ax.add_patch(patch)
            elif tg == "circle":
                cx, cy = _pt(m, _svg_num(el.attrib.get("cx")), _svg_num(el.attrib.get("cy")))
                r = _svg_num(el.attrib.get("r")) * ms
                if r > 0:
                    ax.add_patch(Circle((cx, cy), r, facecolor=fcol, edgecolor=ecol, linewidth=lw, linestyle=ls, zorder=zv))
            elif tg == "ellipse":
                cx, cy = _pt(m, _svg_num(el.attrib.get("cx")), _svg_num(el.attrib.get("cy")))
                rx, ry = _svg_num(el.attrib.get("rx")) * ms, _svg_num(el.attrib.get("ry")) * ms
                if rx > 0 and ry > 0:
                    ax.add_patch(Ellipse((cx, cy), 2 * rx, 2 * ry, facecolor=fcol, edgecolor=ecol, linewidth=lw, linestyle=ls, zorder=zv))
            elif tg == "polygon":
                pts = [_pt(m, px, py) for px, py in _parse_polyline_points(el.attrib.get("points", ""))]
                if len(pts) >= 3:
                    ax.add_patch(Polygon(pts, closed=True, facecolor=fcol, edgecolor=ecol, linewidth=lw, linestyle=ls, zorder=zv))
            elif tg == "line":
                a, b = _pt(m, _svg_num(el.attrib.get("x1")), _svg_num(el.attrib.get("y1"))), _pt(m, _svg_num(el.attrib.get("x2")), _svg_num(el.attrib.get("y2")))
                if ecol != "none":
                    ax.plot([a[0], b[0]], [a[1], b[1]], color=ecol, linewidth=lw, linestyle=ls, solid_capstyle="round", zorder=zv)
            elif tg == "polyline":
                pts = [_pt(m, px, py) for px, py in _parse_polyline_points(el.attrib.get("points", ""))]
                if len(pts) >= 2 and ecol != "none":
                    ax.plot([q[0] for q in pts], [q[1] for q in pts], color=ecol, linewidth=lw, linestyle=ls, zorder=zv)
            elif tg == "path":
                d_str = el.attrib.get("d", "")
                sps = _split_subpaths(d_str)
                if fcol != "none":
                    polys: list[list[tuple[float, float]]] = []
                    open_lines: list[list[tuple[float, float]]] = []
                    for sp_pts, is_closed in sps:
                        t_pts = [_pt(m, px, py) for px, py in sp_pts]
                        if len(t_pts) >= 3 or (is_closed and len(t_pts) >= 2):
                            polys.append(t_pts)
                        elif len(t_pts) == 2 and ecol != "none":
                            open_lines.append(t_pts)
                    if polys:
                        # Normalize evenodd compound hole winding by containment depth for Agg/PDF nonzero rendering
                        fr_v = (el.attrib.get("fill-rule") or st.get("fill-rule") or "").strip().lower()
                        if fr_v == "evenodd" and len(polys) >= 2:
                            def _signed_area(p_list: list[tuple[float, float]]) -> float:
                                a_s = 0.0
                                for k_i in range(len(p_list)):
                                    x_a, y_a = p_list[k_i]
                                    x_b, y_b = p_list[(k_i + 1) % len(p_list)]
                                    a_s += x_a * y_b - x_b * y_a
                                return 0.5 * a_s
                            def _pt_in_poly(pt_t: tuple[float, float], poly_t: list[tuple[float, float]]) -> bool:
                                px_t, py_t = pt_t
                                ins = False
                                n_t = len(poly_t)
                                for k_i in range(n_t):
                                    x1_t, y1_t = poly_t[k_i]
                                    x2_t, y2_t = poly_t[(k_i + 1) % n_t]
                                    if (y1_t > py_t) != (y2_t > py_t):
                                        if px_t < x1_t + (py_t - y1_t) * (x2_t - x1_t) / (y2_t - y1_t):
                                            ins = not ins
                                return ins
                            areas = [_signed_area(p_i) for p_i in polys]
                            for k_p, hp in enumerate(polys):
                                depth = 0
                                for k_o, op in enumerate(polys):
                                    if k_o != k_p and abs(areas[k_o]) > abs(areas[k_p]) + 1e-6 and _pt_in_poly(hp[0], op):
                                        depth += 1
                                want_pos = (depth % 2 == 0)
                                if abs(areas[k_p]) > 1e-9 and ((areas[k_p] > 0.0) != want_pos):
                                    polys[k_p] = list(reversed(hp))
                        verts: list[tuple[float, float]] = []
                        codes: list[int] = []
                        for t_pts in polys:
                            verts.append(t_pts[0])
                            codes.append(MplPath.MOVETO)
                            for qp in t_pts[1:]:
                                verts.append(qp)
                                codes.append(MplPath.LINETO)
                            verts.append(t_pts[0])
                            codes.append(MplPath.CLOSEPOLY)
                        ax.add_patch(PathPatch(
                            MplPath(verts, codes),
                            facecolor=fcol, edgecolor=ecol, linewidth=lw, linestyle=ls, zorder=zv,
                        ))
                    for t_pts in open_lines:
                        ax.plot([q[0] for q in t_pts], [q[1] for q in t_pts], color=ecol, linewidth=lw, linestyle=ls, solid_capstyle="round", zorder=zv)
                elif ecol != "none":
                    for sp_pts, is_closed in sps:
                        t_pts = [_pt(m, px, py) for px, py in sp_pts]
                        if len(t_pts) >= 2:
                            if is_closed and (abs(t_pts[0][0] - t_pts[-1][0]) > 1e-4 or abs(t_pts[0][1] - t_pts[-1][1]) > 1e-4):
                                t_pts.append(t_pts[0])
                            ax.plot([q[0] for q in t_pts], [q[1] for q in t_pts], color=ecol, linewidth=lw, linestyle=ls, solid_capstyle="round", zorder=zv)

        z = 1.0
        for el in root.iter():
            tg = _ltag(el.tag)
            if tg not in ("rect", "circle", "ellipse", "polygon", "polyline", "line", "path", "text", "use"):
                continue
            if _is_hidden(el):
                continue
            st = _eff_style(el)
            m = _ctm(el, pm)
            ms = max(0.2, math.hypot(m[0], m[1]) or 1.0)
            z += 0.01

            try:
                if tg == "use":
                    href = (el.attrib.get("href") or el.attrib.get("{http://www.w3.org/1999/xlink}href") or "").lstrip("#")
                    ref_el = defs_by_id.get(href)
                    if ref_el is not None:
                        ux, uy = _svg_num(el.attrib.get("x")), _svg_num(el.attrib.get("y"))
                        um = [m[0], m[1], m[2], m[3], m[4] + m[0]*ux + m[2]*uy, m[5] + m[1]*ux + m[3]*uy]
                        rst = {**_resolve_el_style(ref_el, css), **st}
                        _draw_geom(_ltag(ref_el.tag), ref_el, rst, um, z)
                elif tg == "text":
                    fs_s = (st.get("font-size") or "").strip()
                    font_sh = (st.get("font") or "").strip()
                    if not fs_s and font_sh:
                        m_fsh = re.search(r"((?:\d+(?:\.\d+)?|\.\d+))\s*(px|pt)\b", font_sh, re.I)
                        if m_fsh:
                            fs_s = f"{m_fsh.group(1)}{m_fsh.group(2)}"
                    fs_u = _svg_num(fs_s, 8.0) * ((4.0 / 3.0) if fs_s.lower().endswith("pt") else 1.0)
                    fs = max(4.5, min(28.0, fs_u * ms * pt_scale))
                    anc = (el.attrib.get("text-anchor") or st.get("text-anchor") or "start").lower()
                    ha = "center" if anc == "middle" else ("right" if anc == "end" else "left")
                    fw_raw = str(st.get("font-weight", "")).lower()
                    fw = "bold" if (fw_raw in ("bold", "600", "700", "800") or bool(re.search(r"\b(?:bold|[6789]00)\b", font_sh, re.I))) else "normal"
                    rot = -math.degrees(math.atan2(m[1], m[0]))
                    fc_t = _parse_svg_color_safe(st.get("fill", "#0F172A"), "#0F172A")
                    base_x, base_y = _svg_num(el.attrib.get("x")), _svg_num(el.attrib.get("y"))
                    tspans = [ch for ch in list(el) if _ltag(ch.tag) == "tspan" and ("x" in ch.attrib or "y" in ch.attrib or "dy" in ch.attrib)]
                    if tspans and not (el.text or "").strip() and any("x" in ts.attrib or "y" in ts.attrib for ts in tspans):
                        cur_x, cur_y = base_x, base_y
                        for ts in tspans:
                            st_ts = _resolve_el_style(ts, css)
                            fs_ts_s = (st_ts.get("font-size") or "").strip()
                            fs_ts_sl = fs_ts_s.lower()
                            if not fs_ts_s:
                                fs_ts_u = fs_u
                            elif fs_ts_sl.endswith("%"):
                                fs_ts_u = (_svg_num(fs_ts_sl[:-1], 100.0) / 100.0) * fs_u
                            elif fs_ts_sl.endswith("em"):
                                fs_ts_u = _svg_num(fs_ts_sl[:-2], 1.0) * fs_u
                            elif fs_ts_sl.endswith("pt"):
                                fs_ts_u = _svg_num(fs_ts_sl[:-2], fs_u) * (4.0 / 3.0)
                            else:
                                fs_ts_u = _svg_num(fs_ts_s, fs_u)
                            fs_ts = max(4.5, min(28.0, fs_ts_u * ms * pt_scale))
                            fw_ts_raw = str(st_ts.get("font-weight", "")).lower()
                            fw_ts = ("bold" if fw_ts_raw in ("bold", "600", "700", "800") else "normal") if fw_ts_raw else fw
                            fc_ts = _parse_svg_color_safe(st_ts.get("fill", ""), fc_t) if st_ts.get("fill") else fc_t
                            if "x" in ts.attrib: cur_x = _svg_num(ts.attrib.get("x"), cur_x)
                            if "y" in ts.attrib: cur_y = _svg_num(ts.attrib.get("y"), cur_y)
                            if "dy" in ts.attrib:
                                dy_s = str(ts.attrib.get("dy") or "0").strip()
                                cur_y += (_svg_num(dy_s[:-2]) * fs_ts_u) if dy_s.endswith("em") else _svg_num(dy_s)
                            t_ln = _svg_inline_to_mpl(ts, fs_ts_u).strip()
                            if t_ln:
                                tx, ty = _pt(m, cur_x, cur_y)
                                ax.text(tx, ty, t_ln, ha=ha, va="baseline", fontsize=fs_ts, fontweight=fw_ts, color=fc_ts, rotation=rot, rotation_mode="anchor", zorder=z + 20.0)
                    else:
                        txt = _svg_inline_to_mpl(el, fs_u).strip()
                        if txt:
                            tx, ty = _pt(m, base_x, base_y)
                            ax.text(tx, ty, txt, ha=ha, va="baseline", fontsize=fs, fontweight=fw, color=fc_t, rotation=rot, rotation_mode="anchor", zorder=z + 20.0)
                else:
                    _draw_geom(tg, el, st, m, z)
            except Exception:
                continue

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


def _pdf_esc(s: str) -> str:
    clean = "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in s)
    return clean.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _export_fallback_pdf(
    svg_path: Path,
    pdf_path: Path,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
) -> bool:
    """Pure-Python stdlib degraded PDF 1.4 writer parsing rectangles and selectable text directly from SVG."""
    from .svgin import _DEFS_CONTAINERS, _ltag, extract_svg_element_text

    root = ET.parse(svg_path).getroot()
    pm = {c: pr for pr in root.iter() for c in pr}
    def _in_defs(el: ET.Element) -> bool:
        cur: Optional[ET.Element] = el
        while cur is not None:
            if _ltag(cur.tag) in _DEFS_CONTAINERS:
                return True
            cur = pm.get(cur)
        return False

    vx, vy, vw, vh = _svg_viewbox(root)
    nat_w, nat_h = _svg_dimensions_mm(svg_path, None)
    ew = float(w_mm) if (w_mm is not None and w_mm > 10.0) else nat_w
    eh = float(h_mm) if (h_mm is not None and h_mm > 10.0) else nat_h
    out_w, out_h = ew * PT_PER_MM, eh * PT_PER_MM
    sx, sy = out_w / max(1.0, vw), out_h / max(1.0, vh)
    cmds: list[str] = ["q", f"{sx:.6f} 0 0 {sy:.6f} 0 0 cm", "1 1 1 rg", f"0 0 {vw:.2f} {vh:.2f} re f"]
    for el in root.iter():
        if _in_defs(el):
            continue
        tg = _ltag(el.tag)
        if tg == "rect":
            rw0, rh0 = _svg_num(el.attrib.get("width")), _svg_num(el.attrib.get("height"))
            if rw0 > 0 and rh0 > 0:
                m = _ctm(el, pm)
                p0 = _pt(m, _svg_num(el.attrib.get("x")), _svg_num(el.attrib.get("y")))
                p1 = _pt(m, _svg_num(el.attrib.get("x")) + rw0, _svg_num(el.attrib.get("y")) + rh0)
                x, y, w, h = min(p0[0], p1[0]) - vx, min(p0[1], p1[1]) - vy, abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
                sr, sg, sb = _hex_to_rgb(el.attrib.get("stroke", ""), (71, 85, 105))
                cmds.append(f"{sr/255:.3f} {sg/255:.3f} {sb/255:.3f} RG 0.9 w {x:.2f} {vh - (y + h):.2f} {w:.2f} {h:.2f} re S")
        elif tg == "text":
            txt = extract_svg_element_text(el)
            if txt:
                m = _ctm(el, pm)
                t_pos = next((c for c in list(el) if _ltag(c.tag) == "tspan" and ("x" in c.attrib or "y" in c.attrib)), el) if ("x" not in el.attrib and "y" not in el.attrib) else el
                px, py = _pt(m, _svg_num(t_pos.attrib.get("x")), _svg_num(t_pos.attrib.get("y")))
                x, y = px - vx, py - vy
                fs = max(6.0, min(16.0, _svg_num(el.attrib.get("font-size"), 8.0)))
                cmds.append(f"0.06 0.09 0.16 rg BT /F1 {fs:.1f} Tf {max(2.0, x):.2f} {max(2.0, vh - y):.2f} Td ({_pdf_esc(txt[:120])}) Tj ET")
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
    svg_path: Path,
    png_path: Path,
    dpi: int = 300,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
) -> bool:
    """Pure-Python stdlib degraded PNG writer drawing SVG rects and 5x7 bitmap labels."""
    from .svgin import _DEFS_CONTAINERS, _ltag, extract_svg_element_text

    root = ET.parse(svg_path).getroot()
    pm = {c: pr for pr in root.iter() for c in pr}
    def _in_defs_p(el: ET.Element) -> bool:
        cur: Optional[ET.Element] = el
        while cur is not None:
            if _ltag(cur.tag) in _DEFS_CONTAINERS:
                return True
            cur = pm.get(cur)
        return False
    vx, vy, vw, vh = _svg_viewbox(root)
    nat_w, nat_h = _svg_dimensions_mm(svg_path, None)
    ew = float(w_mm) if (w_mm is not None and w_mm > 10.0) else nat_w
    eh = float(h_mm) if (h_mm is not None and h_mm > 10.0) else nat_h
    w = max(64, int(round((ew / MM_PER_INCH) * dpi)))
    h = max(64, int(round((eh / MM_PER_INCH) * dpi)))
    sx, sy = w / max(1.0, vw), h / max(1.0, vh)
    buf, stride = bytearray([255] * (w * h * 3)), w * 3

    def fill_rect(x1: int, y1: int, x2: int, y2: int, col: tuple[int, int, int]) -> None:
        x1, x2, y1, y2 = max(0, x1), min(w, x2), max(0, y1), min(h, y2)
        if x1 >= x2 or y1 >= y2:
            return
        rb = bytes(col) * (x2 - x1)
        for yy in range(y1, y2):
            off = yy * stride + x1 * 3
            buf[off : off + len(rb)] = rb

    def stroke_rect(x1: int, y1: int, x2: int, y2: int, col: tuple[int, int, int], t: int = 2) -> None:
        fill_rect(x1, y1, x2, y1 + t, col)
        fill_rect(x1, y2 - t, x2, y2, col)
        fill_rect(x1, y1, x1 + t, y2, col)
        fill_rect(x2 - t, y1, x2, y2, col)

    def draw_text(text: str, tx: int, ty: int, col: tuple[int, int, int] = (15, 23, 42)) -> None:
        s = (text.upper().strip() or "LABEL")[:32]
        sc = max(1, min(3, int(round(sx * 0.7))))
        cw = 6 * sc
        for ch in s:
            for ri, bits in enumerate(_FONT_5X7.get(ch, _FONT_5X7["-"])):
                for ci in range(5):
                    if bits & (1 << (4 - ci)):
                        fill_rect(tx + ci * sc, ty + ri * sc, tx + (ci + 1) * sc, ty + (ri + 1) * sc, col)
            tx += cw

    for el in root.iter():
        if _in_defs_p(el):
            continue
        tg = _ltag(el.tag)
        if tg == "rect" and el.attrib.get("id") != "canvas-bg":
            rw0, rh0 = _svg_num(el.attrib.get("width")), _svg_num(el.attrib.get("height"))
            if rw0 <= 0 or rh0 <= 0:
                continue
            m = _ctm(el, pm)
            p0 = _pt(m, _svg_num(el.attrib.get("x")), _svg_num(el.attrib.get("y")))
            p1 = _pt(m, _svg_num(el.attrib.get("x")) + rw0, _svg_num(el.attrib.get("y")) + rh0)
            x1, y1 = int((min(p0[0], p1[0]) - vx) * sx), int((min(p0[1], p1[1]) - vy) * sy)
            x2, y2 = int((max(p0[0], p1[0]) - vx) * sx), int((max(p0[1], p1[1]) - vy) * sy)
            if x2 - x1 > 4 and y2 - y1 > 4:
                f_raw = (el.attrib.get("fill") or "").strip().lower()
                s_raw = (el.attrib.get("stroke") or "").strip().lower()
                if f_raw not in ("none", "transparent"):
                    fill_rect(x1, y1, x2, y2, _hex_to_rgb(el.attrib.get("fill", ""), (241, 245, 249)))
                if s_raw not in ("", "none", "transparent"):
                    stroke_rect(x1, y1, x2, y2, _hex_to_rgb(el.attrib.get("stroke", ""), (51, 65, 85)), t=max(2, int(sx)))
        elif tg == "text":
            txt = extract_svg_element_text(el)
            if txt:
                m = _ctm(el, pm)
                t_pos = next((c for c in list(el) if _ltag(c.tag) == "tspan" and ("x" in c.attrib or "y" in c.attrib)), el) if ("x" not in el.attrib and "y" not in el.attrib) else el
                px, py = _pt(m, _svg_num(t_pos.attrib.get("x")), _svg_num(t_pos.attrib.get("y")))
                draw_text(txt, int((px - vx) * sx), int((py - vy) * sy))
    png_path.parent.mkdir(parents=True, exist_ok=True)
    png_path.write_bytes(encode_rgb_png(w, h, bytes(buf), dpi=dpi))
    return True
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
    layout: Optional[Any] = None,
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

    _svg_has_complex = False
    try:
        _svg_low = svg_path.read_text(encoding="utf-8-sig", errors="replace").lower()
        _svg_has_complex = any(tok in _svg_low for tok in ("<marker", "<pattern", "<mask", "<filter"))
    except Exception:
        pass
    if (
        _svg_has_complex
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
            elif d_ok and _validate_pdf(need_d, require_embedded=False) and ("matplotlib" in disabled):
                attempts_pdf.append(f"pymupdf({ver}):ok_no_embed_fallback")
                pdf_done = ExportItem("pdf", need_d, True, "pymupdf", ver, False, "", list(attempts_pdf))
            else:
                attempts_pdf.append(f"pymupdf:{err or 'pdf_font_or_text_check_failed'}")
                if need_d.is_file():
                    need_d.unlink()

    if "matplotlib" not in disabled:
        mpl_targets: dict[str, Path] = {}
        if png_target and not png_done:
            mpl_targets["png"] = png_target
        if pdf_target and not pdf_done:
            mpl_targets["pdf"] = pdf_target
        if mpl_targets:
            res_map, ver, err = _export_matplotlib(svg_path, mpl_targets, dpi, w_mm=w_mm, h_mm=h_mm)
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

    if "fallback" not in disabled:
        if png_target and not png_done:
            try:
                _export_fallback_png(svg_path, png_target, dpi=dpi, w_mm=w_mm, h_mm=h_mm)
                attempts_png.append("fallback(stdlib):ok_degraded")
                png_done = ExportItem("png", png_target, True, "fallback", "stdlib", True, "", list(attempts_png))
            except Exception as exc:
                attempts_png.append(f"fallback:{exc}")
        if pdf_target and not pdf_done:
            try:
                _export_fallback_pdf(svg_path, pdf_target, w_mm=w_mm, h_mm=h_mm)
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
        if ef_done is None and "matplotlib" not in disabled:
            res_ef, ver_ef, err_ef = _export_matplotlib(svg_path, {ef: ef_path}, dpi, w_mm=w_mm, h_mm=h_mm)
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
            if ar.width != tw and ar.width > 0: ar = ar.resize((tw, max(1, int(round(ar.height*tw/ar.width)))), Image.LANCZOS)
            th = max(br.height, ar.height)
            if br.height < th:
                pb = Image.new("RGB", (tw, th), (255, 255, 255)); pb.paste(br, (0, 0)); br = pb
            if ar.height < th:
                pa = Image.new("RGB", (tw, th), (255, 255, 255)); pa.paste(ar, (0, 0)); ar = pa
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

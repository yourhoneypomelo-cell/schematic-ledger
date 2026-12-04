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
    """Normalize unitless legacy CSS lengths inside <style> blocks for Chromium rendering ONLY.

    Legacy CorelDRAW / Inkscape 0.48 exports write unitless CSS declarations such as
    `.fnt0 {font-size:8.4667}` or `.fnt6 {font-size:-3.6538}` inside `<style>`. Modern CSS
    parsers drop unitless `font-size` and fall back to 16px, blowing up labels 2-3x. This
    helper fixes ONLY the transient HTML render wrapper and NEVER touches saved SVG bytes.
    """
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

    svg_raw = svg_path.read_text(encoding="utf-8")
    svg_body = re.sub(r"<\?xml[^>]*\?>", "", svg_raw, count=1).strip()
    svg_body = _normalize_legacy_svg_css_for_render(svg_body)
    # For third-party SVGs with numeric width/height and no viewBox (e.g. Inkscape), add viewBox in HTML wrapper only
    m_svg_open = re.search(r"<svg\b[^>]*>", svg_body, flags=re.S)
    if m_svg_open and "viewBox" not in m_svg_open.group(0) and "viewbox" not in m_svg_open.group(0).lower():
        tag_s = m_svg_open.group(0)
        mw = re.search(r'\bwidth="([0-9.]+)(?:px)?"', tag_s)
        mh = re.search(r'\bheight="([0-9.]+)(?:px)?"', tag_s)
        if mw and mh:
            vb = f' viewBox="0 0 {mw.group(1)} {mh.group(1)}"'
            svg_body = svg_body[: m_svg_open.end() - 1] + vb + svg_body[m_svg_open.end() - 1 :]
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>@page{{size:{w_in:.4f}in {h_in:.4f}in;margin:0;}}"
        f"html,body{{margin:0;padding:0;width:{vw}px;height:{vh}px;background:#fff;overflow:hidden;"
        f"font-family:Arial,'Liberation Sans',Helvetica,'DejaVu Sans',sans-serif;}}"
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
    last_err = ""
    for attempt in range(2):
        try:
            import playwright  # type: ignore
            from playwright.sync_api import sync_playwright  # type: ignore

            ver = getattr(playwright, "__version__", "unknown")
            html, vw, vh, scale, w_in, h_in = _build_svg_html_wrapper(svg_path, w_mm, h_mm, dpi)

            png_ok = False
            pdf_ok = False
            with sync_playwright() as p:
                browser = p.chromium.launch(args=list(CHROMIUM_LAUNCH_ARGS), timeout=45000)
                try:
                    page = browser.new_page(viewport={"width": vw, "height": vh}, device_scale_factor=scale)
                    page.set_content(html, wait_until="load", timeout=45000)
                    if png_path is not None:
                        png_path.parent.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(png_path), full_page=False, timeout=45000)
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
            last_err = f"chromium_error: {exc}"
            if attempt == 0 and "timeout" in str(exc).lower():
                continue
            break
    return False, False, "", last_err


def audit_rendered_svg_dom(
    svg_path: Path,
    *,
    w_mm: Optional[float] = None,
    h_mm: Optional[float] = None,
    dpi: int = 150,
    edited_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Inspect rendered Chromium DOM text bounding boxes for collisions and canvas clipping (VE5)."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore

        nat_w, nat_h = _svg_dimensions_mm(svg_path, None)
        use_w = float(w_mm) if (w_mm and w_mm > 10.0) else nat_w
        use_h = float(h_mm) if (h_mm and h_mm > 10.0) else (use_w * (nat_h / nat_w) if nat_w > 0 else nat_h)
        html, vw, vh, _, _, _ = _build_svg_html_wrapper(svg_path, use_w, use_h, dpi)
        with sync_playwright() as p:
            browser = p.chromium.launch(args=list(CHROMIUM_LAUNCH_ARGS), timeout=30000)
            try:
                page = browser.new_page(viewport={"width": vw, "height": vh}, device_scale_factor=1)
                page.set_content(html, wait_until="load", timeout=30000)
                boxes = page.evaluate("""() => {
                    const out = [];
                    for (const el of document.querySelectorAll('svg text')) {
                        const txt = (el.textContent || '').trim();
                        if (!txt) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width < 1 || r.height < 1) continue;
                        out.push({
                            id: el.getAttribute('id') || '',
                            text: txt.slice(0, 40),
                            x1: r.left, y1: r.top, x2: r.right, y2: r.bottom,
                            w: r.width, h: r.height
                        });
                    }
                    return out;
                }""")
            finally:
                browser.close()
    except Exception as exc:
        return {"ran": False, "error": str(exc), "clipped": [], "overlaps": [], "edited_issues": []}

    ed_set = edited_ids or set()
    clipped: list[dict[str, Any]] = []
    overlaps: list[dict[str, Any]] = []
    edited_issues: list[str] = []

    for b in boxes:
        ov_px = max(0.0, -b["x1"], b["x2"] - vw, -b["y1"], b["y2"] - vh)
        if ov_px > 4.0:
            rec = {"id": b["id"], "text": b["text"], "overflow_px": round(ov_px, 1)}
            clipped.append(rec)
            if b["id"] in ed_set:
                edited_issues.append(f"edited text '{b['id']}' clips canvas by {ov_px:.1f}px")

    for i in range(len(boxes)):
        bi = boxes[i]
        ai = bi["w"] * bi["h"]
        for j in range(i + 1, len(boxes)):
            bj = boxes[j]
            ix = min(bi["x2"], bj["x2"]) - max(bi["x1"], bj["x1"])
            iy = min(bi["y2"], bj["y2"]) - max(bi["y1"], bj["y1"])
            if ix > 1.0 and iy > 1.0:
                inter = ix * iy
                min_a = min(ai, bj["w"] * bj["h"])
                if min_a > 0 and (inter / min_a) >= 0.28:
                    pair = {"a": bi["id"] or bi["text"], "b": bj["id"] or bj["text"], "frac": round(inter / min_a, 2)}
                    overlaps.append(pair)
                    if bi["id"] in ed_set or bj["id"] in ed_set:
                        edited_issues.append(f"edited text overlap: {pair['a']} vs {pair['b']} ({pair['frac']:.0%})")

    return {
        "ran": True,
        "text_count": len(boxes),
        "clipped": clipped,
        "overlaps": overlaps,
        "edited_issues": edited_issues,
    }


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
# Route 2: PyMuPDF (fitz) SVG -> PNG & PDF
# ---------------------------------------------------------------------------

def _export_pymupdf(
    svg_path: Path,
    png_path: Optional[Path],
    pdf_path: Optional[Path],
    w_mm: float,
    h_mm: float,
    dpi: int,
) -> tuple[bool, bool, str, str]:
    try:
        import fitz  # type: ignore

        ver = getattr(fitz, "VersionBind", getattr(fitz, "__doc__", "fitz"))
        ver_str = str(ver).splitlines()[0][:32]
        doc = fitz.open(str(svg_path))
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
            # Scale PDF page cleanly to exact requested w_mm x h_mm when SVG natural width differs
            src_pdf = fitz.open("pdf", pdf_bytes)
            src_w_mm = src_pdf[0].rect.width / (72.0 / MM_PER_INCH)
            if w_mm > 10.0 and h_mm > 10.0 and abs(src_w_mm - w_mm) > 2.0:
                out_pdf = fitz.open()
                w_pt = w_mm * (72.0 / MM_PER_INCH)
                h_pt = h_mm * (72.0 / MM_PER_INCH)
                new_page = out_pdf.new_page(width=w_pt, height=h_pt)
                new_page.show_pdf_page(fitz.Rect(0, 0, w_pt, h_pt), src_pdf, 0)
                out_pdf.save(str(pdf_path))
                out_pdf.close()
            else:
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

def mpl_font_stack(requested: str = "Arial") -> list[str]:
    """Return universal Arial-first sans-serif stack with CJK fallback appended strictly after DejaVu Sans (P17)."""
    req_f = (requested or "Arial").strip()
    fam_list = [
        "Arial",
        "Liberation Sans",
        "Helvetica",
        "DejaVu Sans",
        "Noto Sans CJK SC",
        "WenQuanYi Zen Hei",
        "Microsoft YaHei",
        "SimHei",
    ]
    if req_f.lower() not in ("arial", "liberation sans", "helvetica", "dejavu sans", "sans-serif"):
        fam_list = [req_f] + fam_list
    return fam_list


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
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, Polygon  # type: ignore

        ver = getattr(matplotlib, "__version__", "unknown")
        plt.rcParams["pdf.fonttype"] = 42  # TrueType embedded fonts!
        plt.rcParams["ps.fonttype"] = 42
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["font.sans-serif"] = mpl_font_stack(layout.font_family or "Arial")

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

        # 1. Groups (including double-border bilayer membranes)
        for g in layout.groups:
            r = g.rect
            is_mem = getattr(g.spec, "style", "") in ("membrane", "bilayer")
            ax.add_patch(FancyBboxPatch(
                (r.x, r.y), r.w, r.h,
                boxstyle="round,pad=0,rounding_size=8",
                facecolor=g.fill, edgecolor=g.stroke,
                linewidth=(1.35 if is_mem else 1.2) * fs,
                linestyle="-" if is_mem else "--", zorder=1,
            ))
            if is_mem and r.w > 8.0 and r.h > 8.0:
                ax.add_patch(FancyBboxPatch(
                    (r.x + 2.6, r.y + 2.6), r.w - 5.2, r.h - 5.2,
                    boxstyle="round,pad=0,rounding_size=5",
                    facecolor="none", edgecolor=g.stroke, linewidth=0.85 * fs, linestyle="-", zorder=2,
                ))
            hr = g.header_rect
            ax.add_patch(FancyBboxPatch(
                (hr.x + (2.6 if is_mem else 1), hr.y + (2.6 if is_mem else 1)),
                max(1.0, hr.w - (5.2 if is_mem else 2)), max(1.0, hr.h - (2.6 if is_mem else 1)),
                boxstyle="round,pad=0,rounding_size=4",
                facecolor=g.header_bg, edgecolor="none", zorder=2,
            ))
            ha = {"start": "left", "end": "right", "middle": "center"}.get(g.header_align, "left")
            tx = hr.x + 10.0 if ha == "left" else (hr.x2 - 10.0 if ha == "right" else hr.cx)
            ax.text(
                tx, hr.cy, "\n".join(g.label_lines),
                fontsize=max(5.0, g.font_size * fs), fontweight="bold", color=g.header_text,
                ha=ha, va="center", zorder=3,
            )

        # 2. Nodes (semantic shapes + PTM badges)
        from .svgout import _PTM_BADGE_STYLES, _resolve_node_shape
        for n in layout.nodes:
            r = n.rect
            sh = _resolve_node_shape(n)
            if sh in ("pill", "capsule"):
                ax.add_patch(FancyBboxPatch(
                    (r.x, r.y), r.w, r.h,
                    boxstyle=f"round,pad=0,rounding_size={min(r.h * 0.48, r.w * 0.45):.1f}",
                    facecolor=n.fill, edgecolor=n.stroke, linewidth=1.35 * fs, zorder=4,
                ))
            elif sh == "ellipse":
                ax.add_patch(Ellipse((r.cx, r.cy), r.w, r.h, facecolor=n.fill, edgecolor=n.stroke, linewidth=1.35 * fs, zorder=4))
            elif sh == "hexagon":
                ch = min(9.5, r.w * 0.16, r.h * 0.46)
                poly = [(r.x + ch, r.y), (r.x2 - ch, r.y), (r.x2, r.cy), (r.x2 - ch, r.y2), (r.x + ch, r.y2), (r.x, r.cy)]
                ax.add_patch(Polygon(poly, closed=True, facecolor=n.fill, edgecolor=n.stroke, linewidth=1.35 * fs, zorder=4))
            elif sh == "diamond":
                poly = [(r.cx, r.y), (r.x2, r.cy), (r.cx, r.y2), (r.x, r.cy)]
                ax.add_patch(Polygon(poly, closed=True, facecolor=n.fill, edgecolor=n.stroke, linewidth=1.35 * fs, zorder=4))
            else:
                ax.add_patch(FancyBboxPatch(
                    (r.x, r.y), r.w, r.h,
                    boxstyle=f"round,pad=0,rounding_size={min(n.rx, r.h * 0.45):.1f}",
                    facecolor=n.fill, edgecolor=n.stroke, linewidth=1.35 * fs, zorder=4,
                ))
            label_str = "\n".join(n.lines)
            ax.text(
                r.cx, r.cy, label_str,
                fontsize=max(5.0, n.font_size * 0.92 * fs), fontweight="bold",
                color=n.text_color, ha="center", va="center", zorder=5,
            )
            ptm_raw = getattr(n.spec, "ptm", "")
            if ptm_raw:
                bx_r = r.x2 - 2.0
                for b_txt in [b.strip() for b in ptm_raw.split(",") if b.strip()]:
                    bf, bs, bc = _PTM_BADGE_STYLES.get(b_txt.lower(), ("#F1F5F9", "#475569", "#1E293B"))
                    bw = max(11.0, len(b_txt) * 3.8 + 6.0)
                    bx = bx_r - bw
                    ax.add_patch(FancyBboxPatch(
                        (bx, r.y - 5.5), bw, 10.6, boxstyle="round,pad=0,rounding_size=5.0",
                        facecolor=bf, edgecolor=bs, linewidth=0.8 * fs, zorder=7,
                    ))
                    ax.text(bx + bw * 0.5, r.y - 0.2, b_txt, fontsize=max(4.8, 5.5 * fs),
                            fontweight="bold", color=bc, ha="center", va="center", zorder=8)
                    bx_r = bx - 2.5

        # 3. Edges + explicit heads + label pills
        for e in layout.edges:
            if len(e.points) < 2:
                continue
            xs = [pt[0] for pt in e.points]
            ys = [pt[1] for pt in e.points]
            ls = "--" if e.dash else "-"
            ax.plot(xs, ys, color=e.stroke, linewidth=e.stroke_width, linestyle=ls, zorder=6)
            x1, y1 = e.points[-2]
            x2, y2 = e.points[-1]
            dx, dy = x2 - x1, y2 - y1
            seg = math.hypot(dx, dy) or 1.0
            ux, uy = dx / seg, dy / seg
            px, py = -uy, ux
            if e.spec.op in ("->", "=>", "..>", "<->"):
                h_len, h_w = 7.5, 4.2
                bx, by = x2 - ux * h_len, y2 - uy * h_len
                tri = [(x2, y2), (bx + px * h_w, by + py * h_w), (bx - px * h_w, by - py * h_w)]
                fc = "#FFFFFF" if e.spec.op == "..>" else e.stroke
                ax.add_patch(Polygon(tri, closed=True, facecolor=fc, edgecolor=e.stroke, linewidth=1.2, zorder=7))
            elif e.spec.op == "-|":
                bx, by = x2 - ux * 1.2, y2 - uy * 1.2
                ax.plot([bx + px * 5.2, bx - px * 5.2], [by + py * 5.2, by - py * 5.2],
                        color=e.stroke, linewidth=max(2.0, e.stroke_width * 1.3), zorder=7)
            elif e.spec.op == "--":
                ax.add_patch(Circle((x2, y2), radius=2.6, facecolor=e.stroke, edgecolor="none", zorder=7))
                ax.add_patch(Circle(e.points[0], radius=2.6, facecolor=e.stroke, edgecolor="none", zorder=7))
            if e.label_rect and e.label_text:
                lr = e.label_rect
                ax.add_patch(FancyBboxPatch(
                    (lr.x, lr.y), lr.w, lr.h,
                    boxstyle="round,pad=0,rounding_size=2.6",
                    facecolor="#FFFFFF", edgecolor=e.stroke,
                    linestyle="--" if e.dash else "-", linewidth=0.75, zorder=8,
                ))
                ax.text(
                    lr.cx, lr.cy, "\n".join(e.label_lines),
                    fontsize=max(5.0, e.label_font_size * 0.92 * fs), color="#1F2937",
                    ha="center", va="center", rotation=-90 if e.label_vertical else 0, zorder=9,
                )

        # 4. Data panels (bar, line, hbar, scatter+OLS, heatmap, box + log scale parity)
        if bound_panels:
            from .data import _heatmap_color, _linear_ols, _quantile
            for bp in bound_panels:
                pr = bp.panel.rect
                ax.add_patch(FancyBboxPatch(
                    (pr.x, pr.y), pr.w, pr.h,
                    boxstyle="round,pad=0,rounding_size=6",
                    facecolor="#FFFFFF", edgecolor="#CBD5E1", linewidth=0.9 * fs, zorder=3,
                ))
                ax.text(pr.x + 12, pr.y + 15, f"{bp.panel.letter}  {bp.panel.title}",
                        fontsize=max(5.5, 8.5 * fs), fontweight="bold", color="#0F172A", ha="left", va="center", zorder=4)
                pl = bp.plot_rect
                x0, x1 = pl.x, pl.x2
                y0, y1 = pl.y, pl.y2
                x_col = bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else "")
                y_spec = bp.panel.spec.y or bp.data_spec.value or (bp.table.columns[1] if len(bp.table.columns) > 1 else "")
                y_cols = [c.strip() for c in y_spec.split(",") if c.strip()]
                err_col = bp.panel.spec.err or bp.data_spec.err or ""
                err_cols_mp = [c.strip() for c in str(err_col or "").split(",") if c.strip()]
                rows = bp.table.rows
                ymin_v, ymax_v = bp.y_min, bp.y_max
                is_log_y = (getattr(bp, "y_scale", "linear") == "log")
                is_log_x = (getattr(bp, "x_scale", "linear") == "log")

                def _ypt(val: float) -> float:
                    if is_log_y and ymin_v > 0 and ymax_v > ymin_v:
                        l0, l1 = math.log10(ymin_v), math.log10(ymax_v)
                        return y1 - ((math.log10(max(val, ymin_v)) - l0) / ((l1 - l0) or 1.0)) * (y1 - y0)
                    return y1 - ((val - ymin_v) / ((ymax_v - ymin_v) or 1.0)) * (y1 - y0)

                chart_kind = bp.panel.spec.chart.lower()
                if chart_kind == "heatmap":
                    n_r = max(1, len(rows))
                    n_c = max(1, len(y_cols))
                    cw = (x1 - x0) / n_c
                    ch = (y1 - y0) / n_r
                    for r_i, rw in enumerate(rows):
                        ax.text(x0 - 4, y0 + (r_i + 0.5) * ch, str(rw.get(x_col, "")),
                                fontsize=max(5.0, 6.0 * fs), color="#1E293B", ha="right", va="center", zorder=6)
                        for c_i, yc in enumerate(y_cols):
                            try:
                                fv = float(str(rw.get(yc, "")).replace(",", ""))
                            except ValueError:
                                continue
                            fc, tc = _heatmap_color(fv, ymin_v, ymax_v)
                            ax.add_patch(FancyBboxPatch(
                                (x0 + c_i * cw, y0 + r_i * ch), cw, ch,
                                boxstyle="square,pad=0", facecolor=fc, edgecolor="#FFFFFF", linewidth=0.7 * fs, zorder=5,
                            ))
                            ax.text(x0 + (c_i + 0.5) * cw, y0 + (r_i + 0.5) * ch, f"{fv:g}",
                                    fontsize=max(4.8, 5.8 * fs), fontweight="bold", color=tc, ha="center", va="center", zorder=6)
                    for c_i, yc in enumerate(y_cols):
                        ax.text(x0 + (c_i + 0.5) * cw, y1 + 8, yc, fontsize=max(5.0, 6.0 * fs),
                                color="#1E293B", ha="center", va="top", zorder=6)
                    continue

                ax.plot([x0, x0, x1], [y0, y1, y1], color="#334155", linewidth=1.0 * fs, zorder=5)
                if chart_kind == "hbar":
                    xmin_v, xmax_v = bp.x_min, bp.x_max
                    def _xpt(val: float) -> float:
                        if is_log_x and xmin_v > 0 and xmax_v > xmin_v:
                            l0, l1 = math.log10(xmin_v), math.log10(xmax_v)
                            return x0 + ((math.log10(max(val, xmin_v)) - l0) / ((l1 - l0) or 1.0)) * (x1 - x0)
                        return x0 + ((val - xmin_v) / ((xmax_v - xmin_v) or 1.0)) * (x1 - x0)
                    zero_x = _xpt(xmin_v if is_log_x else max(xmin_v, 0.0))
                    n_s = max(1, len(y_cols))
                    slot_h = (y1 - y0) / max(1, len(rows))
                    bh = min(22.0, (slot_h * 0.66) / n_s)
                    for r_i, rw in enumerate(rows):
                        klbl = str(rw.get(x_col, ""))
                        cy = y0 + (r_i + 0.5) * slot_h
                        ax.text(x0 - 4, cy, klbl, fontsize=max(5.0, 6.1 * fs), color="#1E293B", ha="right", va="center", zorder=6)
                        for s_i, yc in enumerate(y_cols):
                            try:
                                fv = float(str(rw.get(yc, "")).replace(",", ""))
                            except ValueError:
                                continue
                            vx = _xpt(fv)
                            bx, bw = min(vx, zero_x), max(0.8, abs(vx - zero_x))
                            by = cy - (bh * n_s) * 0.5 + s_i * bh
                            col = bp.color_map.get(klbl if n_s == 1 else yc, "#0072B2")
                            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0,rounding_size=1.2",
                                                        facecolor=col, edgecolor="#1E293B", linewidth=0.6 * fs, zorder=5))
                            use_ec = err_cols_mp[s_i] if s_i < len(err_cols_mp) else ""
                            if use_ec:
                                try:
                                    ev = float(str(rw.get(use_ec, "")).replace(",", ""))
                                except ValueError:
                                    ev = 0.0
                                if ev > 0:
                                    ex1, ex2 = _xpt(max(xmin_v, fv - ev)), _xpt(min(xmax_v, fv + ev))
                                    eyc = by + bh * 0.5
                                    ax.plot([ex1, ex2], [eyc, eyc], color="#1E293B", linewidth=0.9 * fs, zorder=6)
                                    ax.plot([ex1, ex1], [eyc - 3.0, eyc + 3.0], color="#1E293B", linewidth=0.9 * fs, zorder=6)
                                    ax.plot([ex2, ex2], [eyc - 3.0, eyc + 3.0], color="#1E293B", linewidth=0.9 * fs, zorder=6)
                    continue

                if not is_log_y and ymin_v < 0 < ymax_v:
                    zy = _ypt(0.0)
                    ax.plot([x0, x1], [zy, zy], color="#475569", linewidth=0.9 * fs, zorder=5)

                n_m = max(1, len(rows))
                slot = (x1 - x0) / n_m
                if chart_kind == "line":
                    for s_i, yc in enumerate(y_cols):
                        col = bp.color_map.get(yc, "#0072B2")
                        lxs, lys = [], []
                        use_ec = err_cols_mp[s_i] if s_i < len(err_cols_mp) else ""
                        for idx_m, rw in enumerate(rows):
                            try:
                                yv = float(str(rw.get(yc, "")).replace(",", ""))
                            except ValueError:
                                continue
                            cx = x0 + (idx_m + 0.5) * slot
                            cy = _ypt(yv)
                            lxs.append(cx)
                            lys.append(cy)
                            if use_ec:
                                try:
                                    ev = float(str(rw.get(use_ec, "")).replace(",", ""))
                                except ValueError:
                                    ev = 0.0
                                if ev > 0:
                                    ey1, ey2 = _ypt(min(ymax_v, yv + ev)), _ypt(max(ymin_v, yv - ev))
                                    ax.plot([cx, cx], [ey1, ey2], color=col, linewidth=0.8 * fs, zorder=5)
                                    ax.plot([cx - 2.8, cx + 2.8], [ey1, ey1], color=col, linewidth=0.8 * fs, zorder=5)
                                    ax.plot([cx - 2.8, cx + 2.8], [ey2, ey2], color=col, linewidth=0.8 * fs, zorder=5)
                            if s_i == 0:
                                ax.text(cx, y1 + 8, str(rw.get(x_col, "")), fontsize=max(5.0, 6.2 * fs), color="#334155", ha="center", va="top", zorder=6)
                        if lxs:
                            ax.plot(lxs, lys, color=col, linewidth=1.4 * fs, marker="o", markersize=3.5 * fs, zorder=6)
                elif chart_kind == "scatter":
                    raw_xs = []
                    for rw in rows:
                        try:
                            raw_xs.append(float(str(rw.get(x_col, "")).replace(",", "")))
                        except ValueError:
                            raw_xs.append(None)
                    vxs = [v for v in raw_xs if v is not None]
                    if vxs:
                        xlo, xhi = min(vxs), max(vxs)
                        xsp = (xhi - xlo) or 1.0
                        for s_i, yc in enumerate(y_cols):
                            col = bp.color_map.get(yc, "#0072B2")
                            sxs, sys_v = [], []
                            for r_i, rw in enumerate(rows):
                                xv = raw_xs[r_i]
                                if xv is None:
                                    continue
                                try:
                                    yv = float(str(rw.get(yc, "")).replace(",", ""))
                                except ValueError:
                                    continue
                                px = x0 + ((xv - xlo) / xsp) * (x1 - x0)
                                py = _ypt(yv)
                                sxs.append(xv)
                                sys_v.append(yv)
                                ax.add_patch(Circle((px, py), radius=2.8, facecolor=col, edgecolor="#FFFFFF", linewidth=0.6 * fs, zorder=6))
                            if bp.panel.spec.fit == "linear" and not is_log_y and len(sxs) >= 2:
                                ols = _linear_ols(sxs, sys_v)
                                if ols:
                                    sl, ic, _ = ols
                                    ax.plot([x0, x1], [_ypt(sl * xlo + ic), _ypt(sl * xhi + ic)],
                                            color=col, linewidth=1.1 * fs, linestyle="--", zorder=5)
                elif chart_kind == "box":
                    keys_u = []
                    for rw in rows:
                        k = str(rw.get(x_col, "")).strip()
                        if k and k not in keys_u:
                            keys_u.append(k)
                    is_rep = len(keys_u) < len(rows)
                    slot_b = (x1 - x0) / max(1, len(keys_u))
                    n_s = max(1, len(y_cols))
                    bw = min(24.0, (slot_b * 0.56) / n_s)
                    for g_i, gk in enumerate(keys_u):
                        cx0 = x0 + (g_i + 0.5) * slot_b
                        ax.text(cx0, y1 + 8, gk, fontsize=max(5.0, 6.2 * fs), color="#334155", ha="center", va="top", zorder=6)
                        for s_i, yc in enumerate(y_cols):
                            col = bp.color_map.get(gk if n_s == 1 else yc, "#0072B2")
                            bx = cx0 - (bw * n_s) * 0.5 + s_i * bw
                            cx = bx + bw * 0.5
                            if is_rep:
                                vals = sorted(float(str(rw.get(yc, "")).replace(",", "")) for rw in rows if str(rw.get(x_col, "")).strip() == gk and str(rw.get(yc, "")).strip())
                                if not vals:
                                    continue
                                yq1, yq3, ymed = _ypt(_quantile(vals, 0.25)), _ypt(_quantile(vals, 0.75)), _ypt(_quantile(vals, 0.5))
                                ax.plot([cx, cx], [_ypt(vals[-1]), _ypt(vals[0])], color="#334155", linewidth=0.9 * fs, zorder=5)
                                ax.add_patch(FancyBboxPatch((bx, min(yq1, yq3)), bw, max(1.5, abs(yq1 - yq3)),
                                                            boxstyle="round,pad=0,rounding_size=1.2", facecolor=col, alpha=0.35, edgecolor=col, linewidth=1.0 * fs, zorder=6))
                                ax.plot([bx, bx + bw], [ymed, ymed], color="#0F172A", linewidth=1.5 * fs, zorder=7)
                            else:
                                rw = rows[g_i]
                                try:
                                    yv = float(str(rw.get(yc, "")).replace(",", ""))
                                except ValueError:
                                    continue
                                ax.add_patch(Circle((cx, _ypt(yv)), radius=2.7, facecolor=col, edgecolor="#FFFFFF", linewidth=0.7 * fs, zorder=7))
                else:
                    n_s = max(1, len(y_cols))
                    bw = min(32.0, (slot * 0.62) / n_s)
                    zero_y = _ypt(ymin_v if is_log_y else max(ymin_v, 0.0))
                    for idx_m, rw in enumerate(rows):
                        xlbl = str(rw.get(x_col, ""))
                        cx = x0 + (idx_m + 0.5) * slot
                        ax.text(cx, y1 + 8, xlbl, fontsize=max(5.0, 6.2 * fs), color="#334155", ha="center", va="top", zorder=6)
                        for s_i, yc in enumerate(y_cols):
                            try:
                                yv = float(str(rw.get(yc, "")).replace(",", ""))
                            except ValueError:
                                continue
                            vy = _ypt(yv)
                            by = min(vy, zero_y)
                            bh = max(0.8, abs(zero_y - vy))
                            bx = cx - (bw * n_s) * 0.5 + s_i * bw
                            cat = xlbl if n_s == 1 else yc
                            col = bp.color_map.get(cat, "#0072B2")
                            ax.add_patch(FancyBboxPatch(
                                (bx, by), bw, bh,
                                boxstyle="round,pad=0,rounding_size=1.2",
                                facecolor=col, edgecolor="#1E293B", linewidth=0.6 * fs, zorder=5,
                            ))
                            use_ec = err_cols_mp[s_i] if s_i < len(err_cols_mp) else (err_cols_mp[0] if len(err_cols_mp) == 1 and n_s == 1 else "")
                            if use_ec:
                                try:
                                    ev = float(str(rw.get(use_ec, "")).replace(",", ""))
                                except ValueError:
                                    ev = 0.0
                                if ev > 0:
                                    ex = bx + bw * 0.5
                                    ey_hi, ey_lo = _ypt(yv + ev), _ypt(yv - ev)
                                    ax.plot([ex, ex], [ey_hi, ey_lo], color="#1E293B", linewidth=0.9 * fs, zorder=6)
                                    ax.plot([ex - 3.5, ex + 3.5], [ey_hi, ey_hi], color="#1E293B", linewidth=0.9 * fs, zorder=6)
                                    ax.plot([ex - 3.5, ex + 3.5], [ey_lo, ey_lo], color="#1E293B", linewidth=0.9 * fs, zorder=6)

        # 5. Title, legend, caption
        if layout.title_rect and layout.title_lines:
            ax.text(
                layout.title_rect.x, layout.title_rect.cy, "\n".join(layout.title_lines),
                fontsize=max(6.0, layout.title_font_size * fs), fontweight="bold", color="#0F172A",
                ha="left", va="center", zorder=10,
            )
        if layout.legend_rect and layout.legend_items:
            lr = layout.legend_rect
            ax.add_patch(FancyBboxPatch(
                (lr.x, lr.y), lr.w, lr.h,
                boxstyle="round,pad=0,rounding_size=5",
                facecolor="#F8FAFC", edgecolor="#CBD5E1", linewidth=0.8 * fs, zorder=8,
            ))
            for li in layout.legend_items:
                ax.plot([li.rect.x, li.rect.x + 18], [li.rect.cy, li.rect.cy],
                        color=li.stroke, linewidth=1.6 * fs, linestyle="--" if li.dash else "-", zorder=9)
                ax.text(li.rect.x + 24, li.rect.cy, li.label,
                        fontsize=max(5.0, 7.2 * fs), color="#334155", ha="left", va="center", zorder=9)
        if layout.caption_rect and layout.caption_lines:
            ax.text(
                layout.caption_rect.x, layout.caption_rect.y + 4, "\n".join(layout.caption_lines),
                fontsize=max(5.0, layout.caption_font_size * fs), color="#475569", ha="left", va="top", zorder=10,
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

    png_target = (out_dir / f"{stem}.png") if "png" in req_fmts else None
    pdf_target = (out_dir / f"{stem}.pdf") if "pdf" in req_fmts else None
    attempts_png: list[str] = []
    attempts_pdf: list[str] = []
    png_done: Optional[ExportItem] = None
    pdf_done: Optional[ExportItem] = None

    def _validate_png(path: Path) -> bool:
        m = measure_png(path, layout=layout, expected_width_mm=w_mm, expected_height_mm=h_mm, target_dpi=dpi)
        return bool(m.get("valid") and not m.get("blank") and not m.get("corrupt_black"))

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

    # Route 2: PyMuPDF (fitz)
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

    # Route 3: matplotlib (direct vector drawing from FigureLayout; also handles TIFF & EPS)
    extra_fmts = [f for f in req_fmts if f in ("tiff", "tif", "eps")]
    if "matplotlib" not in disabled and layout is not None:
        mpl_targets: dict[str, Path] = {}
        if png_target and not png_done:
            mpl_targets["png"] = png_target
        if pdf_target and not pdf_done:
            mpl_targets["pdf"] = pdf_target
        for ef in extra_fmts:
            mpl_targets[ef] = out_dir / f"{stem}.{ef}"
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
            for ef in extra_fmts:
                ok_ef = bool(res_map.get(ef))
                bundle.items[ef] = ExportItem(
                    ef, mpl_targets[ef] if ok_ef else None, ok_ef,
                    "matplotlib" if ok_ef else "none", ver if ok_ef else "",
                    False, "" if ok_ef else (err or "matplotlib_failed"),
                    [f"matplotlib:{'ok' if ok_ef else 'fail'}"],
                )
    else:
        for ef in extra_fmts:
            bundle.items[ef] = ExportItem(ef, None, False, "none", "", False, "matplotlib disabled or layout unavailable")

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

    # Finalize PNG & PDF items and log honest run_failures if any requested export failed
    if png_target:
        if png_done is None:
            png_done = ExportItem("png", None, False, "none", "", False, "all PNG routes failed or disabled", attempts_png)
            bundle.run_failures.append({
                "kind": "export_failed", "format": "png",
                "reason": png_done.error, "attempts": attempts_png,
                "impact": "PNG deliverable missing; editable SVG still preserved",
            })
        bundle.items["png"] = png_done

    if pdf_target:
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


def export_verified_before_after(
    before_svg: Path,
    after_svg: Path,
    versions_dir: Path,
    out_png: Path,
    *,
    after_png_existing: Optional[Path] = None,
    after_route_existing: str = "",
    layout_before: Optional[FigureLayout] = None,
    layout_after: Optional[FigureLayout] = None,
    bound_panels: Optional[list[Any]] = None,
    dpi: int = 150,
    target_width_mm: Optional[float] = None,
    before_stem: str = "before_preview",
    after_stem: str = "after_preview",
    disable_routes: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Render BEFORE and AFTER previews using the SAME renderer, white background, and viewport,
    compare unedited canvas regions, and auto re-export previews if distortion/darkening occurs
    without ever modifying the verified SVG files on disk."""
    from .measure import compare_before_after_halves, measure_before_after_png

    versions_dir.mkdir(parents=True, exist_ok=True)
    dis_base = set(disable_routes or set())

    def _render_pair(forced_disable: set[str], use_existing_after: bool) -> tuple[Optional[Path], str, Optional[Path], str]:
        b_bundle = export_figure(
            before_svg,
            versions_dir,
            layout=layout_before,
            bound_panels=bound_panels,
            formats=["png"],
            dpi=dpi,
            target_width_mm=target_width_mm,
            stem=before_stem,
            disabled_routes=forced_disable,
        )
        b_item = b_bundle.items.get("png")
        b_path = b_item.path if (b_item and b_item.ok) else None
        b_route = b_item.route if (b_item and b_item.ok) else "none"

        if use_existing_after and after_png_existing and after_png_existing.is_file() and after_route_existing and b_route == after_route_existing:
            return b_path, b_route, after_png_existing, after_route_existing

        # Render AFTER with the exact same DPI, viewport, and route preference as BEFORE so both halves match!
        a_bundle = export_figure(
            after_svg,
            versions_dir,
            layout=layout_after,
            bound_panels=bound_panels,
            formats=["png"],
            dpi=dpi,
            target_width_mm=target_width_mm,
            stem=after_stem,
            disabled_routes=forced_disable,
        )
        a_item = a_bundle.items.get("png")
        a_path = a_item.path if (a_item and a_item.ok) else None
        a_route = a_item.route if (a_item and a_item.ok) else "none"
        return b_path, b_route, a_path, a_route

    # Attempt 1: prefer identical route matching the primary AFTER export (avoid PyMuPDF fallback mismatch!)
    attempt_dis = set(dis_base)
    if after_route_existing == "chromium" and "chromium" not in attempt_dis:
        attempt_dis_match = attempt_dis | {"pymupdf"}
    else:
        attempt_dis_match = attempt_dis

    b_p, b_rt, a_p, a_rt = _render_pair(attempt_dis_match, use_existing_after=True)
    reexported = False

    def _audit_pair(bp: Optional[Path], brt: str, ap: Optional[Path], art: str) -> dict[str, Any]:
        if bp is None or ap is None or not bp.is_file() or not ap.is_file():
            return {
                "ok": False, "before_route": brt, "after_route": art,
                "same_renderer": False, "changed_pixel_frac": 1.0, "lum_shift": 255.0,
                "reexported": reexported, "reason": "missing BEFORE or AFTER preview PNG",
            }
        made = make_before_after_png(bp, ap, out_png, dpi=dpi)
        if not made:
            return {
                "ok": False, "before_route": brt, "after_route": art,
                "same_renderer": (brt == art and brt != "none"), "changed_pixel_frac": 1.0, "lum_shift": 255.0,
                "reexported": reexported, "reason": "make_before_after_png failed",
            }
        ba_m = measure_before_after_png(out_png)
        cmp_m = compare_before_after_halves(bp, ap)
        same_r = bool(brt == art and brt != "none")
        reasons: list[str] = []
        if not same_r:
            reasons.append(f"renderer mismatch: before={brt} vs after={art}")
        if not ba_m.get("ok"):
            reasons.append(str(ba_m.get("reason") or "corrupt before_after half"))
        if not cmp_m.get("ok"):
            reasons.append(str(cmp_m.get("reason") or "unedited region distortion"))
        return {
            "ok": len(reasons) == 0,
            "before_route": brt,
            "after_route": art,
            "same_renderer": same_r,
            "left_black": ba_m.get("left_black", 0.0),
            "right_black": ba_m.get("right_black", 0.0),
            "changed_pixel_frac": cmp_m.get("changed_pixel_frac", 0.0),
            "lum_shift": cmp_m.get("lum_shift", 0.0),
            "reexported": reexported,
            "reason": "; ".join(reasons),
        }

    audit = _audit_pair(b_p, b_rt, a_p, a_rt)

    # Attempt 2 (auto preview re-export on distortion / renderer mismatch — NEVER modifies verified SVGs!)
    if not audit["ok"]:
        reexported = True
        for retry_dis in (
            dis_base | {"pymupdf"},
            dis_base,
            dis_base | {"chromium"},
        ):
            b2, br2, a2, ar2 = _render_pair(retry_dis, use_existing_after=False)
            cand = _audit_pair(b2, br2, a2, ar2)
            if cand["ok"]:
                return cand
            if cand["same_renderer"] and not audit["same_renderer"]:
                audit = cand
        audit["reexported"] = True
    return audit

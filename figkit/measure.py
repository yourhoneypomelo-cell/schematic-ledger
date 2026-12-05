"""Export measurement (PNG, PDF, SVG) and compliance profile checks (W4 / T15, AC3, AC6, AC10, DF6).

Pure Python standard library core:
- Pure-Python PNG parser (IHDR, pHYs DPI, full zlib IDAT scanline unfiltering 0-4) for EX1 & EX2
  (optional Pillow fast path when available, with explicit pure_python=True switch).
- Multi-backend PDF measurement (PyMuPDF -> pypdf -> pdffonts/pdftotext -> pure-Python PDF byte parser)
  for EX3 (page size), EX4 (font embedding), EX5 (selectable text layer + per-label lookup).
- SVG editability checker (ED1-ED4) and layout compliance checks (LY1-LY7).
"""
from __future__ import annotations

import math
import re
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .layout import FigureLayout, Rect

MM_PER_INCH = 25.4
PT_PER_MM = 72.0 / 25.4


# ---------------------------------------------------------------------------
# Pure-Python PNG parser & pixel-box ink detector (EX1, EX2)
# ---------------------------------------------------------------------------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


@dataclass
class PngMeta:
    width: int = 0
    height: int = 0
    bit_depth: int = 8
    color_type: int = 2
    dpi_x: Optional[float] = None
    dpi_y: Optional[float] = None
    valid: bool = False
    error: str = ""


def read_png_meta(png_path: Path) -> PngMeta:
    """Read PNG IHDR and pHYs chunks using Python stdlib only."""
    if not png_path.is_file():
        return PngMeta(valid=False, error="file_missing")
    data = png_path.read_bytes()
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return PngMeta(valid=False, error="invalid_png_signature")
    meta = PngMeta(valid=True)
    pos = 8
    while pos + 12 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        chunk_data = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR" and len(chunk_data) >= 13:
            w, h, bd, ct = struct.unpack(">IIBB", chunk_data[:10])
            meta.width = w
            meta.height = h
            meta.bit_depth = bd
            meta.color_type = ct
        elif ctype == b"pHYs" and len(chunk_data) >= 9:
            ppux, ppuy, unit = struct.unpack(">IIB", chunk_data[:9])
            if unit == 1 and ppux > 0 and ppuy > 0:
                meta.dpi_x = round(ppux * 0.0254, 2)
                meta.dpi_y = round(ppuy * 0.0254, 2)
        elif ctype == b"IEND":
            break
    if meta.width <= 0 or meta.height <= 0:
        meta.valid = False
        meta.error = "missing_ihdr"
    return meta


def decode_png_rgb_pure_python(png_path: Path) -> tuple[int, int, bytes]:
    """Decode a non-interlaced 8-bit PNG into flat RGB bytes using Python stdlib only."""
    data = png_path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Invalid PNG header")
    width = height = bit_depth = color_type = interlace = 0
    palette: list[tuple[int, int, int]] = []
    idat = bytearray()
    pos = 8
    while pos + 12 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk[:13])
        elif ctype == b"PLTE":
            for i in range(0, len(chunk) - 2, 3):
                palette.append((chunk[i], chunk[i + 1], chunk[i + 2]))
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break

    if interlace != 0 or bit_depth != 8:
        raise ValueError(f"Unsupported PNG bit_depth={bit_depth} interlace={interlace} in pure-Python decoder")

    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    bpp = bpp_map.get(color_type)
    if bpp is None:
        raise ValueError(f"Unsupported PNG color_type={color_type}")

    raw = zlib.decompress(bytes(idat))
    stride = width * bpp
    expected = height * (stride + 1)
    if len(raw) < expected:
        raise ValueError(f"Truncated PNG IDAT: got {len(raw)} bytes, expected {expected}")

    prev = bytearray(stride)
    rgb = bytearray(width * height * 3)
    in_pos = 0
    out_pos = 0

    for _ in range(height):
        ftype = raw[in_pos]
        in_pos += 1
        row = bytearray(raw[in_pos : in_pos + stride])
        in_pos += stride
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        prev = row

        if color_type == 2:  # RGB
            rgb[out_pos : out_pos + width * 3] = row
            out_pos += width * 3
        elif color_type == 6:  # RGBA (composite over white)
            for x in range(width):
                base = x * 4
                a = row[base + 3]
                if a == 255:
                    rgb[out_pos] = row[base]
                    rgb[out_pos + 1] = row[base + 1]
                    rgb[out_pos + 2] = row[base + 2]
                elif a == 0:
                    rgb[out_pos] = rgb[out_pos + 1] = rgb[out_pos + 2] = 255
                else:
                    inv = 255 - a
                    rgb[out_pos] = (row[base] * a + 255 * inv) // 255
                    rgb[out_pos + 1] = (row[base + 1] * a + 255 * inv) // 255
                    rgb[out_pos + 2] = (row[base + 2] * a + 255 * inv) // 255
                out_pos += 3
        elif color_type == 0:  # Grayscale
            for x in range(width):
                v = row[x]
                rgb[out_pos] = rgb[out_pos + 1] = rgb[out_pos + 2] = v
                out_pos += 3
        elif color_type == 4:  # Gray + Alpha
            for x in range(width):
                v, a = row[x * 2], row[x * 2 + 1]
                out_v = (v * a + 255 * (255 - a)) // 255
                rgb[out_pos] = rgb[out_pos + 1] = rgb[out_pos + 2] = out_v
                out_pos += 3
        elif color_type == 3:  # Palette
            for x in range(width):
                idx = row[x]
                r, g, b = palette[idx] if idx < len(palette) else (255, 255, 255)
                rgb[out_pos] = r
                rgb[out_pos + 1] = g
                rgb[out_pos + 2] = b
                out_pos += 3

    return width, height, bytes(rgb)


def _decode_png_rgb(png_path: Path, pure_python: bool = False) -> tuple[int, int, bytes, str]:
    """Decode PNG into flat RGB bytes. Uses Pillow if installed and fast-path allowed, else pure-Python stdlib."""
    if not pure_python:
        try:
            from PIL import Image  # type: ignore

            with Image.open(png_path) as im:
                if im.mode == "RGBA":
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    bg.paste(im, mask=im.split()[3])
                    im_rgb = bg
                else:
                    im_rgb = im.convert("RGB")
                return im_rgb.width, im_rgb.height, im_rgb.tobytes(), "pillow"
        except Exception:
            pass
    w, h, rgb = decode_png_rgb_pure_python(png_path)
    return w, h, rgb, "pure-python"


def _box_has_ink(
    rgb: bytes,
    img_w: int,
    img_h: int,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
) -> tuple[bool, int]:
    """Return (has_ink, dark_contrast_pixels) inside [x1,x2) x [y1,y2).

    Detects real text/glyph ink by checking pixels that are significantly darker than
    light box fills (luma < 150) OR have strong local contrast against the box median background.
    """
    x1 = max(0, min(img_w - 1, x1))
    y1 = max(0, min(img_h - 1, y1))
    x2 = max(x1 + 1, min(img_w, x2))
    y2 = max(y1 + 1, min(img_h, y2))

    # Sample stride keeps large 300 DPI boxes fast while never missing >=2px glyph strokes
    step = 2 if (x2 - x1) * (y2 - y1) > 40000 else 1
    ink_count = 0
    total_samples = 0
    solid_black = 0
    row_stride = img_w * 3
    for y in range(y1, y2, step):
        row_off = y * row_stride
        for x in range(x1, x2, step):
            idx = row_off + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            # Text ink in our palette (#0F172A, #1E293B, #334155, #4C1D95, etc.) has luma <= 145
            luma = (r * 299 + g * 587 + b * 114) // 1000
            total_samples += 1
            if luma < 155:
                ink_count += 1
            if luma < 35:
                solid_black += 1
    # Reject solid-black box corruption (e.g. broken SVG gradient fallback painting node fill #000000)
    if total_samples >= 16 and (solid_black / total_samples) > 0.72:
        return False, ink_count
    return ink_count >= 4, ink_count


def measure_png(
    png_path: Path,
    *,
    layout: Optional[FigureLayout] = None,
    expected_width_mm: Optional[float] = None,
    expected_height_mm: Optional[float] = None,
    target_dpi: int = 300,
    pure_python: bool = False,
) -> dict[str, Any]:
    """Measure PNG size, DPI tag, overall ink, margins, and per-label-box ink presence (EX1, EX2)."""
    meta = read_png_meta(png_path)
    if not meta.valid:
        return {
            "exists": False,
            "valid": False,
            "error": meta.error,
            "width_px": 0,
            "height_px": 0,
            "dpi_x": None,
            "dpi_y": None,
            "blank": True,
            "label_ink": {},
            "missing_ink_ids": [],
            "decoder": "none",
        }

    w, h, rgb, decoder = _decode_png_rgb(png_path, pure_python=pure_python)
    # Whole-canvas ink & over-black corruption check (sample stride 4)
    total_ink = 0
    total_samples = 0
    black_samples = 0
    row_stride = w * 3
    for y in range(0, h, 4):
        row_off = y * row_stride
        for x in range(0, w, 4):
            idx = row_off + x * 3
            luma = (rgb[idx] * 299 + rgb[idx + 1] * 587 + rgb[idx + 2] * 114) // 1000
            total_samples += 1
            if luma < 175:
                total_ink += 1
            if luma < 15:
                black_samples += 1
    is_blank = total_ink < 8
    black_frac = black_samples / max(1, total_samples)
    is_corrupt_black = black_frac > 0.50

    label_ink: dict[str, bool] = {}
    missing_ink_ids: list[str] = []

    if layout is not None and layout.width_pt > 0 and layout.height_pt > 0:
        sx = w / layout.width_pt
        sy = h / layout.height_pt

        def check_rect(eid: str, r: Rect) -> None:
            # Inset slightly so box border strokes don't count as text ink
            pad_x = min(4.0, r.w * 0.12)
            pad_y = min(3.0, r.h * 0.15)
            px1 = int(round((r.x + pad_x) * sx))
            py1 = int(round((r.y + pad_y) * sy))
            px2 = int(round((r.x2 - pad_x) * sx))
            py2 = int(round((r.y2 - pad_y) * sy))
            ok_ink, _ = _box_has_ink(rgb, w, h, px1, py1, px2, py2)
            label_ink[eid] = ok_ink
            if not ok_ink:
                missing_ink_ids.append(eid)

        for n in layout.nodes:
            check_rect(n.spec.id, n.rect)
        for g in layout.groups:
            check_rect(g.spec.id, g.header_rect)
        for e in layout.edges:
            if e.label_rect is not None and e.label_text:
                check_rect(e.spec.id, e.label_rect)

    # Effective DPI inferred from pixel dimensions if pHYs absent
    w_mm = expected_width_mm or (layout.width_mm if layout else None)
    h_mm = expected_height_mm or (layout.height_mm if layout else None)
    effective_dpi = meta.dpi_x
    if effective_dpi is None and w_mm and w_mm > 0:
        effective_dpi = round(w / (w_mm / MM_PER_INCH), 1)

    return {
        "exists": True,
        "valid": True,
        "width_px": w,
        "height_px": h,
        "dpi_x": meta.dpi_x,
        "dpi_y": meta.dpi_y,
        "effective_dpi": effective_dpi,
        "target_dpi": target_dpi,
        "expected_width_mm": w_mm,
        "expected_height_mm": h_mm,
        "blank": is_blank,
        "black_frac": round(black_frac, 4),
        "corrupt_black": is_corrupt_black,
        "total_ink_samples": total_ink,
        "label_ink": label_ink,
        "missing_ink_ids": missing_ink_ids,
        "decoder": decoder,
    }


def measure_before_after_png(ba_path: Path) -> dict[str, Any]:
    """Validate BOTH left (BEFORE) and right (AFTER) panels of before_after.png (rejects blank or all-black halves)."""
    if not ba_path.is_file() or ba_path.stat().st_size <= 100:
        return {"ok": False, "reason": "before_after.png missing or empty", "left_black": 1.0, "right_black": 1.0}
    meta = read_png_meta(ba_path)
    if not meta.valid:
        return {"ok": False, "reason": f"invalid PNG: {meta.error}", "left_black": 1.0, "right_black": 1.0}
    try:
        w, h, rgb, _ = _decode_png_rgb(ba_path)
    except Exception as exc:
        return {"ok": False, "reason": f"PNG decode error: {exc}", "left_black": 1.0, "right_black": 1.0}
    if w < 40 or h < 40:
        return {"ok": False, "reason": f"too small ({w}x{h})", "left_black": 0.0, "right_black": 0.0}

    # Skip the dark 34px top header banner and central divider gutter when checking left/right content halves
    y0 = min(44, h // 4)
    mid = w // 2
    row_stride = w * 3

    def _scan_half(x1: int, x2: int) -> tuple[int, int, int]:
        samples = ink = blk = 0
        for y in range(y0, h, 3):
            off = y * row_stride
            for x in range(x1, x2, 3):
                idx = off + x * 3
                luma = (rgb[idx] * 299 + rgb[idx + 1] * 587 + rgb[idx + 2] * 114) // 1000
                samples += 1
                if luma < 175:
                    ink += 1
                if luma < 15:
                    blk += 1
        return samples, ink, blk

    ls, li, lb = _scan_half(12, max(16, mid - 12))
    rs, ri, rb = _scan_half(min(w - 16, mid + 12), max(w - 12, mid + 16))
    l_black = lb / max(1, ls)
    r_black = rb / max(1, rs)
    reasons: list[str] = []
    if li < 8:
        reasons.append("BEFORE half is blank")
    if ri < 8:
        reasons.append("AFTER half is blank")
    if l_black > 0.45:
        reasons.append(f"BEFORE half is corrupt/all-black ({l_black:.1%})")
    if r_black > 0.45:
        reasons.append(f"AFTER half is corrupt/all-black ({r_black:.1%})")
    return {
        "ok": len(reasons) == 0,
        "reason": "; ".join(reasons),
        "left_black": round(l_black, 4),
        "right_black": round(r_black, 4),
        "width_px": w,
        "height_px": h,
    }


def compare_before_after_halves(before_png: Path, after_png: Path) -> dict[str, Any]:
    """Compare BEFORE and AFTER preview rasters across unedited regions to catch renderer distortion/darkening."""
    if not before_png.is_file() or not after_png.is_file():
        return {"ok": False, "reason": "missing before or after preview PNG", "changed_pixel_frac": 1.0, "lum_shift": 255.0}
    try:
        from PIL import Image  # type: ignore

        with Image.open(before_png) as bim, Image.open(after_png) as aim:
            b_rgb = bim.convert("RGB")
            a_rgb = aim.convert("RGB")
            tw = 240
            th = max(24, int(round(tw * (a_rgb.height / max(1, a_rgb.width)))))
            b_s = b_rgb.resize((tw, th), Image.BILINEAR)
            a_s = a_rgb.resize((tw, th), Image.BILINEAR)
            bp = list(b_s.getdata())
            ap = list(a_s.getdata())
    except Exception:
        try:
            bw, bh, brgb = decode_png_rgb_pure_python(before_png)
            aw, ah, argb = decode_png_rgb_pure_python(after_png)
            # Sample common 40x40 grid without Pillow
            tw = th = 40
            bp, ap = [], []
            for gy in range(th):
                by = min(bh - 1, int(gy * bh / th))
                ay = min(ah - 1, int(gy * ah / th))
                for gx in range(tw):
                    bx = min(bw - 1, int(gx * bw / tw))
                    ax = min(aw - 1, int(gx * aw / tw))
                    bi = (by * bw + bx) * 3
                    ai = (ay * aw + ax) * 3
                    bp.append((brgb[bi], brgb[bi + 1], brgb[bi + 2]))
                    ap.append((argb[ai], argb[ai + 1], argb[ai + 2]))
        except Exception as exc:
            return {"ok": False, "reason": f"preview decode failed: {exc}", "changed_pixel_frac": 1.0, "lum_shift": 255.0}

    n = max(1, len(bp))
    changed = 0
    b_lum_sum = 0.0
    a_lum_sum = 0.0
    for (br, bg, bb), (ar, ag, ab) in zip(bp, ap):
        b_lum_sum += (br * 299 + bg * 587 + bb * 114) / 1000.0
        a_lum_sum += (ar * 299 + ag * 587 + ab * 114) / 1000.0
        if max(abs(br - ar), abs(bg - ag), abs(bb - ab)) > 28:
            changed += 1
    changed_frac = changed / n
    b_lum = b_lum_sum / n
    a_lum = a_lum_sum / n
    lum_shift = abs(b_lum - a_lum)
    reasons: list[str] = []
    if lum_shift > 70.0:
        reasons.append(f"global brightness distortion between BEFORE ({b_lum:.1f}) and AFTER ({a_lum:.1f})")
    if changed_frac > 0.78:
        reasons.append(f"excessive global pixel diff ({changed_frac:.1%}) across unedited canvas")
    return {
        "ok": len(reasons) == 0,
        "reason": "; ".join(reasons),
        "changed_pixel_frac": round(changed_frac, 4),
        "before_mean_lum": round(b_lum, 1),
        "after_mean_lum": round(a_lum, 1),
        "lum_shift": round(lum_shift, 1),
    }


# ---------------------------------------------------------------------------
# PDF measurement (EX3 page size, EX4 embedded fonts, EX5 selectable text)
# ---------------------------------------------------------------------------

def _normalize_search(s: str) -> str:
    s = re.sub(r"[_^]\{([^}]+)\}", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _measure_pdf_raw_bytes(pdf_path: Path) -> dict[str, Any]:
    """Pure-Python fallback PDF inspector reading MediaBox, BaseFont/FontFile, and BT..ET text strings."""
    raw = pdf_path.read_bytes()
    if not raw.startswith(b"%PDF-"):
        return {"valid": False, "error": "invalid_pdf_header"}
    text_latin = raw.decode("latin-1", errors="ignore")

    w_mm = h_mm = 0.0
    m_mb = re.search(
        r"/MediaBox\s*\[\s*([-0-9.]+)\s+([-0-9.]+)\s+([-0-9.]+)\s+([-0-9.]+)\s*\]",
        text_latin,
    )
    if m_mb:
        x0, y0, x1, y1 = (float(m_mb.group(i)) for i in range(1, 5))
        w_mm = round(abs(x1 - x0) / PT_PER_MM, 2)
        h_mm = round(abs(y1 - y0) / PT_PER_MM, 2)

    has_font_stream = bool(re.search(r"/FontFile[23]?\b", text_latin))
    font_names = sorted(set(re.findall(r"/BaseFont\s*/([^\s/<>\[\]()]+)", text_latin)))
    fonts = [
        {
            "name": fn,
            "embedded": bool(re.match(r"^[A-Z]{6}\+", fn) or (has_font_stream and fn not in ("Helvetica", "Times-Roman", "Courier"))),
        }
        for fn in font_names
    ]

    def _extract_pdf_ops(stream_text: str) -> None:
        # 1. Literal strings in (...) Tj
        for m_str in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", stream_text):
            s = m_str.group(1).replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\").replace("\x00", "")
            if s.strip():
                extracted_chunks.append(s)
        # 2. Array strings in [...] TJ (used by matplotlib pdf.fonttype=42 and Chromium Skia)
        for m_arr in re.finditer(r"\[(.*?)\]\s*TJ", stream_text, flags=re.S):
            arr_s = m_arr.group(1)
            toks: list[str] = []
            for m_lit in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)|<([0-9A-Fa-f\s]+)>", arr_s):
                if m_lit.group(1) is not None:
                    toks.append(m_lit.group(1).replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\").replace("\x00", ""))
                elif m_lit.group(2) is not None:
                    hx = re.sub(r"\s+", "", m_lit.group(2))
                    if len(hx) >= 2 and len(hx) % 2 == 0:
                        try:
                            b = bytes.fromhex(hx)
                            toks.append(b.decode("utf-16-be", errors="ignore") if b"\x00" in b else b.decode("latin-1", errors="ignore"))
                        except Exception:
                            pass
            joined = "".join(toks).replace("\x00", "").strip()
            if joined:
                extracted_chunks.append(joined)
        # 3. Hex strings in <...> Tj
        for m_hex in re.finditer(r"<([0-9A-Fa-f\s]+)>\s*Tj", stream_text):
            hx = re.sub(r"\s+", "", m_hex.group(1))
            if len(hx) >= 2 and len(hx) % 2 == 0:
                try:
                    b = bytes.fromhex(hx)
                    s = (b.decode("utf-16-be", errors="ignore") if b"\x00" in b else b.decode("latin-1", errors="ignore")).replace("\x00", "")
                    if s.strip():
                        extracted_chunks.append(s)
                except Exception:
                    pass

    # Collect literal/array/hex strings inside uncompressed & Flate streams
    extracted_chunks: list[str] = []
    _extract_pdf_ops(text_latin)
    for m_st in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.S):
        blob = m_st.group(1)
        try:
            dec = zlib.decompress(blob).decode("latin-1", errors="ignore")
            _extract_pdf_ops(dec)
        except Exception:
            pass

    return {
        "valid": True,
        "page_width_mm": w_mm,
        "page_height_mm": h_mm,
        "fonts": fonts,
        "text": " ".join(extracted_chunks).strip(),
        "inspector": "pure-python",
    }


def measure_pdf(
    pdf_path: Path,
    *,
    expected_labels: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Measure PDF page dimensions (EX3), font embedding (EX4), and selectable text (EX5)."""
    if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
        return {
            "exists": False,
            "valid": False,
            "error": "file_missing",
            "page_width_mm": 0.0,
            "page_height_mm": 0.0,
            "fonts": [],
            "unembedded_fonts": [],
            "text_length": 0,
            "label_hits": {},
            "inspector": "none",
        }

    info: Optional[dict[str, Any]] = None

    # 1. PyMuPDF (most accurate font embedding + MediaBox + Unicode text extraction)
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        if doc.page_count > 0:
            page = doc[0]
            rect = page.rect
            w_mm = round(rect.width / PT_PER_MM, 2)
            h_mm = round(rect.height / PT_PER_MM, 2)
            raw_fonts = page.get_fonts(full=True)
            fonts: list[dict[str, Any]] = []
            for f in raw_fonts:
                xref = f[0]
                ext = f[1]
                ftype = f[2]
                name = str(f[3] or "")
                # Check if font descriptor references /FontFile, /FontFile2, /FontFile3 or subset prefix
                embedded = bool(re.match(r"^[A-Z]{6}\+", name)) or (ext not in ("", "n/a"))
                if not embedded and xref > 0:
                    try:
                        obj_str = doc.xref_object(xref)
                        if ftype == "Type3" and "/CharProcs" in obj_str:
                            embedded = True
                        elif "/FontFile" in obj_str or "/DescendantFonts" in obj_str:
                            # Inspect descendant/descriptor
                            m_desc = re.search(r"/FontDescriptor\s+(\d+)\s+0\s+R", obj_str)
                            if m_desc:
                                desc_str = doc.xref_object(int(m_desc.group(1)))
                                embedded = "/FontFile" in desc_str
                            elif "/FontFile" in obj_str:
                                embedded = True
                            elif "/DescendantFonts" in obj_str:
                                m_cid = re.search(r"/DescendantFonts\s*\[\s*(\d+)\s+0\s+R", obj_str)
                                if m_cid:
                                    cid_str = doc.xref_object(int(m_cid.group(1)))
                                    m_fd = re.search(r"/FontDescriptor\s+(\d+)\s+0\s+R", cid_str)
                                    if m_fd:
                                        embedded = "/FontFile" in doc.xref_object(int(m_fd.group(1)))
                    except Exception:
                        pass
                fonts.append({"name": name, "type": ftype, "embedded": embedded})
            text = page.get_text("text") or ""
            info = {
                "valid": True,
                "page_width_mm": w_mm,
                "page_height_mm": h_mm,
                "fonts": fonts,
                "text": text,
                "inspector": "pymupdf",
            }
        doc.close()
    except Exception:
        info = None

    def _parse_pdffonts(p_path: Path) -> list[dict[str, Any]]:
        out_f: list[dict[str, Any]] = []
        if not shutil.which("pdffonts"):
            return out_f
        try:
            pr = subprocess.run(
                ["pdffonts", str(p_path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
            for ln in pr.stdout.splitlines()[2:]:
                # Parse from the right so multi-word types ('CID TrueType', 'CID Type 0C') never shift column indices
                m_f = re.search(r"\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", ln, flags=re.I)
                if m_f:
                    fname = ln.strip().split()[0] if ln.strip() else ""
                    if fname:
                        is_t3 = bool(re.search(r"\bType\s*3\b", ln, flags=re.I))
                        out_f.append({"name": fname, "embedded": (m_f.group(1).lower() == "yes") or is_t3})
        except Exception:
            pass
        return out_f

    # 2. Fallback: pypdf + pdffonts
    if info is None:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(pdf_path))
            page = reader.pages[0]
            w_mm = round(float(page.mediabox.width) / PT_PER_MM, 2)
            h_mm = round(float(page.mediabox.height) / PT_PER_MM, 2)
            text = page.extract_text() or ""
            fonts = _parse_pdffonts(pdf_path)
            if not fonts:
                raw_info = _measure_pdf_raw_bytes(pdf_path)
                fonts = raw_info.get("fonts", [])
            info = {
                "valid": True,
                "page_width_mm": w_mm,
                "page_height_mm": h_mm,
                "fonts": fonts,
                "text": text,
                "inspector": "pypdf",
            }
        except Exception:
            info = None

    # 3. Fallback: poppler CLI tools (pdftotext + pdffonts + pdfinfo) independent of pypdf
    if info is None and (shutil.which("pdftotext") or shutil.which("pdffonts")):
        try:
            raw_info = _measure_pdf_raw_bytes(pdf_path)
            w_mm = raw_info.get("page_width_mm", 0.0)
            h_mm = raw_info.get("page_height_mm", 0.0)
            if shutil.which("pdfinfo"):
                pi = subprocess.run(
                    ["pdfinfo", str(pdf_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                )
                m_sz = re.search(r"Page size:\s*([0-9.]+)\s*x\s*([0-9.]+)\s*pts", pi.stdout)
                if m_sz:
                    w_mm = round(float(m_sz.group(1)) / PT_PER_MM, 2)
                    h_mm = round(float(m_sz.group(2)) / PT_PER_MM, 2)
            text = ""
            if shutil.which("pdftotext"):
                pt = subprocess.run(
                    ["pdftotext", str(pdf_path), "-"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                )
                if pt.returncode == 0:
                    text = pt.stdout or ""
            fonts = _parse_pdffonts(pdf_path) or raw_info.get("fonts", [])
            if raw_info.get("valid"):
                info = {
                    "valid": True,
                    "page_width_mm": w_mm,
                    "page_height_mm": h_mm,
                    "fonts": fonts,
                    "text": text or raw_info.get("text", ""),
                    "inspector": "poppler-cli",
                }
        except Exception:
            info = None

    if info is None:
        info = _measure_pdf_raw_bytes(pdf_path)

    text_norm = _normalize_search(info.get("text", ""))
    compact_pdf = re.sub(r"[\s\-_/]+", "", text_norm)
    label_hits: dict[str, bool] = {}
    if expected_labels:
        for eid, lbl in expected_labels.items():
            lnorm = _normalize_search(lbl)
            if not lnorm:
                label_hits[eid] = True
                continue
            # Check primary line/token presence in extracted PDF text
            first_line = lnorm.split("\n")[0].strip()
            compact_lbl = re.sub(r"[\s\-_/]+", "", first_line)
            hit = (first_line in text_norm) or (len(compact_lbl) >= 2 and compact_lbl in compact_pdf)
            if not hit:
                toks = [t for t in re.findall(r"[a-z0-9\u4e00-\u9fff]+", first_line) if len(t) >= 2]
                hit = bool(toks) and all((t in text_norm or t in compact_pdf) for t in toks[:3])
            label_hits[eid] = hit

    fonts_list = info.get("fonts", [])
    unembedded = [f["name"] for f in fonts_list if not f.get("embedded")]

    return {
        "exists": True,
        "valid": bool(info.get("valid")),
        "page_width_mm": info.get("page_width_mm", 0.0),
        "page_height_mm": info.get("page_height_mm", 0.0),
        "fonts": fonts_list,
        "unembedded_fonts": unembedded,
        "text_length": len(info.get("text", "").strip()),
        "label_hits": label_hits,
        "inspector": info.get("inspector", "unknown"),
    }


# ---------------------------------------------------------------------------
# SVG editability measurement (ED1-ED4)
# ---------------------------------------------------------------------------

def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_svg_len_mm(val: str) -> Optional[float]:
    if not val:
        return None
    m = re.match(r"^\s*([0-9.]+)\s*(mm|cm|in|pt|px)?\s*$", val.strip())
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "px").lower()
    if unit == "mm":
        return num
    if unit == "cm":
        return num * 10.0
    if unit == "in":
        return num * MM_PER_INCH
    if unit == "pt":
        return num / PT_PER_MM
    return num * MM_PER_INCH / 96.0


def measure_svg(svg_path: Path, *, require_standard_layers: bool = True) -> dict[str, Any]:
    """Inspect SVG for live text (ED1), unique IDs (ED2), layers (ED3), and raster <image> (ED4)."""
    if not svg_path.is_file() or svg_path.stat().st_size == 0:
        return {
            "exists": False,
            "valid": False,
            "live_text_count": 0,
            "unique_ids": False,
            "duplicate_ids": [],
            "layers": [],
            "missing_layers": [],
            "raster_image_count": 0,
            "width_mm": None,
            "height_mm": None,
        }

    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
    except Exception as exc:
        return {
            "exists": True,
            "valid": False,
            "error": str(exc),
            "live_text_count": 0,
            "unique_ids": False,
            "duplicate_ids": [],
            "layers": [],
            "missing_layers": [],
            "raster_image_count": 0,
            "width_mm": None,
            "height_mm": None,
        }

    ids_seen: set[str] = set()
    dup_ids: list[str] = []
    live_text = 0
    raster_images = 0
    top_layers: list[str] = []
    group_count = 0

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        eid = elem.attrib.get("id")
        if eid:
            if eid in ids_seen:
                dup_ids.append(eid)
            ids_seen.add(eid)
        if tag == "text":
            txt = "".join(elem.itertext()).strip()
            if txt:
                live_text += 1
        elif tag == "image":
            raster_images += 1
        elif tag == "g":
            group_count += 1

    for child in list(root):
        if _local_tag(child.tag) == "g" and child.attrib.get("id"):
            top_layers.append(child.attrib["id"])

    required_layers = (
        ["layer-background", "layer-groups", "layer-nodes", "layer-edges", "layer-annotations"]
        if require_standard_layers
        else []
    )
    missing_layers = [ly for ly in required_layers if ly not in top_layers]

    w_mm = _parse_svg_len_mm(root.attrib.get("width", ""))
    h_mm = _parse_svg_len_mm(root.attrib.get("height", ""))
    if (w_mm is None or h_mm is None) and root.attrib.get("viewBox"):
        vb = [float(x) for x in re.split(r"[\s,]+", root.attrib["viewBox"].strip()) if x]
        if len(vb) == 4:
            # Our viewBox is in pt when width/height are mm; fallback assumes px=96dpi
            w_mm = w_mm or round(vb[2] / PT_PER_MM, 2)
            h_mm = h_mm or round(vb[3] / PT_PER_MM, 2)

    return {
        "exists": True,
        "valid": True,
        "live_text_count": live_text,
        "total_ids": len(ids_seen),
        "unique_ids": len(dup_ids) == 0 and len(ids_seen) > 0,
        "duplicate_ids": dup_ids,
        "layers": top_layers,
        "group_count": group_count,
        "missing_layers": missing_layers,
        "raster_image_count": raster_images,
        "width_mm": round(w_mm, 2) if w_mm is not None else None,
        "height_mm": round(h_mm, 2) if h_mm is not None else None,
    }


# ---------------------------------------------------------------------------
# Compliance profile (LY1-LY7, ED1-ED4, EX1-EX7) with target provenance
# ---------------------------------------------------------------------------

def build_compliance_checks(
    *,
    svg_info: dict[str, Any],
    png_info: Optional[dict[str, Any]],
    pdf_info: Optional[dict[str, Any]],
    layout: Optional[FigureLayout] = None,
    requested_formats: Optional[list[str]] = None,
    requested_color_mode: str = "RGB",
    target_dpi: int = 300,
    target_width_mm: Optional[float] = None,
    target_max_height_mm: Optional[float] = None,
    max_height_explicit: Optional[bool] = None,
    target_min_font_pt: float = 5.0,
    target_min_stroke_pt: float = 0.5,
    target_source: str = "default",
    format_paths: Optional[dict[str, Path]] = None,
    png_degraded: bool = False,
    pdf_degraded: bool = False,
    orig_duplicate_ids: Optional[set[str]] = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Optional[bool]]]]:
    """Produce structured LY1-LY7, ED1-ED4, EX1-EX7 compliance checks and per-element export_check."""
    checks: list[dict[str, Any]] = []
    req_fmts = [f.lower() for f in (requested_formats or ["svg", "png", "pdf"])]
    fpaths = format_paths or {}

    # --- Layout checks LY1-LY7 ---
    if layout is not None:
        m = layout.metrics
        ly1_hard_ok = (
            m.node_overlaps == 0
            and m.group_overlaps == 0
            and m.label_overlaps == 0
            and m.label_node_overlaps == 0
        )
        ly1_verdict = (
            "pass"
            if (ly1_hard_ok and m.label_other_edge_crossings == 0 and m.label_group_border_overlaps == 0)
            else ("warn" if ly1_hard_ok else "fail")
        )
        _nov_ids = list(getattr(m, "node_overlap_ids", None) or [])
        _gov_ids = list(getattr(m, "group_overlap_ids", None) or [])
        _ly1_extra = ""
        if _nov_ids:
            _ly1_extra += f" node_pairs={_nov_ids[:4]}"
        if _gov_ids:
            _ly1_extra += f" group_pairs={_gov_ids[:4]}"
        checks.append({
            "id": "LY1", "target": "zero node, group, or edge-label overlap or foreign-edge label crossing", "target_source": target_source,
            "method": "layout_geometry", "expected": "0 overlaps, 0 label-to-other-edge crossings",
            "observed": (
                f"node_overlaps={m.node_overlaps}, group_overlaps={m.group_overlaps}, "
                f"label_overlaps={m.label_overlaps}, label_node_overlaps={m.label_node_overlaps}, "
                f"label_other_edge_crossings={m.label_other_edge_crossings}, "
                f"label_group_border_overlaps={m.label_group_border_overlaps}, "
                f"label_max_drift_pt={m.label_max_drift_pt:.1f}{_ly1_extra}"
            ),
            "verdict": ly1_verdict,
        })
        _ov_ids = list(getattr(m, "overflow_ids", None) or [])
        checks.append({
            "id": "LY2", "target": "zero text overflow outside boxes", "target_source": target_source,
            "method": "layout_typography", "expected": "0 overflows",
            "observed": f"text_overflows={m.text_overflows}" + (f" ({', '.join(_ov_ids[:4])})" if _ov_ids else ""),
            "verdict": "pass" if m.text_overflows == 0 else "fail",
        })
        _etn_ids = list(getattr(m, "edge_thru_node_ids", None) or [])
        checks.append({
            "id": "LY3", "target": "zero edges passing through nodes", "target_source": target_source,
            "method": "edge_segment_intersection", "expected": "0 edges_through_nodes",
            "observed": f"edges_through_nodes={m.edges_through_nodes}" + (f" ({', '.join(_etn_ids[:4])})" if _etn_ids else ""),
            "verdict": "pass" if m.edges_through_nodes == 0 else "fail",
        })
        ly4_verdict = "pass" if m.edge_crossings <= 2 else "warn"
        checks.append({
            "id": "LY4", "target": "minimal edge crossings (advisory on dense mechanisms)", "target_source": target_source,
            "method": "segment_crossing_count", "expected": "<=2 ideal (warn above 2)",
            "observed": f"edge_crossings={m.edge_crossings}",
            "verdict": ly4_verdict,
        })
        _bv_ids = list(getattr(m, "bounds_violation_ids", None) or [])
        checks.append({
            "id": "LY5", "target": "all elements inside canvas bounds", "target_source": target_source,
            "method": "canvas_bounds_check", "expected": "0 bounds_violations",
            "observed": f"bounds_violations={m.bounds_violations}" + (f" ({', '.join(_bv_ids[:4])})" if _bv_ids else ""),
            "verdict": "pass" if m.bounds_violations == 0 else "fail",
        })
        print_scale = (
            min(1.0, float(target_width_mm) / float(layout.width_mm))
            if (target_width_mm and target_width_mm > 10.0 and layout.width_mm > 0)
            else 1.0
        )
        eff_min_font = m.min_font_pt * print_scale
        eff_min_stroke = m.min_stroke_pt * print_scale
        font_obs = (
            f"{eff_min_font:.2f} pt"
            if print_scale >= 0.995
            else f"{eff_min_font:.2f} pt printed ({m.min_font_pt:.2f} pt raw * {print_scale:.2f}x fit to {target_width_mm:.0f}mm)"
        )
        stroke_obs = (
            f"{eff_min_stroke:.2f} pt"
            if print_scale >= 0.995
            else f"{eff_min_stroke:.2f} pt printed ({m.min_stroke_pt:.2f} pt raw * {print_scale:.2f}x)"
        )
        checks.append({
            "id": "LY6", "target": f"smallest printed font >= {target_min_font_pt} pt", "target_source": target_source,
            "method": "layout_font_audit", "expected": f">= {target_min_font_pt} pt",
            "observed": font_obs,
            "verdict": "pass" if eff_min_font >= target_min_font_pt - 0.05 else "fail",
        })
        checks.append({
            "id": "LY7", "target": f"thinnest printed stroke >= {target_min_stroke_pt} pt", "target_source": target_source,
            "method": "layout_stroke_audit", "expected": f">= {target_min_stroke_pt} pt",
            "observed": stroke_obs,
            "verdict": "pass" if eff_min_stroke >= target_min_stroke_pt - 0.01 else "fail",
        })
        checks.append({
            "id": "LY8", "target": "zero disconnected orphan nodes in mechanism/workflow diagram", "target_source": target_source,
            "method": "layout_connectivity_audit", "expected": "0 orphan nodes",
            "observed": "0 orphans" if m.orphan_nodes == 0 else f"orphan_nodes={m.orphan_nodes}: {m.orphan_node_ids[:6]}",
            "verdict": "pass" if m.orphan_nodes == 0 else "fail",
        })
        _eh_ids = list(getattr(m, "edge_thru_header_ids", None) or [])
        checks.append({
            "id": "LY9", "target": "zero edges crossing group header text", "target_source": target_source,
            "method": "layout_header_clearance_audit", "expected": "0 header collisions",
            "observed": f"edges_through_group_headers={m.edges_through_group_headers}" + (f" ({', '.join(_eh_ids[:4])})" if _eh_ids else ""),
            "verdict": "pass" if m.edges_through_group_headers == 0 else "fail",
        })
        sq_ids = list(getattr(m, "squished_arrowhead_ids", None) or [])
        ly10_obs = (
            f"squished_arrowheads={m.squished_arrowheads}"
            if not sq_ids
            else f"squished_arrowheads={m.squished_arrowheads} ({', '.join(sq_ids[:6])})"
        )
        checks.append({
            "id": "LY10", "target": "zero squished arrowheads on bent orthogonal edges (>= 11.5 pt lead-in)", "target_source": target_source,
            "method": "layout_arrowhead_standoff_audit", "expected": "0 squished arrowheads",
            "observed": ly10_obs,
            "verdict": "pass" if m.squished_arrowheads == 0 else "fail",
        })
        # SC1: Scale-ratio honesty check for structure/proportional figures
        cap_low = " ".join(layout.caption_lines).lower()
        claims_prop = (layout.ledger.figure.scale == "proportional") or ("proportional" in cap_low)
        if layout.scale_true_ratio > 0 and claims_prop:
            sc1_ok = layout.scale_distortion <= 1.5
            checks.append({
                "id": "SC1",
                "target": "proportional scale claim agrees with rendered geometry",
                "target_source": target_source,
                "method": "layout_scale_ratio_audit",
                "expected": "distortion <= 1.5x or scale=none with 'not to scale'",
                "observed": (
                    f"true={layout.scale_true_ratio:.2f}:1 drawn={layout.scale_drawn_ratio:.2f}:1 "
                    f"(distortion={layout.scale_distortion:.2f}x)"
                ),
                "verdict": "pass" if sc1_ok else "fail",
            })

    # --- SVG Editability checks ED1-ED4 ---
    if not svg_info.get("exists") or not svg_info.get("valid"):
        for cid, tgt in (
            ("ED1", "live SVG text elements"),
            ("ED2", "unique element IDs"),
            ("ED3", "semantic SVG layers"),
            ("ED4", "no raster-only <image> output"),
        ):
            checks.append({
                "id": cid, "target": tgt, "target_source": target_source,
                "method": "svg_xml_parse", "expected": "valid editable SVG",
                "observed": svg_info.get("error", "svg_missing"),
                "verdict": "fail",
            })
    else:
        checks.append({
            "id": "ED1", "target": "live SVG text elements", "target_source": target_source,
            "method": "svg_xml_parse", "expected": ">=1 live <text>",
            "observed": f"{svg_info['live_text_count']} live <text> elements",
            "verdict": "pass" if svg_info["live_text_count"] >= 1 else "fail",
        })
        dup_list = list(svg_info.get("duplicate_ids") or [])
        orig_dups = set(orig_duplicate_ids or ())
        new_dups = [d for d in dup_list if d not in orig_dups]
        if svg_info["unique_ids"]:
            ed2_verdict = "pass"
            n_ids = int(svg_info.get("total_ids") or svg_info.get("id_count") or 0)
            ed2_obs = f"{n_ids} unique IDs (0 duplicates)" if n_ids > 0 else "0 duplicate IDs"
        elif orig_dups and not new_dups:
            ed2_verdict = "warn"
            ed2_obs = f"0 new duplicates (pre-existing untouched author duplicates={dup_list[:5]})"
        else:
            ed2_verdict = "fail"
            ed2_obs = f"duplicates={new_dups[:5] if new_dups else dup_list[:5]}"
        checks.append({
            "id": "ED2", "target": "unique element IDs", "target_source": target_source,
            "method": "svg_xml_parse", "expected": "0 duplicate IDs",
            "observed": ed2_obs,
            "verdict": ed2_verdict,
        })
        checks.append({
            "id": "ED3", "target": "semantic SVG layers", "target_source": target_source,
            "method": "svg_xml_parse", "expected": "required layers present",
            "observed": f"layers={svg_info['layers']}" if not svg_info["missing_layers"] else f"missing={svg_info['missing_layers']}",
            "verdict": "pass" if not svg_info["missing_layers"] else "fail",
        })
        checks.append({
            "id": "ED4", "target": "no raster-only <image> output", "target_source": target_source,
            "method": "svg_xml_parse", "expected": "0 <image> elements",
            "observed": f"raster_images={svg_info['raster_image_count']}",
            "verdict": "pass" if svg_info["raster_image_count"] == 0 else "fail",
        })

    # --- Export checks EX1-EX7 ---
    nat_w_mm = (layout.width_mm if layout else None) or svg_info.get("width_mm")
    nat_h_mm = (layout.height_mm if layout else None) or svg_info.get("height_mm")
    if target_width_mm is not None and target_width_mm > 10.0:
        w_mm_ref: Optional[float] = float(target_width_mm)
        h_mm_ref: Optional[float] = (
            round(float(target_width_mm) * (float(nat_h_mm) / float(nat_w_mm)), 2)
            if (nat_w_mm and nat_h_mm and float(nat_w_mm) > 0)
            else nat_h_mm
        )
    else:
        w_mm_ref = nat_w_mm
        h_mm_ref = nat_h_mm

    if png_info and png_info.get("valid"):
        dpi_obs = png_info.get("dpi_x") or png_info.get("effective_dpi") or 0.0
        min_px_w = int(math.floor((w_mm_ref / MM_PER_INCH) * target_dpi * 0.94)) if w_mm_ref else 1
        ex1_ok = (dpi_obs >= target_dpi - 1.0) and (png_info["width_px"] >= min_px_w)
        checks.append({
            "id": "EX1", "target": f"PNG pixel size & DPI >= {target_dpi}", "target_source": target_source,
            "method": "png_ihdr_phys", "expected": f">= {target_dpi} DPI, width >= {min_px_w}px",
            "observed": f"{png_info['width_px']}x{png_info['height_px']}px, dpi={dpi_obs}{' (degraded)' if png_degraded else ''}",
            "verdict": ("warn" if png_degraded else "pass") if ex1_ok else "fail",
        })
        miss_ink = png_info.get("missing_ink_ids") or []
        corrupt_blk = bool(png_info.get("corrupt_black"))
        ex2_ok = (not png_info.get("blank")) and (not corrupt_blk) and (len(miss_ink) == 0)
        n_box_ink = len(png_info.get("label_ink") or png_info.get("box_ink") or {})
        blk_f = float(png_info.get("black_frac", 0.0) or 0.0)
        ex2_ok_obs = (
            f"{n_box_ink} label boxes inked (black_frac={blk_f:.1%})"
            if n_box_ink > 0
            else f"non-blank canvas (black_frac={blk_f:.1%})"
        )
        checks.append({
            "id": "EX2", "target": "PNG ink present inside every label box and non-corrupt render", "target_source": target_source,
            "method": f"png_pixel_scan({png_info.get('decoder')})", "expected": "non-blank, non-black-corrupt, 0 empty label boxes",
            "observed": ex2_ok_obs if ex2_ok else (
                f"corrupt/all-black PNG (black_frac={png_info.get('black_frac', 1.0):.1%})" if corrupt_blk else (
                    "blank PNG canvas" if png_info.get("blank") else f"missing ink in {miss_ink[:6]}"
                )
            ),
            "verdict": "pass" if ex2_ok else "fail",
        })
    else:
        checks.append({
            "id": "EX1", "target": f"PNG pixel size & DPI >= {target_dpi}", "target_source": target_source,
            "method": "png_ihdr_phys", "expected": f">= {target_dpi} DPI",
            "observed": "PNG not produced",
            "verdict": "fail" if "png" in req_fmts else "not_run",
        })
        checks.append({
            "id": "EX2", "target": "PNG ink present inside every label box", "target_source": target_source,
            "method": "png_pixel_scan", "expected": "non-blank, 0 empty label boxes",
            "observed": "skipped: PNG not produced",
            "verdict": "not_run",
        })

    if pdf_info and pdf_info.get("valid"):
        pw, ph = pdf_info.get("page_width_mm", 0.0), pdf_info.get("page_height_mm", 0.0)
        size_ok = pw > 10.0 and ph > 10.0
        if target_width_mm is not None and target_width_mm > 10.0:
            # Strict workorder/preset physical page width audit (must not exceed target width)
            size_ok = size_ok and abs(pw - float(target_width_mm)) <= max(4.0, float(target_width_mm) * 0.06)
            if h_mm_ref:
                size_ok = size_ok and abs(ph - h_mm_ref) <= max(5.0, h_mm_ref * 0.08)
        elif w_mm_ref and h_mm_ref:
            size_ok = size_ok and abs(pw - w_mm_ref) <= max(4.0, w_mm_ref * 0.06) and abs(ph - h_mm_ref) <= max(4.0, h_mm_ref * 0.06)
        ex3_verdict = "pass" if size_ok else "fail"
        ex3_obs = f"{pw:.1f}x{ph:.1f} mm"
        max_h_lim = float(target_max_height_mm) if (target_max_height_mm and target_max_height_mm > 20.0) else (247.0 if (target_width_mm and target_width_mm >= 140.0) else None)
        if max_h_lim is not None and ph > max_h_lim:
            is_explicit_h = (max_height_explicit is None) or bool(max_height_explicit)
            # Hard-fail EX3 when an explicit workorder max_height_mm is exceeded by > 2 mm;
            # journal-preset defaults (max_height_explicit=False) warn on tall multi-stage layouts.
            if target_max_height_mm and is_explicit_h and ph > max_h_lim + 2.0:
                ex3_obs += f" (exceeds workorder max_height {max_h_lim:.0f} mm)"
                ex3_verdict = "fail"
            else:
                ex3_obs += f" (exceeds preset advisory max_height {max_h_lim:.0f} mm)"
                if ex3_verdict == "pass":
                    ex3_verdict = "warn"
        checks.append({
            "id": "EX3", "target": "PDF page dimensions match workorder/journal width & max height", "target_source": target_source,
            "method": f"pdf_mediabox({pdf_info.get('inspector')})",
            "expected": f"{w_mm_ref:.1f}x{h_mm_ref:.1f} mm" if (w_mm_ref and h_mm_ref) else ">10x10 mm",
            "observed": ex3_obs,
            "verdict": ex3_verdict,
        })
        unemb = pdf_info.get("unembedded_fonts") or []
        fonts_present = len(pdf_info.get("fonts") or []) > 0
        ex4_ok = fonts_present and (len(unemb) == 0)
        checks.append({
            "id": "EX4", "target": "PDF fonts embedded", "target_source": target_source,
            "method": f"pdf_font_audit({pdf_info.get('inspector')})", "expected": "all fonts embedded",
            "observed": (
                f"{len(pdf_info['fonts'])} fonts embedded"
                if ex4_ok
                else (f"unembedded={unemb[:5]}" if unemb else "no fonts detected in PDF")
            ),
            "verdict": "pass" if ex4_ok else "fail",
        })
        ex5_ok = pdf_info.get("text_length", 0) > 0
        checks.append({
            "id": "EX5", "target": "PDF has selectable text layer", "target_source": target_source,
            "method": f"pdf_text_extract({pdf_info.get('inspector')})", "expected": "selectable text > 0 chars",
            "observed": f"{pdf_info.get('text_length', 0)} chars extracted{' (degraded)' if pdf_degraded else ''}",
            "verdict": ("warn" if pdf_degraded else "pass") if ex5_ok else "fail",
        })
    else:
        for cid, tgt in (
            ("EX3", "PDF page dimensions match figure"),
            ("EX4", "PDF fonts embedded"),
            ("EX5", "PDF has selectable text layer"),
        ):
            checks.append({
                "id": cid, "target": tgt, "target_source": target_source,
                "method": "pdf_inspect", "expected": "valid PDF",
                "observed": "skipped: PDF not produced",
                "verdict": "not_run",
            })

    cmyk_req = requested_color_mode.upper() == "CMYK"
    checks.append({
        "id": "EX6", "target": "color mode declared honestly", "target_source": target_source,
        "method": "color_profile_check", "expected": requested_color_mode.upper(),
        "observed": "RGB (CMYK out of scope; convert in prepress)" if cmyk_req else "RGB",
        "verdict": "warn" if cmyk_req else "pass",
    })

    missing_fmts = [
        fmt for fmt in req_fmts
        if fmt not in fpaths or not fpaths[fmt].is_file() or fpaths[fmt].stat().st_size == 0
    ]
    checks.append({
        "id": "EX7", "target": f"requested formats exist ({','.join(req_fmts)})", "target_source": target_source,
        "method": "output_file_check", "expected": ", ".join(req_fmts),
        "observed": f"{len(req_fmts)}/{len(req_fmts)} formats present ({', '.join(req_fmts)})" if not missing_fmts else f"missing={missing_fmts}",
        "verdict": "pass" if not missing_fmts else "fail",
    })

    # Per-element export_check map for content_map (AC12, DF6)
    per_elem: dict[str, dict[str, Optional[bool]]] = {}
    png_ink_map = (png_info or {}).get("label_ink") or {}
    pdf_hit_map = (pdf_info or {}).get("label_hits") or {}
    all_eids = sorted(set(png_ink_map.keys()) | set(pdf_hit_map.keys()))
    for eid in all_eids:
        per_elem[eid] = {
            "pdf_text_found": pdf_hit_map.get(eid),
            "png_ink_present": png_ink_map.get(eid),
        }

    return checks, per_elem

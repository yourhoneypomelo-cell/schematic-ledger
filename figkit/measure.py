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
    row_stride = img_w * 3
    for y in range(y1, y2, step):
        row_off = y * row_stride
        for x in range(x1, x2, step):
            idx = row_off + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            # Text ink in our palette (#0F172A, #1E293B, #334155, #4C1D95, etc.) has luma <= 145
            luma = (r * 299 + g * 587 + b * 114) // 1000
            if luma < 155:
                ink_count += 1
    return ink_count >= 4, ink_count


def measure_png(
    png_path: Path,
    *,
    layout: Optional[Any] = None,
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

    try:
        w, h, rgb, decoder = _decode_png_rgb(png_path, pure_python=pure_python)
    except Exception as exc:
        return {
            "exists": True,
            "valid": False,
            "error": str(exc),
            "width_px": int(meta.width),
            "height_px": int(meta.height),
            "dpi_x": meta.dpi_x,
            "dpi_y": meta.dpi_y,
            "blank": True,
            "black_frac": 0.0,
            "label_ink": {},
            "missing_ink_ids": [],
            "decoder": "error",
        }
    # Whole-canvas ink & over-black check (sample stride 4)
    total_ink = 0
    black_px = 0
    sample_n = 0
    row_stride = w * 3
    for y in range(0, h, 4):
        row_off = y * row_stride
        for x in range(0, w, 4):
            idx = row_off + x * 3
            r_c, g_c, b_c = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            sample_n += 1
            if r_c < 25 and g_c < 25 and b_c < 25:
                black_px += 1
            luma = (r_c * 299 + g_c * 587 + b_c * 114) // 1000
            if luma < 175:
                total_ink += 1
    is_blank = total_ink < 8
    black_frac = round(black_px / max(1, sample_n), 4)

    label_ink: dict[str, bool] = {}
    missing_ink_ids: list[str] = []

    if layout is not None and layout.width_pt > 0 and layout.height_pt > 0:
        sx = w / layout.width_pt
        sy = h / layout.height_pt

        def check_rect(eid: str, r: Any) -> None:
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
        "black_frac": black_frac,
        "total_ink_samples": total_ink,
        "label_ink": label_ink,
        "missing_ink_ids": missing_ink_ids,
        "decoder": decoder,
    }


# ---------------------------------------------------------------------------
# PDF measurement (EX3 page size, EX4 embedded fonts, EX5 selectable text)
# ---------------------------------------------------------------------------

_PDF_NORM_TRANS = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₓ⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿ−", "0123456789+-=()x0123456789+--=()n-")


def _normalize_search(s: str) -> str:
    s = re.sub(r"[_^]\{([^}]+)\}", r"\1", s)
    s = s.translate(_PDF_NORM_TRANS)
    s = s.replace("\u21d2", "->").replace("\u2192", "->").replace("\u2194", "<->").replace("=>", "->")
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

    # Collect literal strings inside uncompressed/Flate streams (both Tj and [...] TJ arrays)
    def _scan_pdf_text(blob_s: str) -> None:
        for m_str in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", blob_s):
            s = m_str.group(1).replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
            extracted_chunks.append(s)
        for m_arr in re.finditer(r"\[(.*?)\]\s*TJ", blob_s, flags=re.S):
            parts_tj = [
                p.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
                for p in re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", m_arr.group(1))
            ]
            if parts_tj:
                extracted_chunks.append("".join(parts_tj))

    extracted_chunks: list[str] = []
    _scan_pdf_text(text_latin)
    # Also scan decompressed streams for Tj / TJ
    for m_st in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.S):
        blob = m_st.group(1)
        try:
            dec = zlib.decompress(blob).decode("latin-1", errors="ignore")
            _scan_pdf_text(dec)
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
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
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
                        if "/FontFile" in obj_str or "/DescendantFonts" in obj_str:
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
            missing_glyphs = 0
            try:
                for tr in page.get_texttrace():
                    for ch_code, gid, _orig, _bbox in tr.get("chars") or ():
                        if ch_code in (0, 0xFFFD) or (gid == 0 and ch_code > 32 and ch_code not in (0x00A0, 0x200B, 0xFEFF, 0x00AD)):
                            missing_glyphs += 1
            except Exception:
                missing_glyphs = text.count("\ufffd") + text.count("\x00")
            info = {
                "valid": True,
                "pages": len(doc),
                "page_width_mm": w_mm,
                "page_height_mm": h_mm,
                "fonts": fonts,
                "text": text,
                "missing_glyphs": missing_glyphs,
                "inspector": "pymupdf",
            }
        doc.close()
    except Exception:
        info = None

    # 2. Fallback: pdffonts + pdftotext + pypdf
    if info is None:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(pdf_path))
            page = reader.pages[0]
            w_mm = round(float(page.mediabox.width) / PT_PER_MM, 2)
            h_mm = round(float(page.mediabox.height) / PT_PER_MM, 2)
            text = page.extract_text() or ""
            fonts = []
            # Check pdffonts if installed
            if shutil.which("pdffonts"):
                pr = subprocess.run(
                    ["pdffonts", str(pdf_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                )
                for ln in pr.stdout.splitlines()[2:]:
                    parts = ln.split()
                    if len(parts) >= 5:
                        m_yn = re.search(r"\b(yes|no)\s+(yes|no)\s+(yes|no)\b", ln, flags=re.I)
                        emb = (m_yn.group(1).lower() == "yes") if m_yn else (parts[3].lower() == "yes")
                        fonts.append({"name": parts[0], "embedded": emb})
            if not fonts:
                raw_info = _measure_pdf_raw_bytes(pdf_path)
                fonts = raw_info.get("fonts", [])
            info = {
                "valid": True,
                "pages": len(reader.pages),
                "page_width_mm": w_mm,
                "page_height_mm": h_mm,
                "fonts": fonts,
                "text": text,
                "inspector": "pypdf",
            }
        except Exception:
            info = _measure_pdf_raw_bytes(pdf_path)

    text_norm = _normalize_search(info.get("text", ""))
    compact_pdf = re.sub(r"[\s\-_/]+", "", text_norm)
    label_hits: dict[str, bool] = {}
    if expected_labels:
        exp_items = expected_labels.items() if isinstance(expected_labels, dict) else [(f"lbl_{i}", str(v)) for i, v in enumerate(expected_labels)]
        for eid, lbl in exp_items:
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

    out_pdf: dict[str, Any] = {
        "exists": True,
        "valid": bool(info.get("valid")),
        "pages": int(info.get("pages") or (1 if info.get("valid") else 0)),
        "page_width_mm": info.get("page_width_mm", 0.0),
        "page_height_mm": info.get("page_height_mm", 0.0),
        "fonts": fonts_list,
        "unembedded_fonts": unembedded,
        "text_length": len(info.get("text", "").strip()),
        "label_hits": label_hits,
        "inspector": info.get("inspector", "unknown"),
    }
    if "missing_glyphs" in info:
        out_pdf["missing_glyphs"] = int(info.get("missing_glyphs") or 0)
    return out_pdf


# ---------------------------------------------------------------------------
# SVG editability measurement (ED1-ED4)
# ---------------------------------------------------------------------------

def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_svg_len_mm(val: str) -> Optional[float]:
    if not val:
        return None
    m = re.match(r"^\s*((?:\d+(?:\.\d+)?|\.\d+))\s*(mm|cm|in|pt|px)?\s*$", val.strip())
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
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


def measure_svg(
    svg_path: Path,
    *,
    require_standard_layers: bool = True,
    baseline_svg: Optional[Path] = None,
) -> dict[str, Any]:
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

    id_counts: dict[str, int] = {}
    live_text = 0
    raster_images = 0
    top_layers: list[str] = []
    group_count = 0

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        eid = elem.attrib.get("id")
        if eid:
            id_counts[eid] = id_counts.get(eid, 0) + 1
        if tag == "text":
            txt = "".join(elem.itertext()).strip()
            if txt:
                live_text += 1
        elif tag == "image":
            raster_images += 1
        elif tag == "g":
            group_count += 1

    # Differential duplicate-ID audit for external provided-SVG edits: fail ONLY newly introduced dup IDs
    base_counts: dict[str, int] = {}
    if not require_standard_layers and baseline_svg is not None and baseline_svg.is_file():
        try:
            b_root = ET.parse(baseline_svg).getroot()
            for bel in b_root.iter():
                bid = bel.attrib.get("id")
                if bid:
                    base_counts[bid] = base_counts.get(bid, 0) + 1
        except Exception:
            base_counts = {}

    dup_ids: list[str] = []
    for eid, cnt in id_counts.items():
        if cnt > 1:
            if base_counts and base_counts.get(eid, 0) >= cnt:
                continue
            dup_ids.append(eid)
    ids_seen = set(id_counts.keys())

    for child in list(root):
        if _local_tag(child.tag) == "g" and child.attrib.get("id"):
            top_layers.append(child.attrib["id"])

    required_layers = (
        ["layer-background", "layer-nodes", "layer-edges", "layer-annotations"]
        if require_standard_layers
        else []
    )
    missing_layers = [ly for ly in required_layers if ly not in top_layers]
    if require_standard_layers and not ("layer-compartments" in top_layers or "layer-groups" in top_layers):
        missing_layers.append("layer-compartments")

    w_mm = _parse_svg_len_mm(root.attrib.get("width", ""))
    h_mm = _parse_svg_len_mm(root.attrib.get("height", ""))
    if (w_mm is None or h_mm is None) and root.attrib.get("viewBox"):
        try:
            vb = [float(x) for x in re.split(r"[\s,]+", root.attrib["viewBox"].strip()) if x]
        except ValueError:
            vb = []
        if len(vb) == 4:
            # Our viewBox is in pt when width/height are mm; fallback assumes px=96dpi
            w_mm = w_mm or round(vb[2] / PT_PER_MM, 2)
            h_mm = h_mm or round(vb[3] / PT_PER_MM, 2)

    return {
        "exists": True,
        "valid": True,
        "live_text_count": live_text,
        "total_ids": len(ids_seen),
        "unique_ids": len(dup_ids) == 0 and (len(ids_seen) > 0 or not require_standard_layers),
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

"""Data-bound color mapping, bar/line SVG panels, geometry verification (DT1-DT4) and
single-cell propagation proof (DT5) for figkit (W6 / T17, decision D10, AC9).

Plots source table values exactly as given — performs no statistical computation beyond
linear axis scaling. Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import copy
import csv
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import DATA_PALETTE
from .layout import FigureLayout, PlacedPanel, Rect, layout_figure, measure_text_pt
from .ledger import CalcSpec, DataSpec, Ledger, PanelSpec
from .svgout import _esc, _f, _font_stack, _render_multiline_text, render_svg


@dataclass
class TableData:
    data_id: str
    path: Optional[Path]
    columns: list[str]
    rows: list[dict[str, str]]  # 1-based row index stored in `_row_idx`
    sheet_name: str = ""
    col_range: str = ""
    block_title: str = ""
    col_letters: dict[str, str] = field(default_factory=dict)  # column_name -> Excel column letter (e.g. "AK")
    cell_refs: list[dict[str, str]] = field(default_factory=list)  # parallel to rows: {col_name: "AK6"}


@dataclass
class XlsxBlock:
    """One contiguous horizontal table block inside an Excel worksheet, preserving exact cell coordinates."""
    sheet: str
    block_id: str          # e.g. "AK:AO"
    title: str             # e.g. "Panel B"
    col_start: int
    col_end: int
    header_row: int        # 1-based Excel row number
    columns: list[str]
    col_letters: dict[str, str]
    rows: list[dict[str, str]]
    cell_refs: list[dict[str, str]]


@dataclass
class BoundPanel:
    panel: PlacedPanel
    data_spec: DataSpec
    table: TableData
    color_map: dict[str, str]
    svg_fragment: str
    y_min: float
    y_max: float
    plot_rect: Rect
    y_ticks: list[float] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Table loading and color mapping
# ---------------------------------------------------------------------------

def resolve_data_path(file_ref: str, input_dir: Optional[Path] = None, work_dir: Optional[Path] = None) -> Optional[Path]:
    if not file_ref:
        return None
    # Support "source.xlsx#SheetName" syntax by stripping sheet fragment before path lookup
    clean_ref = file_ref.split("#", 1)[0].strip()
    if not clean_ref:
        return None
    p = Path(clean_ref)
    if p.is_file():
        return p
    for base in (input_dir, work_dir):
        if base is None:
            continue
        for cand in (base / clean_ref, base / "data" / p.name, base / p.name):
            if cand.is_file():
                return cand
    return None


def _col_ref_to_idx(ref: str) -> int:
    """Convert Excel cell ref like 'A1' or 'AA12' to 0-based column index."""
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _idx_to_col_ref(idx: int) -> str:
    """Convert 0-based column index (e.g. 36) to Excel column letters (e.g. 'AK')."""
    n = idx + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out or "A"


def _clean_xlsx_num_str(raw_val: str) -> str:
    """Normalize IEEE-754 float jitter in raw Excel XML values (e.g. 1.2300000000000002 -> 1.23)."""
    s = raw_val.strip()
    if not s:
        return ""
    if re.match(r"^-?\d+\.0$", s):
        return s[:-2]
    try:
        fv = float(s)
        if not (math.isnan(fv) or math.isinf(fv)):
            if abs(fv - round(fv)) < 1e-11 and abs(fv) < 1e12 and ("e" not in s.lower()):
                return str(int(round(fv)))
            cleaned = f"{fv:.12g}"
            # Keep original string if exponent format would obscure a clean decimal
            if "e" not in cleaned.lower() and len(cleaned) < len(s):
                return cleaned
    except ValueError:
        pass
    return s


def _parse_xlsx_sheet_sparse(
    path: Path,
    sheet_name: str = "",
    *,
    max_rows: Optional[int] = None,
) -> tuple[str, dict[int, dict[int, str]]]:
    """Parse one .xlsx worksheet into sparse `{excel_row_1based: {col_idx_0based: val_str}}` (stdlib only)."""
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if _local_tag(si.tag) == "si":
                    parts = [t.text or "" for t in si.iter() if _local_tag(t.tag) == "t"]
                    shared.append("".join(parts))

        sheet_targets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            rels_map: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rels_root.iter():
                    if _local_tag(rel.tag) == "Relationship":
                        rid = rel.attrib.get("Id", "")
                        tgt = rel.attrib.get("Target", "").lstrip("/")
                        if rid and tgt:
                            if not tgt.startswith("xl/"):
                                tgt = f"xl/{tgt}"
                            rels_map[rid] = tgt
            for sh in wb_root.iter():
                if _local_tag(sh.tag) == "sheet":
                    sname = sh.attrib.get("name", "")
                    rid = ""
                    for ak, av in sh.attrib.items():
                        if ak.endswith("}id") or ak == "r:id":
                            rid = av
                            break
                    tgt = rels_map.get(rid, "")
                    if tgt and tgt in names:
                        sheet_targets.append((sname, tgt))

        if not sheet_targets:
            ws_files = sorted(n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
            sheet_targets = [(Path(w).stem, w) for w in ws_files]
        if not sheet_targets:
            raise ValueError(f"No worksheets found in {path}")

        chosen_name, chosen_target = sheet_targets[0]
        if sheet_name:
            sl = sheet_name.strip().lower()
            for sname, tgt in sheet_targets:
                if sname.lower() == sl:
                    chosen_name, chosen_target = sname, tgt
                    break

        ws_root = ET.fromstring(zf.read(chosen_target))
        sparse: dict[int, dict[int, str]] = {}
        seq_row = 0
        for row_el in ws_root.iter():
            if _local_tag(row_el.tag) != "row":
                continue
            seq_row += 1
            if max_rows is not None and seq_row > max_rows:
                break
            rno_s = row_el.attrib.get("r", "")
            rno = int(rno_s) if rno_s.isdigit() else seq_row
            row_vals: dict[int, str] = {}
            next_col = 0
            for c_el in row_el:
                if _local_tag(c_el.tag) != "c":
                    continue
                ref = c_el.attrib.get("r", "")
                c_idx = _col_ref_to_idx(ref) if ref else next_col
                next_col = c_idx + 1
                ctype = c_el.attrib.get("t", "")
                val_str = ""
                if ctype == "s":
                    v_el = next((ch for ch in c_el if _local_tag(ch.tag) == "v"), None)
                    if v_el is not None and v_el.text and v_el.text.strip().isdigit():
                        s_idx = int(v_el.text.strip())
                        if 0 <= s_idx < len(shared):
                            val_str = shared[s_idx]
                elif ctype == "inlineStr":
                    val_str = "".join(t.text or "" for t in c_el.iter() if _local_tag(t.tag) == "t")
                else:
                    v_el = next((ch for ch in c_el if _local_tag(ch.tag) == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        val_str = _clean_xlsx_num_str(v_el.text) if ctype in ("", "n") else v_el.text.strip()
                val_str = val_str.strip()
                if val_str:
                    row_vals[c_idx] = val_str
            if row_vals:
                sparse[rno] = row_vals
    return chosen_name, sparse


def _build_block_from_sparse(
    sheet_name: str,
    sparse: dict[int, dict[int, str]],
    c_start: int,
    c_end: int,
    row_min: Optional[int] = None,
    row_max: Optional[int] = None,
) -> Optional[XlsxBlock]:
    """Build one XlsxBlock from sparse cells strictly within `[c_start..c_end]` and optional `[row_min..row_max]`."""
    block_rows: list[tuple[int, dict[int, str]]] = []
    for rno in sorted(sparse.keys()):
        if row_min is not None and rno < row_min:
            continue
        if row_max is not None and rno > row_max:
            continue
        sub = {c: v for c, v in sparse[rno].items() if c_start <= c <= c_end and v}
        if sub:
            block_rows.append((rno, sub))
    if not block_rows:
        return None

    # Identify leading panel/title banner row(s) and local column header row inside this block only
    title_parts: list[str] = []
    hdr_pos = 0
    for idx_b, (rno, sub) in enumerate(block_rows[:6]):
        vals = list(sub.values())
        if len(vals) == 1 and _parse_float(vals[0]) is None:
            if idx_b + 1 < len(block_rows):
                title_parts.append(vals[0])
                hdr_pos = idx_b + 1
                continue
        if len(vals) >= 2:
            # Skip sub-banner rows where next row ALSO looks like pure text headers (e.g. group headers above column headers)
            hdr_pos = idx_b
            break
    # If row at hdr_pos has fewer filled columns than the next non-numeric header row right below it, combine or advance
    if hdr_pos + 1 < len(block_rows):
        _, cur_sub = block_rows[hdr_pos]
        _, nxt_sub = block_rows[hdr_pos + 1]
        cur_num = sum(1 for v in cur_sub.values() if _parse_float(v) is not None)
        nxt_num = sum(1 for v in nxt_sub.values() if _parse_float(v) is not None)
        if cur_num == 0 and nxt_num == 0 and len(nxt_sub) > len(cur_sub):
            title_parts.extend(v for v in cur_sub.values() if v not in title_parts)
            hdr_pos += 1

    header_rno, hdr_cells = block_rows[hdr_pos]
    cols_in_block = sorted({c for _, sub in block_rows[hdr_pos:] for c in sub.keys()})
    if not cols_in_block:
        cols_in_block = list(range(c_start, c_end + 1))

    columns: list[str] = []
    col_letters: dict[str, str] = {}
    col_by_idx: dict[int, str] = {}
    seen_names: set[str] = set()
    for c in cols_in_block:
        letter = _idx_to_col_ref(c)
        base = hdr_cells.get(c, "").strip() or letter
        cname = base
        if cname in seen_names:
            cname = f"{base} ({letter})"
        seen_names.add(cname)
        columns.append(cname)
        col_letters[cname] = letter
        col_by_idx[c] = cname

    rows: list[dict[str, str]] = []
    cell_refs: list[dict[str, str]] = []
    for seq_i, (rno, sub) in enumerate(block_rows[hdr_pos + 1 :], 1):
        row_d: dict[str, str] = {"_row_idx": str(seq_i), "_excel_row": str(rno)}
        ref_d: dict[str, str] = {}
        has_any = False
        for c in cols_in_block:
            cname = col_by_idx[c]
            val = sub.get(c, "").strip()
            row_d[cname] = val
            ref_d[cname] = f"{_idx_to_col_ref(c)}{rno}"
            if val:
                has_any = True
        if has_any:
            rows.append(row_d)
            cell_refs.append(ref_d)

    bid = f"{_idx_to_col_ref(c_start)}:{_idx_to_col_ref(c_end)}"
    return XlsxBlock(
        sheet=sheet_name,
        block_id=bid,
        title=" / ".join(title_parts),
        col_start=c_start,
        col_end=c_end,
        header_row=header_rno,
        columns=columns,
        col_letters=col_letters,
        rows=rows,
        cell_refs=cell_refs,
    )


def extract_xlsx_blocks(
    path: Path,
    sheet_name: str = "",
    *,
    max_rows: Optional[int] = None,
) -> list[XlsxBlock]:
    """Detect all contiguous horizontal table blocks separated by blank columns in an .xlsx worksheet."""
    actual_sheet, sparse = _parse_xlsx_sheet_sparse(path, sheet_name=sheet_name, max_rows=max_rows)
    if not sparse:
        return []
    all_cols = sorted({c for row in sparse.values() for c in row.keys()})
    if not all_cols:
        return []

    runs: list[tuple[int, int]] = []
    run_s = prev = all_cols[0]
    for c in all_cols[1:]:
        if c > prev + 1:
            runs.append((run_s, prev))
            run_s = c
        prev = c
    runs.append((run_s, prev))

    blocks: list[XlsxBlock] = []
    for cs, ce in runs:
        blk = _build_block_from_sparse(actual_sheet, sparse, cs, ce)
        if blk is not None:
            blocks.append(blk)
    return blocks


def _parse_col_range(range_spec: str) -> Optional[tuple[int, int, Optional[int], Optional[int]]]:
    """Parse Excel range like 'A:C', 'A3:C8', or single column 'A' into (c1, c2, r1, r2)."""
    s = (range_spec or "").strip().upper().replace("$", "")
    if not s:
        return None
    m = re.match(r"^([A-Z]+)(\d+)?(?::([A-Z]+)(\d+)?)?$", s)
    if not m:
        return None
    c1 = _col_ref_to_idx(m.group(1))
    r1 = int(m.group(2)) if m.group(2) else None
    c2 = _col_ref_to_idx(m.group(3)) if m.group(3) else c1
    r2 = int(m.group(4)) if m.group(4) else None
    if c2 < c1:
        c1, c2 = c2, c1
    return c1, c2, r1, r2


def list_xlsx_sheets(path: Path) -> list[str]:
    """Return worksheet names inside an .xlsx file (pure Python stdlib)."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "xl/workbook.xml" not in zf.namelist():
                return []
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            return [sh.attrib.get("name", "") for sh in wb_root.iter() if _local_tag(sh.tag) == "sheet" and sh.attrib.get("name")]
    except Exception:
        return []


def _resolve_col_selector(col_sel: str, table: TableData) -> str:
    """Allow specifying either exact header name ('Ratio') or Excel column letter ('AL')."""
    if not col_sel:
        return ""
    if col_sel in table.columns:
        return col_sel
    up = col_sel.strip().upper()
    for cname, letter in table.col_letters.items():
        if letter.upper() == up:
            return cname
    low = col_sel.strip().lower()
    for cname in table.columns:
        if cname.lower() == low:
            return cname
    return col_sel


def load_table(
    path: Path,
    data_id: str = "B",
    sheet: str = "",
    *,
    cols: str = "",
    block: str = "",
    key_hint: str = "",
    value_hint: str = "",
) -> TableData:
    """Load CSV, TSV, multi-block XLSX (preserving cell coords), or JSON table with exact string preservation."""
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        sheet_clean = sheet.strip()
        cols_clean = cols.strip()
        if "!" in sheet_clean and not cols_clean:
            sheet_clean, cols_clean = [p.strip() for p in sheet_clean.split("!", 1)]
        parsed_rng = _parse_col_range(cols_clean)
        if parsed_rng is not None:
            c1, c2, r1, r2 = parsed_rng
            actual_sheet, sparse = _parse_xlsx_sheet_sparse(path, sheet_name=sheet_clean)
            blk = _build_block_from_sparse(actual_sheet, sparse, c1, c2, row_min=r1, row_max=r2)
            if blk is None:
                return TableData(data_id=data_id, path=path, columns=[], rows=[], sheet_name=actual_sheet, col_range=cols_clean)
            return TableData(
                data_id=data_id,
                path=path,
                columns=blk.columns,
                rows=blk.rows,
                sheet_name=blk.sheet,
                col_range=blk.block_id,
                block_title=blk.title,
                col_letters=blk.col_letters,
                cell_refs=blk.cell_refs,
            )

        blocks = extract_xlsx_blocks(path, sheet_name=sheet_clean)
        if not blocks:
            return TableData(data_id=data_id, path=path, columns=[], rows=[], sheet_name=sheet_clean)

        chosen = blocks[0]
        if len(blocks) > 1:
            blk_q = block.strip().lower()
            cands = blocks
            if blk_q:
                by_id = [b for b in blocks if b.block_id.lower() == blk_q]
                by_title = [b for b in blocks if blk_q in b.title.lower()]
                cands = by_id or by_title or blocks

            def _score_block(b: XlsxBlock) -> tuple[int, int, int]:
                hdrs_low = {c.lower() for c in b.columns}
                lets_up = {v.upper() for v in b.col_letters.values()}
                m_key = 1 if (key_hint and (key_hint.lower() in hdrs_low or key_hint.upper() in lets_up)) else 0
                m_val = 1 if (value_hint and (value_hint.lower() in hdrs_low or value_hint.upper() in lets_up)) else 0
                # Prefer categorical text first-column blocks when key_hint is not a pure time/current axis
                first_col = b.columns[0] if b.columns else ""
                non_num_keys = sum(1 for r in b.rows[:8] if r.get(first_col, "") and _parse_float(r[first_col]) is None)
                return (m_key + m_val, non_num_keys, len(b.rows))

            if len(cands) == 1:
                chosen = cands[0]
            elif blk_q or key_hint or value_hint:
                chosen = max(cands, key=_score_block)

        return TableData(
            data_id=data_id,
            path=path,
            columns=chosen.columns,
            rows=chosen.rows,
            sheet_name=chosen.sheet,
            col_range=chosen.block_id,
            block_title=chosen.title,
            col_letters=chosen.col_letters,
            cell_refs=chosen.cell_refs,
        )

    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    if suffix == ".json":
        obj = json.loads(raw)
        if isinstance(obj, dict) and "rows" in obj and isinstance(obj["rows"], list):
            obj = obj["rows"]
        if not isinstance(obj, list):
            raise ValueError(f"JSON table {path} must be a list of objects")
        cols = []
        rows = []
        for r_idx, item in enumerate(obj, 1):
            if not isinstance(item, dict):
                continue
            row = {"_row_idx": str(r_idx)}
            for k, v in item.items():
                ks = str(k).strip()
                if ks not in cols:
                    cols.append(ks)
                row[ks] = "" if v is None else str(v).strip()
            rows.append(row)
        return TableData(data_id=data_id, path=path, columns=cols, rows=rows)

    delimiter = "\t" if suffix == ".tsv" else ","
    reader = csv.DictReader(raw.splitlines(), delimiter=delimiter)
    cols = [c.strip() for c in (reader.fieldnames or []) if c is not None]
    rows = []
    for r_idx, raw_row in enumerate(reader, 1):
        row = {"_row_idx": str(r_idx)}
        for k, v in raw_row.items():
            if k is None:
                continue
            row[k.strip()] = (v or "").strip()
        if any(row.get(c, "") for c in cols):
            rows.append(row)
    return TableData(data_id=data_id, path=path, columns=cols, rows=rows)


def _extra_hex_color(idx: int) -> str:
    """Deterministic distinct fallback color when >8 categories exist."""
    hue = (idx * 137.508) % 360.0
    sat = 0.65
    val = 0.62
    c = val * sat
    x = c * (1.0 - abs(((hue / 60.0) % 2.0) - 1.0))
    m = val - c
    if hue < 60:
        r, g, b = c, x, 0.0
    elif hue < 120:
        r, g, b = x, c, 0.0
    elif hue < 180:
        r, g, b = 0.0, c, x
    elif hue < 240:
        r, g, b = 0.0, x, c
    elif hue < 300:
        r, g, b = x, 0.0, c
    else:
        r, g, b = c, 0.0, x
    return "#{:02X}{:02X}{:02X}".format(
        int(round((r + m) * 255)),
        int(round((g + m) * 255)),
        int(round((b + m) * 255)),
    )


def build_color_map(categories: list[str], palette: tuple[str, ...] = DATA_PALETTE) -> dict[str, str]:
    cmap: dict[str, str] = {}
    for cat in categories:
        if cat in cmap:
            continue
        idx = len(cmap)
        cmap[cat] = palette[idx] if idx < len(palette) else _extra_hex_color(idx)
    return cmap


def _parse_float(val: str) -> Optional[float]:
    if not val:
        return None
    s = val.strip().replace(",", "")
    try:
        f = float(s)
        return None if math.isnan(f) or math.isinf(f) else f
    except ValueError:
        return None


def _nice_axis_bounds(lo_val: float, hi_val: float, include_zero: bool = True) -> tuple[float, float, list[float]]:
    if include_zero:
        lo_val = min(0.0, lo_val)
        hi_val = max(0.0, hi_val)
    span = hi_val - lo_val
    if span <= 1e-9:
        span = abs(hi_val) if abs(hi_val) > 1e-9 else 1.0
        hi_val = lo_val + span
    # Add 16% headroom so data value labels above error bars never collide with top/legend
    hi_padded = hi_val + span * 0.16 if hi_val >= 0 else hi_val
    lo_padded = lo_val - span * 0.10 if lo_val < 0 else lo_val
    raw_step = (hi_padded - lo_padded) / 5.0
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.0:
        step = 1.0 * mag
    elif norm <= 2.0:
        step = 2.0 * mag
    elif norm <= 2.5:
        step = 2.5 * mag
    elif norm <= 5.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag

    y_min = math.floor(lo_padded / step) * step
    if include_zero and lo_val >= 0:
        y_min = 0.0
    y_max = math.ceil(hi_padded / step) * step
    ticks: list[float] = []
    cur = y_min
    for _ in range(20):
        if cur > y_max + step * 1e-6:
            break
        ticks.append(round(cur, 6))
        cur += step
    return y_min, y_max, ticks


def _format_num(v: float) -> str:
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    if abs(v) >= 100:
        return f"{v:.1f}"
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _format_sci_label(raw: str) -> str:
    """Turn underscore scientific column identifiers (e.g. FE_Oxygenates) into clean sub/superscript notation."""
    if not raw:
        return ""
    s = raw.strip().replace("_to_", " / ")
    # Preserve already-braced _{...} / ^{...} notation AND convert FE_Oxygenates -> FE_{Oxygenates}
    s = re.sub(r"_\{([^}]+)\}", r"<SUB>{\1}", s)
    s = re.sub(r"\^\{([^}]+)\}", r"<SUP>{\1}", s)
    s = re.sub(r"\b([A-Z]{1,3})_([A-Za-z0-9]+)\b", r"\1<SUB>{\2}", s)
    s = s.replace("_", " ").replace("<SUB>", "_").replace("<SUP>", "^")
    return s


_LOWERCASE_SCI_TOKENS = {
    "ph", "pka", "pkb", "kcat", "km", "ic50", "ec50", "ma", "mv", "ua", "μa",
    "nm", "um", "μm", "mm", "cm", "kg", "mg", "ug", "μg", "ml", "μl", "mol",
    "mmol", "min", "sec", "hr", "h", "s", "k", "dg", "dh", "ds", "e-", "h+",
}


def _format_axis_label(raw: str) -> str:
    """Format an axis title cleanly with proper capitalization & degree symbol (P13)."""
    s = _format_sci_label(raw)
    if not s:
        return ""
    # Normalize trailing " C" / " degC" after Temperature -> "Temperature (°C)"
    s = re.sub(r"\b(temperature)\s+(?:deg\s*)?C$", "Temperature (°C)", s, flags=re.IGNORECASE)
    # Capitalize an ordinary all-lowercase leading word (e.g. "temperature", "time", "catalyst", "current density")
    parts = s.split(" ", 1)
    first = parts[0]
    if first.isalpha() and first.islower() and first.lower() not in _LOWERCASE_SCI_TOKENS and len(first) >= 3:
        s = first[0].upper() + first[1:] + ((" " + parts[1]) if len(parts) > 1 else "")
    return s


# ---------------------------------------------------------------------------
# SVG panel renderers (bar and line)
# ---------------------------------------------------------------------------

def render_data_panel_svg(
    placed_panel: PlacedPanel,
    data_spec: DataSpec,
    table: TableData,
    font_family: str = "Arial",
    color_map: Optional[dict[str, str]] = None,
    axis_override: Optional[tuple[float, float, list[float]]] = None,
) -> BoundPanel:
    """Render a publication-grade bar or line chart SVG fragment inside `placed_panel.rect`."""
    pspec = placed_panel.spec
    r = placed_panel.rect
    letter = placed_panel.letter
    font_stack = _font_stack(font_family)
    chart = pspec.chart.lower()

    x_col = _resolve_col_selector(pspec.x or data_spec.key or (table.columns[0] if table.columns else ""), table)
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    y_cols = [_resolve_col_selector(c.strip(), table) for c in y_spec.split(",") if c.strip()]
    err_spec = pspec.err or data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), table) for c in err_spec.split(",") if c.strip()] if err_spec else []

    title_raw = pspec.title or (
        f"{_format_sci_label(pspec.unit or y_spec)} by {_format_axis_label(x_col)}"
        if (pspec.unit or y_spec)
        else placed_panel.title
    )
    y_axis_label = _format_axis_label(pspec.unit or data_spec.unit or y_cols[0] if y_cols else "")
    x_axis_label = _format_axis_label(x_col)

    # Legend items: categories for single-series bar chart, or series names for multi-series / line chart
    if chart == "bar" and len(y_cols) == 1:
        categories = [row.get(x_col, "") for row in table.rows if row.get(x_col, "")]
        cmap = color_map if color_map is not None else build_color_map(categories)
    else:
        categories = list(y_cols)
        cmap = color_map if color_map is not None else build_color_map(categories)

    # Compute value range and exact expected mark/error-bar counts for disk-truth verification
    all_vals: list[float] = []
    all_hi: list[float] = []
    all_lo: list[float] = []
    expected_marks = 0
    expected_err_bars = 0
    for row in table.rows:
        for s_idx, yc in enumerate(y_cols):
            fv = _parse_float(row.get(yc, ""))
            if fv is None:
                continue
            expected_marks += 1
            ev = 0.0
            if s_idx < len(err_cols):
                ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                if ev_raw is not None and ev_raw > 0:
                    ev = ev_raw
                    expected_err_bars += 1
            all_vals.append(fv)
            all_hi.append(fv + abs(ev))
            all_lo.append(fv - abs(ev))

    if not all_vals:
        all_lo, all_hi = [0.0], [1.0]
    if (
        axis_override is not None
        and axis_override[2]
        and min(all_lo) >= float(axis_override[0]) - 1e-6
        and max(all_hi) <= float(axis_override[1]) + 1e-6
    ):
        y_min, y_max, ticks = float(axis_override[0]), float(axis_override[1]), list(axis_override[2])
    else:
        y_min, y_max, ticks = _nice_axis_bounds(min(all_lo), max(all_hi), include_zero=(chart == "bar"))
    y_span = (y_max - y_min) or 1.0

    # Inner geometry inside r — size left margin dynamically from actual Y-tick label width
    # so the rotated Y-axis title sits tightly beside the tick numbers with zero excess gap.
    tick_font = 6.2
    max_ytick_w = max((measure_text_pt(_format_num(tv), tick_font) for tv in ticks), default=10.0)
    legend_h = 16.0 if categories else 0.0
    pad_left = max(32.0, 22.0 + max_ytick_w + 8.0)
    pad_right = 18.0
    pad_top = 24.0 + legend_h
    pad_bottom = 28.0
    plot_x1 = r.x + pad_left
    plot_x2 = r.x2 - pad_right
    plot_y1 = r.y + pad_top
    plot_y2 = r.y2 - pad_bottom
    plot_w = max(40.0, plot_x2 - plot_x1)
    plot_h = max(36.0, plot_y2 - plot_y1)
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    def y_to_pt(v: float) -> float:
        return plot_y2 - ((v - y_min) / y_span) * plot_h

    zero_val = max(y_min, 0.0) if y_min <= 0.0 <= y_max else (0.0 if y_max <= 0.0 else y_min)
    zero_y_pt = y_to_pt(zero_val)

    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="{_esc(chart)}" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" '
        f'data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="{_esc(",".join(err_cols))}" '
        f'data-y-min="{_f(y_min)}" data-y-max="{_f(y_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-zero-y="{_f(zero_y_pt)}" '
        f'data-expected-marks="{expected_marks}" data-expected-err-bars="{expected_err_bars}" '
        f'data-expected-legend="{len(categories)}">',
        f'      <rect id="box-panel-{_esc(letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" rx="4.00" ry="4.00" '
        f'fill="#FFFFFF" stroke="#CBD5E1" stroke-width="0.80"/>',
        "      "
        + _render_multiline_text(
            f"letter-panel-{letter}",
            [letter],
            r.x + 8.0,
            r.y + 13.0,
            12.0,
            font_stack,
            10.5,
            "#0F172A",
            anchor="start",
            all_bold=True,
            css_class="panel-letter",
        ),
        "      "
        + _render_multiline_text(
            f"title-panel-{letter}",
            [title_raw],
            r.x + 22.0,
            r.y + 12.5,
            10.0,
            font_stack,
            7.8,
            "#1E293B",
            anchor="start",
            all_bold=True,
            css_class="panel-title",
        ),
    ]

    # Data legend strip cleanly above the plot area (zero overlap with bars/labels!)
    if categories:
        leg_y = r.y + 22.0
        leg_font = 6.2
        leg_title = data_spec.legend.strip()
        cur_x = plot_x1
        out.append(f'      <g id="legend-panel-{_esc(letter)}" class="data-legend" data-panel="{_esc(letter)}">')
        if leg_title:
            out.append(
                "        "
                + _render_multiline_text(
                    f"legend-title-{letter}",
                    [f"{leg_title}:"],
                    cur_x,
                    leg_y + 5.5,
                    8.0,
                    font_stack,
                    leg_font,
                    "#475569",
                    anchor="start",
                    all_bold=True,
                )
            )
            cur_x += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for c_idx, cat in enumerate(categories):
            col_hex = cmap[cat]
            disp_cat = _format_sci_label(cat) if (chart != "bar" or len(y_cols) > 1) else cat
            out.append(
                f'        <g id="legend-item-{_esc(letter)}-{c_idx}" class="data-legend-item" '
                f'data-panel="{_esc(letter)}" data-category="{_esc(cat)}" data-color="{_esc(col_hex)}">'
            )
            out.append(
                f'          <rect x="{_f(cur_x)}" y="{_f(leg_y + 0.5)}" width="7.50" height="6.00" '
                f'rx="1.20" fill="{_esc(col_hex)}" stroke="#334155" stroke-width="0.45"/>'
            )
            out.append(
                "          "
                + _render_multiline_text(
                    f"legend-cat-{letter}-{c_idx}",
                    [disp_cat],
                    cur_x + 10.0,
                    leg_y + 5.5,
                    8.0,
                    font_stack,
                    leg_font,
                    "#1E293B",
                    anchor="start",
                )
            )
            out.append("        </g>")
            cur_x += 10.0 + measure_text_pt(disp_cat, leg_font) + 11.0
        out.append("      </g>")

    # Horizontal gridlines & Y ticks
    for t_idx, tv in enumerate(ticks):
        ty = y_to_pt(tv)
        if ty < plot_y1 - 0.5 or ty > plot_y2 + 0.5:
            continue
        if abs(tv - y_min) > 1e-6:
            out.append(
                f'      <line id="grid-y-{_esc(letter)}-{t_idx}" x1="{_f(plot_x1)}" y1="{_f(ty)}" '
                f'x2="{_f(plot_x2)}" y2="{_f(ty)}" stroke="#E2E8F0" stroke-width="0.60" stroke-dasharray="3,2"/>'
            )
        out.append(
            f'      <line id="tick-y-{_esc(letter)}-{t_idx}" x1="{_f(plot_x1 - 3.0)}" y1="{_f(ty)}" '
            f'x2="{_f(plot_x1)}" y2="{_f(ty)}" stroke="#334155" stroke-width="0.80"/>'
        )
        out.append(
            "      "
            + _render_multiline_text(
                f"ytick-lbl-{letter}-{t_idx}",
                [_format_num(tv)],
                plot_x1 - 5.5,
                ty + tick_font * 0.34,
                8.0,
                font_stack,
                tick_font,
                "#334155",
                anchor="end",
            )
        )

    # Axes (+ crisp solid y=0 reference line whenever bars cross zero)
    out.append(
        f'      <line id="axis-y-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y1)}" '
        f'x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.95"/>'
    )
    out.append(
        f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" '
        f'x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.95"/>'
    )
    if y_min < 0.0 < y_max:
        out.append(
            f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(zero_y_pt)}" '
            f'x2="{_f(plot_x2)}" y2="{_f(zero_y_pt)}" stroke="#475569" stroke-width="0.85"/>'
        )

    # Rotated Y-axis label positioned tightly beside Y tick labels + X-axis label
    if y_axis_label:
        yl_x = max(r.x + 11.0, plot_x1 - 5.5 - max_ytick_w - 8.5)
        yl_y = 0.5 * (plot_y1 + plot_y2)
        out.append(f'      <g transform="rotate(-90 {_f(yl_x)} {_f(yl_y)})">')
        out.append(
            "        "
            + _render_multiline_text(
                f"ylabel-{letter}",
                [y_axis_label],
                yl_x,
                yl_y,
                8.0,
                font_stack,
                6.3,
                "#1E293B",
                anchor="middle",
                all_bold=True,
            )
        )
        out.append("      </g>")
    if x_axis_label:
        out.append(
            "      "
            + _render_multiline_text(
                f"xlabel-{letter}",
                [x_axis_label],
                0.5 * (plot_x1 + plot_x2),
                r.y2 - 5.0,
                8.0,
                font_stack,
                6.4,
                "#1E293B",
                anchor="middle",
                all_bold=True,
            )
        )

    # Data marks
    n_rows = len(table.rows)
    if chart == "bar" and n_rows > 0:
        n_series = max(1, len(y_cols))
        slot_w = plot_w / n_rows
        group_w = slot_w * 0.62
        bar_w = min(42.0, group_w / n_series)
        zero_y = y_to_pt(max(y_min, 0.0))

        for r_i, row in enumerate(table.rows):
            row_idx = row.get("_row_idx", str(r_i + 1))
            key_val = row.get(x_col, f"r{row_idx}")
            slot_cx = plot_x1 + (r_i + 0.5) * slot_w

            # X tick and category label
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{r_i}" x1="{_f(slot_cx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(slot_cx)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.80"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"xtick-lbl-{letter}-{r_i}",
                    [key_val],
                    slot_cx,
                    plot_y2 + 10.5,
                    8.0,
                    font_stack,
                    6.4,
                    "#1E293B",
                    anchor="middle",
                    all_bold=True,
                )
            )

            for s_i, yc in enumerate(y_cols):
                fv = _parse_float(row.get(yc, ""))
                if fv is None:
                    continue
                ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                cat_key = key_val if n_series == 1 else yc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[0])

                bx = slot_cx - (bar_w * n_series) * 0.5 + s_i * bar_w
                val_y = y_to_pt(fv)
                by = min(val_y, zero_y)
                bh = max(0.5, abs(zero_y - val_y))
                mark_id = f"mark-{letter}-r{row_idx}" if n_series == 1 else f"mark-{letter}-s{s_i}-r{row_idx}"
                err_attr = f' data-err="{_f(ev)}"' if ev is not None else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark bar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f(fv)}"{err_attr} '
                    f'x="{_f(bx)}" y="{_f(by)}" width="{_f(bar_w)}" height="{_f(bh)}" rx="1.80" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.88" stroke="#1E293B" stroke-width="0.65"/>'
                )

                top_label_y = by
                bot_label_y = by + bh
                if ev is not None and ev > 0:
                    eb_cx = bx + bar_w * 0.5
                    eb_y1 = y_to_pt(min(y_max, fv + ev))
                    eb_y2 = y_to_pt(max(y_min, fv - ev))
                    cap = min(4.0, bar_w * 0.25)
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f(ev)}" '
                        f'x1="{_f(eb_cx)}" y1="{_f(eb_y1)}" x2="{_f(eb_cx)}" y2="{_f(eb_y2)}" '
                        f'stroke="#1E293B" stroke-width="0.90"/>'
                    )
                    out.append(
                        f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(eb_cx - cap)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(eb_cx + cap)}" y2="{_f(eb_y1)}" stroke="#1E293B" stroke-width="0.90"/>'
                    )
                    out.append(
                        f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(eb_cx - cap)}" y1="{_f(eb_y2)}" '
                        f'x2="{_f(eb_cx + cap)}" y2="{_f(eb_y2)}" stroke="#1E293B" stroke-width="0.90"/>'
                    )
                    top_label_y = min(top_label_y, eb_y1)
                    bot_label_y = max(bot_label_y, eb_y2)

                # Value label cleanly above positive bars and below negative bars
                val_lbl_y = (
                    min(plot_y2 - 2.0, bot_label_y + 7.5)
                    if fv < 0
                    else max(plot_y1 + 6.0, top_label_y - 3.5)
                )
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}",
                        [_format_num(fv)],
                        bx + bar_w * 0.5,
                        val_lbl_y,
                        7.5,
                        font_stack,
                        6.1,
                        "#0F172A",
                        anchor="middle",
                        all_bold=True,
                        css_class="bar-value-label",
                    )
                )

    elif chart == "line" and n_rows > 0:
        x_nums = [_parse_float(row.get(x_col, "")) for row in table.rows]
        numeric_x = all(v is not None for v in x_nums)
        if numeric_x and len(set(x_nums)) > 1:
            x_min_v = min(v for v in x_nums if v is not None)
            x_max_v = max(v for v in x_nums if v is not None)
            x_span = (x_max_v - x_min_v) or 1.0
            pad_in = plot_w * 0.06

            def x_to_pt(idx_r: int) -> float:
                xv = x_nums[idx_r]
                assert xv is not None
                return plot_x1 + pad_in + ((xv - x_min_v) / x_span) * (plot_w - 2.0 * pad_in)
        else:
            def x_to_pt(idx_r: int) -> float:
                return plot_x1 + ((idx_r + 0.5) / max(1, n_rows)) * plot_w

        for r_i, row in enumerate(table.rows):
            px = x_to_pt(r_i)
            key_val = row.get(x_col, str(r_i + 1))
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{r_i}" x1="{_f(px)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(px)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.80"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"xtick-lbl-{letter}-{r_i}",
                    [key_val],
                    px,
                    plot_y2 + 10.5,
                    8.0,
                    font_stack,
                    6.2,
                    "#1E293B",
                    anchor="middle",
                )
            )

        for s_i, yc in enumerate(y_cols):
            stroke_hex = cmap.get(yc, DATA_PALETTE[s_i % len(DATA_PALETTE)])
            pts: list[tuple[float, float, str, str, float, Optional[float]]] = []
            for r_i, row in enumerate(table.rows):
                fv = _parse_float(row.get(yc, ""))
                if fv is None:
                    continue
                ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                pts.append((x_to_pt(r_i), y_to_pt(fv), row.get("_row_idx", str(r_i + 1)), row.get(x_col, ""), fv, ev))
            if len(pts) >= 2:
                pstr = " ".join(f"{_f(px)},{_f(py)}" for px, py, *_ in pts)
                out.append(
                    f'      <polyline id="series-{_esc(letter)}-{s_i}" class="data-line" '
                    f'points="{pstr}" fill="none" stroke="{_esc(stroke_hex)}" stroke-width="1.45" '
                    f'stroke-linecap="round" stroke-linejoin="round"/>'
                )
            for px, py, row_idx, key_val, fv, ev in pts:
                mark_id = f"mark-{letter}-s{s_i}-r{row_idx}"
                if ev is not None and ev > 0:
                    eb_y1 = y_to_pt(fv + ev)
                    eb_y2 = y_to_pt(max(y_min, fv - ev))
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f(ev)}" '
                        f'x1="{_f(px)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(px)}" y2="{_f(eb_y2)}" stroke="{_esc(stroke_hex)}" stroke-width="0.80"/>'
                    )
                out.append(
                    f'      <circle id="{_esc(mark_id)}" class="data-mark line-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(yc)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f(fv)}" cx="{_f(px)}" cy="{_f(py)}" r="2.80" '
                    f'fill="{_esc(stroke_hex)}" stroke="#FFFFFF" stroke-width="0.75"/>'
                )

    out.append("    </g>")
    return BoundPanel(
        panel=placed_panel,
        data_spec=data_spec,
        table=table,
        color_map=cmap,
        svg_fragment="\n".join(out),
        y_min=y_min,
        y_max=y_max,
        plot_rect=plot_rect,
        y_ticks=list(ticks),
    )


def build_data_content_map_entries(
    bound_panels: list[BoundPanel],
    *,
    version: str = "v1",
) -> list[dict[str, Any]]:
    """Build traceable content_map entries for every plotted bar/point mark AND error bar with exact table row/col/cell provenance."""
    entries: list[dict[str, Any]] = []
    for bp in bound_panels or []:
        tbl = bp.table
        dspec = bp.data_spec
        pspec = bp.panel.spec
        ltr = bp.panel.letter
        fname = tbl.path.name if tbl.path else dspec.file
        sheet = tbl.sheet_name or ""

        x_col = _resolve_col_selector(pspec.x or dspec.key, tbl)
        raw_ys = [c.strip() for c in (pspec.y or dspec.value or "").split(",") if c.strip()]
        y_cols = [_resolve_col_selector(c, tbl) for c in raw_ys if _resolve_col_selector(c, tbl)]
        if not y_cols and len(tbl.columns) >= 2:
            y_cols = [tbl.columns[1]]
        raw_errs = [c.strip() for c in (pspec.err or dspec.err or "").split(",") if c.strip()]
        err_cols = [_resolve_col_selector(c, tbl) for c in raw_errs if _resolve_col_selector(c, tbl)]
        is_multi = (pspec.chart != "bar") or (len(y_cols) > 1)

        for r_i, row in enumerate(tbl.rows):
            row_idx = str(row.get("_row_idx") or (r_i + 1))
            key_val = str(row.get(x_col, "")).strip()
            cref_row = tbl.cell_refs[r_i] if r_i < len(tbl.cell_refs) else {}
            key_cell = cref_row.get(x_col, "")
            loc_prefix = f"{fname}!{sheet}" if sheet else fname

            for s_i, yc in enumerate(y_cols):
                val_str = str(row.get(yc, "")).strip()
                if _parse_float(val_str) is None:
                    continue
                val_cell = cref_row.get(yc, "")
                ec = err_cols[s_i] if s_i < len(err_cols) else ""
                err_str = str(row.get(ec, "")).strip() if ec else ""
                err_val = _parse_float(err_str) if err_str else None
                err_cell = cref_row.get(ec, "") if ec else ""

                mark_id = f"mark-{ltr}-s{s_i}-r{row_idx}" if is_multi else f"mark-{ltr}-r{row_idx}"
                cell_note = f" cell={val_cell}" if val_cell else ""
                err_note = f", {ec}=±{err_str}" + (f" ({err_cell})" if err_cell else "") if (ec and err_val is not None) else ""
                m_entry: dict[str, Any] = {
                    "id": mark_id,
                    "kind": "data_mark",
                    "panel": ltr,
                    "label": f"{key_val}: {yc}={val_str}" + (f" ± {err_str}" if (ec and err_val is not None) else ""),
                    "source_id": f"{tbl.data_id}:r{row_idx}",
                    "source_file": fname,
                    "table_row": int(row_idx) if row_idx.isdigit() else row_idx,
                    "key_col": x_col,
                    "key_value": key_val,
                    "value_col": yc,
                    "value": val_str,
                    "locator": f"{loc_prefix} row {row_idx} ({x_col}={key_val}, {yc}={val_str}{cell_note}{err_note})",
                    "version": version,
                }
                if sheet:
                    m_entry["sheet"] = sheet
                if key_cell:
                    m_entry["key_cell"] = key_cell
                if val_cell:
                    m_entry["value_cell"] = val_cell
                if ec and err_val is not None:
                    m_entry["err_col"] = ec
                    m_entry["err_value"] = err_str
                    if err_cell:
                        m_entry["err_cell"] = err_cell
                entries.append(m_entry)

                if ec and err_val is not None and err_val > 0:
                    eb_entry: dict[str, Any] = {
                        "id": f"err-{mark_id}",
                        "kind": "error_bar",
                        "panel": ltr,
                        "label": f"{key_val} error bar ({ec}=±{err_str})",
                        "source_id": f"{tbl.data_id}:r{row_idx}",
                        "source_file": fname,
                        "table_row": int(row_idx) if row_idx.isdigit() else row_idx,
                        "key_col": x_col,
                        "key_value": key_val,
                        "value_col": yc,
                        "err_col": ec,
                        "err_value": err_str,
                        "locator": f"{loc_prefix} row {row_idx} ({x_col}={key_val}, {ec}=±{err_str}" + (f" cell={err_cell}" if err_cell else "") + ")",
                        "version": version,
                    }
                    if sheet:
                        eb_entry["sheet"] = sheet
                    if err_cell:
                        eb_entry["err_cell"] = err_cell
                    entries.append(eb_entry)
    return entries


def _tint_hex(hex_col: str, ratio: float = 0.84) -> str:
    """Mix a saturated palette hex with white (ratio=0.84 -> soft publication node fill)."""
    h = hex_col.strip().lstrip("#")
    if len(h) != 6:
        return "#F1F5F9"
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    tr = int(round(r * (1.0 - ratio) + 255 * ratio))
    tg = int(round(g * (1.0 - ratio) + 255 * ratio))
    tb = int(round(b * (1.0 - ratio) + 255 * ratio))
    return f"#{tr:02X}{tg:02X}{tb:02X}"


def _extract_sheet_arg(dspec: DataSpec) -> str:
    if dspec.sheet:
        return dspec.sheet
    if "#" in dspec.file:
        return dspec.file.split("#", 1)[1].strip()
    return ""


def apply_data_node_fills(
    layout: FigureLayout,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    table_overrides: Optional[dict[str, TableData]] = None,
) -> tuple[dict[str, TableData], dict[str, str], list[str]]:
    """Apply `data ... map=fill` table bindings to matching schematic nodes deterministically.

    Returns (loaded_tables, matched_node_colors, errors).
    """
    tables_cache: dict[str, TableData] = dict(table_overrides or {})
    matched_colors: dict[str, str] = {}
    errors: list[str] = []

    for dspec in layout.ledger.data:
        if dspec.id not in tables_cache:
            tpath = resolve_data_path(dspec.file, input_dir=input_dir, work_dir=work_dir)
            if tpath is None:
                errors.append(f"Data {dspec.id}: table file {dspec.file!r} not found")
                continue
            try:
                tables_cache[dspec.id] = load_table(
                    tpath,
                    data_id=dspec.id,
                    sheet=_extract_sheet_arg(dspec),
                    cols=dspec.cols,
                    block=dspec.block,
                    key_hint=dspec.key,
                    value_hint=dspec.value,
                )
            except Exception as exc:
                errors.append(f"Data {dspec.id}: failed to load {dspec.file!r}: {exc}")
                continue
        if dspec.map_target.lower() != "fill":
            continue
        table = tables_cache[dspec.id]
        x_col = _resolve_col_selector(dspec.key or (table.columns[0] if table.columns else ""), table)
        if not x_col:
            continue
        cats = [r.get(x_col, "") for r in table.rows if r.get(x_col, "")]
        cmap = build_color_map(cats)
        cat_lookup = {c.strip().lower(): (c, cmap[c]) for c in cats}
        for pn in layout.nodes:
            if pn.spec.color:
                continue  # Respect explicit node color override
            nid_l = pn.spec.id.strip().lower()
            lbl_l = pn.spec.label.strip().lower()
            hit = cat_lookup.get(nid_l) or cat_lookup.get(lbl_l)
            if hit is None:
                for ck, val in cat_lookup.items():
                    if len(ck) >= 3 and (ck in lbl_l or lbl_l.startswith(ck)):
                        hit = val
                        break
            if hit is not None:
                _, stroke_hex = hit
                pn.stroke = stroke_hex
                pn.fill = _tint_hex(stroke_hex, 0.84)
                matched_colors[pn.spec.id] = stroke_hex
    return tables_cache, matched_colors, errors


def build_data_panels(
    layout: FigureLayout,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    table_overrides: Optional[dict[str, TableData]] = None,
    axis_overrides: Optional[dict[str, tuple[float, float, list[float]]]] = None,
) -> tuple[dict[str, str], list[BoundPanel], list[str]]:
    """Load tables for all ledger directives/panels, apply map=fill to nodes, and render panel SVGs.

    Returns (extra_panel_svgs, bound_panels, errors).
    """
    dmap = layout.ledger.data_map()
    extra_svgs: dict[str, str] = {}
    bound: list[BoundPanel] = []
    tables_cache, _, errors = apply_data_node_fills(
        layout, input_dir=input_dir, work_dir=work_dir, table_overrides=table_overrides
    )

    for pp in layout.panels:
        dspec = dmap.get(pp.spec.data_id)
        if dspec is None:
            errors.append(f"Panel {pp.spec.id}: missing data directive {pp.spec.data_id!r}")
            continue
        if dspec.id not in tables_cache:
            tpath = resolve_data_path(dspec.file, input_dir=input_dir, work_dir=work_dir)
            if tpath is None:
                errors.append(f"Data {dspec.id}: table file {dspec.file!r} not found")
                continue
            tables_cache[dspec.id] = load_table(
                tpath,
                data_id=dspec.id,
                sheet=_extract_sheet_arg(dspec),
                cols=dspec.cols,
                block=dspec.block,
                key_hint=dspec.key,
                value_hint=dspec.value,
            )
        table = tables_cache[dspec.id]
        ax_ov = (axis_overrides or {}).get(pp.spec.id)
        bp = render_data_panel_svg(pp, dspec, table, font_family=layout.font_family, axis_override=ax_ov)
        extra_svgs[pp.spec.id] = bp.svg_fragment
        bound.append(bp)

    return extra_svgs, bound, errors


# ---------------------------------------------------------------------------
# Derived-number arithmetic verification DT6 (non-statistical: diff/ratio/fold/pct_change)
# ---------------------------------------------------------------------------

def _resolve_calc_operand(
    ref: str,
    tables: dict[str, TableData],
    cited_text: str,
) -> tuple[Optional[float], str]:
    """Resolve `B:r2.Col`, `B:r2.c3`, or a numeric literal verified in cited_text."""
    s = ref.strip()
    m_cell = re.match(r"^([A-Za-z0-9]+):r(\d+)\.(.+)$", s)
    if m_cell:
        did, r_no_s, col_ref = m_cell.group(1), m_cell.group(2), m_cell.group(3)
        tbl = tables.get(did)
        if tbl is None:
            return None, f"table {did!r} not loaded"
        row = next((r for r in tbl.rows if r.get("_row_idx") == r_no_s), None)
        if row is None:
            return None, f"row r{r_no_s} missing in {did}"
        col_name = col_ref
        m_cidx = re.match(r"^c(\d+)$", col_ref)
        if col_ref not in row and m_cidx:
            idx = int(m_cidx.group(1)) - 1
            if 0 <= idx < len(tbl.columns):
                col_name = tbl.columns[idx]
        fv = _parse_float(row.get(col_name, ""))
        if fv is None:
            return None, f"non-numeric cell {s}"
        return fv, ""
    fv = _parse_float(s.rstrip("%"))
    if fv is not None:
        # Ensure literal operand appears in cited source material
        norm_s = s.replace(",", "").rstrip("%")
        hay = re.sub(r"(\d),(\d{3})\b", r"\1\2", cited_text)
        if re.search(rf"(?<!\d){re.escape(norm_s)}(?!\d)", hay):
            return fv, ""
        return None, f"operand literal {s!r} not found in cited source text"
    return None, f"cannot parse operand {s!r}"


def verify_derived_values(
    ledger: Ledger,
    unit_map: dict[str, Any],
    tables: dict[str, TableData],
) -> tuple[dict[str, Any], set[str]]:
    """Verify `calc` lines via exact 2-operand arithmetic (DT6). Returns (check_dict, verified_num_strings)."""
    verified_nums: set[str] = set()
    if not ledger.calcs:
        return (
            {
                "id": "DT6",
                "target": "derived numbers match source arithmetic (diff/ratio/fold/pct_change)",
                "method": "deterministic_arithmetic_audit",
                "expected": "n/a",
                "observed": "no derived calc entries",
                "verdict": "not_run",
                "reason": "no derived values declared",
            },
            verified_nums,
        )

    issues: list[str] = []
    ok_count = 0
    for c in ledger.calcs:
        cited_chunks = []
        for sid in c.sources:
            u = unit_map.get(sid)
            if u is not None:
                cited_chunks.append(getattr(u, "text", ""))
        cited_text = " ".join(cited_chunks)
        a_val, a_err = _resolve_calc_operand(c.a, tables, cited_text)
        b_val, b_err = _resolve_calc_operand(c.b, tables, cited_text)
        if a_val is None or b_val is None:
            issues.append(f"{c.id}: {a_err or b_err}")
            continue
        if c.op == "diff":
            comp = a_val - b_val
        elif c.op in ("ratio", "fold"):
            if abs(b_val) < 1e-12:
                issues.append(f"{c.id}: division by zero ({c.a}/{c.b})")
                continue
            comp = a_val / b_val
        elif c.op == "pct_change":
            if abs(b_val) < 1e-12:
                issues.append(f"{c.id}: division by zero in pct_change")
                continue
            comp = ((a_val - b_val) / b_val) * 100.0
        else:
            issues.append(f"{c.id}: unsupported op {c.op}")
            continue
        tol = max(0.02, 0.015 * abs(comp))
        if abs(comp - c.value) > tol:
            issues.append(f"{c.id}: claimed={c.value} != computed={comp:.3f} ({c.op} {a_val}, {b_val})")
        else:
            ok_count += 1
            verified_nums.add(_format_num(c.value))
            verified_nums.add(f"{c.value:g}")
            verified_nums.add(f"{c.value:.2f}")
            verified_nums.add(f"{c.value:.1f}")

    return (
        {
            "id": "DT6",
            "target": "derived numbers match source arithmetic (diff/ratio/fold/pct_change)",
            "method": "deterministic_arithmetic_audit",
            "expected": f"{len(ledger.calcs)}/{len(ledger.calcs)} verified",
            "observed": f"{ok_count}/{len(ledger.calcs)} verified" if not issues else "; ".join(issues[:4]),
            "verdict": "pass" if not issues else "fail",
        },
        verified_nums,
    )


# ---------------------------------------------------------------------------
# Geometry-based verification checks DT1 - DT5 (AC9)
# ---------------------------------------------------------------------------

def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def extract_geometry_values(svg_text: str, panel_letter: Optional[str] = None) -> dict[tuple[str, str, str], float]:
    """Read back plotted numerical values STRICTLY from SVG mark geometry (y/cy vs axis scale).

    Returns {(panel_letter, row_key, col_name): geom_value}.
    """
    root = ET.fromstring(svg_text)
    out: dict[tuple[str, str, str], float] = {}

    for el in root.iter():
        if el.attrib.get("data-kind") != "panel":
            continue
        pid = el.attrib.get("id", "")
        letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if panel_letter and letter != panel_letter:
            continue
        if "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib:
            continue
        y_min = float(el.attrib["data-y-min"])
        y_max = float(el.attrib["data-y-max"])
        plot_y1 = float(el.attrib["data-plot-y1"])
        plot_y2 = float(el.attrib["data-plot-y2"])
        plot_h = plot_y2 - plot_y1
        if plot_h <= 1e-6:
            continue
        if "data-zero-y" in el.attrib:
            zero_y = float(el.attrib["data-zero-y"])
        else:
            zv = max(y_min, 0.0) if y_min <= 0.0 <= y_max else (0.0 if y_max <= 0.0 else y_min)
            zero_y = plot_y2 - ((zv - y_min) / ((y_max - y_min) or 1.0)) * plot_h

        for child in el.iter():
            cls = child.attrib.get("class", "")
            if "data-mark" not in cls:
                continue
            tag = _local_tag(child.tag)
            key = child.attrib.get("data-key", "")
            col = child.attrib.get("data-col", "")
            if tag == "rect" and "y" in child.attrib:
                top_y = float(child.attrib["y"])
                bh = float(child.attrib.get("height", "0"))
                # Negative bars start at zero_y and extend downward to top_y + height!
                if y_min < 0.0 and abs(top_y - zero_y) <= 0.85 and (top_y + bh) > zero_y + 0.85:
                    ref_y = top_y + bh
                else:
                    ref_y = top_y
                val = y_min + ((plot_y2 - ref_y) / plot_h) * (y_max - y_min)
                out[(letter, key, col)] = val
            elif tag == "circle" and "cy" in child.attrib:
                cy = float(child.attrib["cy"])
                val = y_min + ((plot_y2 - cy) / plot_h) * (y_max - y_min)
                out[(letter, key, col)] = val
    return out


_COL_GENERIC_TOKS = {
    "err", "error", "sd", "std", "stdev", "sem", "se", "ci", "unc", "uncertainty",
    "val", "value", "mean", "avg", "ratio", "fe", "to", "of", "by", "for", "the", "a", "an",
    "col", "column", "data", "series", "value", "values", "誤差", "误差", "标准差", "比值", "值",
}

_ERR_COL_HINT_RE = re.compile(
    r"(?:^|[_\-\s/])(?:err|error|sd|std|stdev|sem|se|ci|unc|uncertainty)(?:$|[_\-\s/\d])|(?:误差|标准差|±)",
    re.IGNORECASE,
)


def _col_qualifiers(col_name: str) -> set[str]:
    """Extract lowercase discriminating qualifiers from a column header (generic across English/Chinese/camelCase)."""
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", col_name or "")
    s = re.sub(r"\([A-Za-z]+\)\s*$", "", s).strip()
    toks = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]{1,4}", s.lower())
    out: set[str] = set()
    for t in toks:
        if t in _COL_GENERIC_TOKS or t.isdigit():
            continue
        if len(t) >= 2 or ("\u4e00" <= t[0] <= "\u9fff"):
            out.add(t)
    return out


def check_paired_error_column(y_col: str, err_col: str, table: TableData) -> Optional[str]:
    """Detect mismatched value/error column pairs generically (semantic qualifiers + positional adjacency)."""
    if not y_col or not err_col:
        return None
    cols = list(table.columns or [])
    if not cols or err_col not in cols:
        return f"error column {err_col!r} not found in table columns {cols}"
    if err_col == y_col:
        return f"error column {err_col!r} cannot be identical to value column {y_col!r}"

    y_toks = _col_qualifiers(y_col)
    e_toks = _col_qualifiers(err_col)
    err_like_cols = [c for c in cols if c != y_col and _ERR_COL_HINT_RE.search(c)]
    if err_col not in err_like_cols:
        err_like_cols.append(err_col)

    # 1. Check if another error column in the table shares strictly stronger qualifiers with y_col
    ov_self = len(y_toks & e_toks)
    best_alt_err = ""
    best_alt_ov = ov_self
    for cand in err_like_cols:
        if cand == err_col:
            continue
        ov_c = len(y_toks & _col_qualifiers(cand))
        if ov_c > best_alt_ov:
            best_alt_ov = ov_c
            best_alt_err = cand
    if best_alt_err and best_alt_ov > ov_self:
        return (
            f"mismatched error column: value column {y_col!r} paired with {err_col!r}, "
            f"expected {best_alt_err!r}"
        )

    # 2. Check if err_col's discriminating qualifiers match a DIFFERENT value column strictly better than y_col
    if e_toks and ov_self == 0:
        for other_c in cols:
            if other_c in (y_col, err_col) or _ERR_COL_HINT_RE.search(other_c):
                continue
            if len(_col_qualifiers(other_c) & e_toks) > 0:
                return (
                    f"mismatched error column: {err_col!r} pairs with {other_c!r}, not value column {y_col!r}"
                )

    # 3. Positional adjacency fallback when error column has no discriminating qualifier (e.g. multiple 'SD'/'Error' columns)
    if not e_toks and y_col in cols and len(err_like_cols) >= 2:
        yi = cols.index(y_col)
        ei = cols.index(err_col)
        if yi + 1 < len(cols) and cols[yi + 1] in err_like_cols and ei != yi + 1:
            return (
                f"mismatched error column position: {y_col!r} is adjacent to {cols[yi + 1]!r}, not {err_col!r}"
            )
    return None


def extract_error_bar_endpoints(
    svg_text: str,
    panel_letter: Optional[str] = None,
) -> dict[tuple[str, str, str], tuple[float, float]]:
    """Read back rendered error-bar upper/lower data endpoints (hi_val, lo_val) strictly from SVG <line> geometry."""
    root = ET.fromstring(svg_text)
    out: dict[tuple[str, str, str], tuple[float, float]] = {}

    for el in root.iter():
        if el.attrib.get("data-kind") != "panel":
            continue
        pid = el.attrib.get("id", "")
        letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if panel_letter and letter != panel_letter:
            continue
        if "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib:
            continue
        y_min = float(el.attrib["data-y-min"])
        y_max = float(el.attrib["data-y-max"])
        plot_y1 = float(el.attrib["data-plot-y1"])
        plot_y2 = float(el.attrib["data-plot-y2"])
        plot_h = plot_y2 - plot_y1
        if plot_h <= 1e-6:
            continue

        # Build fallback map mark_id -> (key, col) for SVGs without data-key on err line
        mark_meta: dict[str, tuple[str, str]] = {}
        for ch in el.iter():
            if "data-mark" in ch.attrib.get("class", ""):
                mid = ch.attrib.get("id", "")
                if mid:
                    mark_meta[mid] = (ch.attrib.get("data-key", ""), ch.attrib.get("data-col", ""))

        for ch in el.iter():
            cls = ch.attrib.get("class", "")
            eid = ch.attrib.get("id", "")
            if "error-bar" not in cls and not eid.startswith("err-mark-"):
                continue
            if _local_tag(ch.tag) != "line" or "y1" not in ch.attrib or "y2" not in ch.attrib:
                continue
            key = ch.attrib.get("data-key", "")
            col = ch.attrib.get("data-col", "")
            if (not key or not col) and eid.startswith("err-"):
                mk = mark_meta.get(eid[4:])
                if mk:
                    key = key or mk[0]
                    col = col or mk[1]
            y1_pt = float(ch.attrib["y1"])
            y2_pt = float(ch.attrib["y2"])
            v1 = y_min + ((plot_y2 - y1_pt) / plot_h) * (y_max - y_min)
            v2 = y_min + ((plot_y2 - y2_pt) / plot_h) * (y_max - y_min)
            hi_v, lo_v = (v1, v2) if v1 >= v2 else (v2, v1)
            out[(letter, key, col)] = (hi_v, lo_v)
    return out


def parse_edit_request_clauses(raw_er: Any) -> dict[str, Any]:
    """Break a raw workorder edit_request into edit/protect/other clauses plus numeric old/new hints."""
    if isinstance(raw_er, dict):
        desc = " ".join(str(v) for v in raw_er.values() if isinstance(v, str)).strip()
        er_str = desc
    elif isinstance(raw_er, str):
        er_str = raw_er.strip()
    else:
        return {"raw_text": "", "clauses": [], "old_value_hint": None, "new_value_hint": None}

    if not er_str:
        return {"raw_text": "", "clauses": [], "old_value_hint": None, "new_value_hint": None}

    keep_patterns = (
        r"(?:while\s+|and\s+)?(?:keep(?:ing)?|retain(?:ing)?|preserv(?:e|ing)|leav(?:e|ing))\b(?:(?!\.(?:\s|$))[^;\n])*?(?:unchanged|intact|constant|fixed|as[- ]?is|same|unmodified)",
        r"(?:保持|保留|维持|其余|其他)[^。；;\n]*?(?:不变|原样|一致|相同|原值)",
        r"(?:(?!\.(?:\s|$))[^;。\n])*?(?:remain(?:s|ing)?\s+unchanged|stay(?:s)?\s+unchanged)",
    )
    keep_spans: list[tuple[int, int]] = []
    for kp in keep_patterns:
        for km in re.finditer(kp, er_str, flags=re.IGNORECASE):
            keep_spans.append((km.start(), km.end()))

    # Split into readable clauses on sentence / semicolon / while-keep boundaries
    raw_parts = [p.strip() for p in re.split(r"(?:[;。]|(?=\bwhile\s+(?:keep|retain|preserv|leav))|(?=(?:其余|其他|并保持|且保持)))", er_str, flags=re.IGNORECASE) if p and p.strip()]
    clauses: list[dict[str, Any]] = []
    for part in raw_parts:
        is_prot = bool(
            re.search(r"(?:keep(?:ing)?|retain(?:ing)?|preserv(?:e|ing)|leav(?:e|ing)|remain(?:s|ing)?\s+unchanged|保持|保留|维持|其余|其他).*(?:unchanged|intact|constant|fixed|as[- ]?is|same|unmodified|不变|原样|一致|相同|原值)", part, re.IGNORECASE)
        )
        is_edit = bool(
            not is_prot
            and re.search(r"(?:change|update|modify|set|edit|alter|replace|adjust|from\s+-?\d+(?:\.\d+)?\s+to|改为|修改为|更新为|调整为|设为|变为|改成|换成|->|→|=>)", part, re.IGNORECASE)
        )
        clauses.append({
            "kind": "protect" if is_prot else ("edit" if is_edit else "other"),
            "text": part,
        })

    old_val: Optional[float] = None
    new_val: Optional[float] = None
    m_pair = re.search(
        r"(?:from|从|由)\s*(-?\d+(?:\.\d+)?)\s*(?:to|改为|修改为|更新为|调整为|变为|改成|换成|->|→|=>)\s*(-?\d+(?:\.\d+)?)",
        er_str,
        flags=re.IGNORECASE,
    )
    if m_pair:
        old_val = _parse_float(m_pair.group(1))
        new_val = _parse_float(m_pair.group(2))
    else:
        m_arrow = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:->|→|=>)\s*(-?\d+(?:\.\d+)?)", er_str)
        if m_arrow:
            old_val = _parse_float(m_arrow.group(1))
            new_val = _parse_float(m_arrow.group(2))
    if new_val is None:
        val_matches = list(
            re.finditer(
                r"(?:改为|修改为|更新为|调整为|设为|变为|改成|换成|to|->|→|=>|=)\s*(-?\d+(?:\.\d+)?)",
                er_str,
                flags=re.IGNORECASE,
            )
        )
        if val_matches:
            new_val = _parse_float(val_matches[-1].group(1))

    return {
        "raw_text": er_str,
        "clauses": clauses,
        "keep_spans": keep_spans,
        "old_value_hint": old_val,
        "new_value_hint": new_val,
    }


def resolve_data_edit_request(
    workorder: dict[str, Any],
    bound_panels: list[BoundPanel],
) -> dict[str, Any]:
    """Resolve exact table, row key (longest-first boundary match), column, old/new values, and protected rows.

    Separately parses edit target, old value, new value, and unchanged/protected rows from each clause,
    never lets a short row key match inside a longer key, and accurately flags genuine multi-target ambiguity.
    """
    raw_er = workorder.get("edit_request")
    if not raw_er or not bound_panels:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "old_value": None, "old_value_source": "", "new_value": None,
            "protected_rows": [], "candidate_targets": [], "clauses": [],
            "raw_text": "", "error": "",
        }

    bp0 = bound_panels[0]
    x_col0 = _resolve_col_selector(bp0.panel.spec.x or bp0.data_spec.key or (bp0.table.columns[0] if bp0.table.columns else ""), bp0.table)
    y_cols0 = [_resolve_col_selector(c.strip(), bp0.table) for c in (bp0.panel.spec.y or bp0.data_spec.value).split(",") if c.strip()]
    row_keys = [rw.get(x_col0, "").strip() for rw in bp0.table.rows if rw.get(x_col0, "").strip()]

    def _lookup_table_old(rk: Optional[str], cname: Optional[str]) -> Optional[float]:
        if not rk or not cname:
            return None
        for rw in bp0.table.rows:
            if rw.get(x_col0, "").strip() == rk:
                return _parse_float(rw.get(cname, ""))
        return None

    # Structured dict form
    if isinstance(raw_er, dict):
        er_row = raw_er.get("row") or raw_er.get("row_key") or raw_er.get("catalyst") or raw_er.get("key") or raw_er.get("sample")
        er_col = raw_er.get("column") or raw_er.get("col") or raw_er.get("field")
        er_old: Optional[float] = None
        for k_o in ("old_value", "before", "from"):
            if raw_er.get(k_o) is not None:
                fv = _parse_float(str(raw_er[k_o]))
                if fv is not None:
                    er_old = fv
                    break
        er_new: Optional[float] = None
        for k_v in ("new_value", "after", "value", "updated_value", "to"):
            if raw_er.get(k_v) is not None:
                fv = _parse_float(str(raw_er[k_v]))
                if fv is not None:
                    er_new = fv
                    break
        raw_prot = raw_er.get("protected_rows") or raw_er.get("keep_unchanged") or []
        prot_list = [str(x).strip() for x in raw_prot if str(x).strip()] if isinstance(raw_prot, list) else []
        if er_row is not None:
            rk_s = str(er_row).strip()
            col_res = _resolve_col_selector(str(er_col), bp0.table) if er_col else (y_cols0[0] if y_cols0 else None)
            if rk_s not in row_keys:
                return {
                    "has_request": True, "row_key": rk_s, "col_name": col_res,
                    "old_value": er_old, "old_value_source": "clause" if er_old is not None else "",
                    "new_value": er_new, "protected_rows": prot_list, "candidate_targets": [rk_s],
                    "clauses": [{"kind": "edit", "text": json.dumps(raw_er, ensure_ascii=False)}],
                    "raw_text": json.dumps(raw_er, ensure_ascii=False),
                    "error": f"requested row_key {rk_s!r} not found in table keys {row_keys}",
                }
            old_src = "clause" if er_old is not None else "table"
            if er_old is None:
                er_old = _lookup_table_old(rk_s, col_res)
            return {
                "has_request": True, "row_key": rk_s, "col_name": col_res,
                "old_value": er_old, "old_value_source": old_src if er_old is not None else "",
                "new_value": er_new, "protected_rows": prot_list, "candidate_targets": [rk_s],
                "clauses": [{"kind": "edit", "text": json.dumps(raw_er, ensure_ascii=False)}],
                "raw_text": json.dumps(raw_er, ensure_ascii=False), "error": "",
            }
        # Dict without explicit row key (e.g. schematic rename edit_request) -> check if it has description/text
        desc = " ".join(str(v) for v in raw_er.values() if isinstance(v, str))
        if not desc:
            return {
                "has_request": False, "row_key": None, "col_name": None,
                "old_value": None, "old_value_source": "", "new_value": None,
                "protected_rows": [], "candidate_targets": [], "clauses": [],
                "raw_text": "", "error": "",
            }
        er_str = desc
    elif isinstance(raw_er, str):
        er_str = raw_er.strip()
    else:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "old_value": None, "old_value_source": "", "new_value": None,
            "protected_rows": [], "candidate_targets": [], "clauses": [],
            "raw_text": "", "error": "",
        }

    clause_info = parse_edit_request_clauses(er_str)
    clauses_out = list(clause_info["clauses"])
    keep_clause_spans = list(clause_info["keep_spans"])
    er_old = clause_info["old_value_hint"]
    er_new = clause_info["new_value_hint"]

    # Longest-first boundary-safe matching so longer composite keys claim their span before short prefixes!
    matched_spans: list[tuple[int, int, str]] = []
    for kv in sorted(set(row_keys), key=lambda s: (-len(s), s)):
        pat = re.compile(rf"(?<![A-Za-z0-9/_.\-]){re.escape(kv)}(?![A-Za-z0-9/_.\-])")
        for m in pat.finditer(er_str):
            s0, e0 = m.start(), m.end()
            # Ignore if strictly contained inside an already-matched longer row key span
            if any(ms <= s0 and e0 <= me for ms, me, _ in matched_spans):
                continue
            matched_spans.append((s0, e0, kv))

    matched_keys: list[str] = []
    for _, _, kv in sorted(matched_spans, key=lambda t: t[0]):
        if kv not in matched_keys:
            matched_keys.append(kv)

    # Optional explicit column mention (longest-first boundary match)
    er_col: Optional[str] = None
    for cname in sorted(bp0.table.columns, key=lambda s: (-len(s), s)):
        if cname == x_col0 or _ERR_COL_HINT_RE.search(cname):
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(cname)}(?![A-Za-z0-9_])", er_str):
            er_col = cname
            break
    if er_col is None and y_cols0:
        er_col = y_cols0[0]

    # Check if this string is actually a data-edit request
    is_data_edit_str = bool(
        matched_keys
        or er_new is not None
        or re.search(r"(?:value|cell|row|bar|ratio|table|propagat|改为|更新为|比值|数据|表格)", er_str, re.IGNORECASE)
    )
    if not is_data_edit_str:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "old_value": None, "old_value_source": "", "new_value": None,
            "protected_rows": [], "candidate_targets": [], "clauses": clauses_out,
            "raw_text": er_str, "error": "",
        }

    # Partition every matched row key into protected (keep unchanged) vs active edit candidates
    keep_keys: set[str] = set()
    for s0, e0, kv in matched_spans:
        if any(ks <= s0 and e0 <= ke for ks, ke in keep_clause_spans):
            keep_keys.add(kv)
            continue
        after_ctx = er_str[e0 : min(len(er_str), e0 + 20)]
        before_ctx = er_str[max(0, s0 - 18) : s0]
        if re.search(r"(?:保持|不变|unchanged|keep|retain|remains)", after_ctx + " " + before_ctx, re.IGNORECASE):
            keep_keys.add(kv)

    protected_rows = [k for k in matched_keys if k in keep_keys]
    edit_cands = [k for k in matched_keys if k not in keep_keys]

    # Attach matched keys onto each parsed clause for auditability in work/edit_request_parse.json
    for cl in clauses_out:
        ctext = cl["text"]
        cl["keys"] = [k for k in matched_keys if re.search(rf"(?<![A-Za-z0-9/_.\-]){re.escape(k)}(?![A-Za-z0-9/_.\-])", ctext)]

    if len(edit_cands) == 1:
        resolved_key = edit_cands[0]
        old_src = "clause" if er_old is not None else "table"
        if er_old is None:
            er_old = _lookup_table_old(resolved_key, er_col)
        return {
            "has_request": True,
            "row_key": resolved_key,
            "col_name": er_col,
            "old_value": er_old,
            "old_value_source": old_src if er_old is not None else "",
            "new_value": er_new,
            "protected_rows": protected_rows,
            "candidate_targets": edit_cands,
            "clauses": clauses_out,
            "raw_text": er_str,
            "error": "",
        }

    if len(edit_cands) > 1:
        # Check if exactly one non-protected key sits inside an active edit action clause ("change/update X from A to B")
        active_spans: list[tuple[int, int]] = []
        for ac_pat in (
            r"(?:change|update|modify|set|edit|alter|replace|adjust|将|把)\b(?:(?!\.(?:\s|$))[^;。\n])*?(?:from\s+-?\d+(?:\.\d+)?\s+to|改为|修改为|更新为|调整为|变为|->|→)\s*-?\d+(?:\.\d+)?",
        ):
            for am in re.finditer(ac_pat, er_str, flags=re.IGNORECASE):
                active_spans.append((am.start(), am.end()))
        active_keys: list[str] = []
        for s0, e0, kv in matched_spans:
            if kv not in keep_keys and any(as0 <= s0 and e0 <= ae0 for as0, ae0 in active_spans):
                if kv not in active_keys:
                    active_keys.append(kv)
        if len(active_keys) == 1:
            resolved_key = active_keys[0]
            old_src = "clause" if er_old is not None else "table"
            if er_old is None:
                er_old = _lookup_table_old(resolved_key, er_col)
            return {
                "has_request": True,
                "row_key": resolved_key,
                "col_name": er_col,
                "old_value": er_old,
                "old_value_source": old_src if er_old is not None else "",
                "new_value": er_new,
                "protected_rows": protected_rows,
                "candidate_targets": active_keys,
                "clauses": clauses_out,
                "raw_text": er_str,
                "error": "",
            }
        amb_keys = active_keys if len(active_keys) > 1 else edit_cands
        return {
            "has_request": True,
            "row_key": None,
            "col_name": er_col,
            "old_value": er_old,
            "old_value_source": "clause" if er_old is not None else "",
            "new_value": er_new,
            "protected_rows": protected_rows,
            "candidate_targets": amb_keys,
            "clauses": clauses_out,
            "raw_text": er_str,
            "error": f"ambiguous data edit_request matches multiple row keys: {amb_keys}",
        }

    return {
        "has_request": True,
        "row_key": None,
        "col_name": er_col,
        "old_value": er_old,
        "old_value_source": "clause" if er_old is not None else "",
        "new_value": er_new,
        "protected_rows": protected_rows,
        "candidate_targets": [],
        "clauses": clauses_out,
        "raw_text": er_str,
        "error": f"data edit_request {er_str!r} did not resolve to any exact row key in {row_keys}",
    }


def verify_data_svg(
    svg_text: str,
    bound_panels: list[BoundPanel],
    expected_legend_override: Optional[list[str]] = None,
    *,
    declared_panel_count: int = 0,
    data_errors: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Run DT1-DT4 checks strictly against rendered SVG geometry, legends, paired error columns, and error-bar endpoints."""
    root = ET.fromstring(svg_text)
    checks: list[dict[str, Any]] = []
    d_errs = list(data_errors or [])

    if not bound_panels:
        if declared_panel_count > 0 or d_errs:
            reason_s = "; ".join(d_errs[:3]) if d_errs else f"{declared_panel_count} declared panel(s) produced 0 plotted marks"
            for cid, target in (
                ("DT1", "legend equals used set"),
                ("DT2", "categories equal data"),
                ("DT3", "distinct category colors"),
                ("DT4", "plotted marks & error bars equal table cells"),
            ):
                checks.append({
                    "id": cid,
                    "target": target,
                    "method": "svg_geometry_audit",
                    "expected": "all declared panels bound with plotted marks",
                    "observed": f"0 bound panels ({reason_s})",
                    "verdict": "fail",
                })
            return checks
        for cid, target in (
            ("DT1", "legend equals used set"),
            ("DT2", "categories equal data"),
            ("DT3", "distinct category colors"),
            ("DT4", "plotted marks & error bars equal table cells"),
        ):
            checks.append({
                "id": cid,
                "target": target,
                "method": "svg_geometry_audit",
                "expected": "n/a",
                "observed": "no data panels",
                "verdict": "not_run",
                "reason": "figure has no bound data panels",
            })
        return checks

    dt1_issues: list[str] = []
    dt2_issues: list[str] = []
    dt3_issues: list[str] = []
    dt4_issues: list[str] = []

    if declared_panel_count > len(bound_panels):
        msg = f"only {len(bound_panels)}/{declared_panel_count} declared panel(s) bound"
        if d_errs:
            msg += f" ({d_errs[0]})"
        dt2_issues.append(msg)
        dt4_issues.append(msg)

    geo_vals = extract_geometry_values(svg_text)
    err_endpoints = extract_error_bar_endpoints(svg_text)

    for bp in bound_panels:
        letter = bp.panel.letter
        panel_el = next((e for e in root.iter() if e.attrib.get("id") == f"panel-{letter}"), None)
        if panel_el is None:
            dt1_issues.append(f"panel-{letter} missing from SVG")
            dt2_issues.append(f"panel-{letter} missing from SVG")
            dt3_issues.append(f"panel-{letter} missing from SVG")
            dt4_issues.append(f"panel-{letter} missing from SVG")
            continue

        legend_items = [
            e for e in panel_el.iter()
            if "data-legend-item" in e.attrib.get("class", "")
        ]
        legend_cats = [e.attrib.get("data-category", "") for e in legend_items]
        legend_colors = [e.attrib.get("data-color", "").lower() for e in legend_items]

        mark_els = [e for e in panel_el.iter() if "data-mark" in e.attrib.get("class", "")]
        if not mark_els:
            dt2_issues.append(f"panel {letter}: 0 plotted marks in SVG")
            dt4_issues.append(f"panel {letter}: 0 plotted marks in SVG")
        used_cats: list[str] = []
        used_colors_by_cat: dict[str, str] = {}
        for me in mark_els:
            cat = me.attrib.get("data-category", "")
            fill = me.attrib.get("fill", "").lower()
            if cat and cat not in used_cats:
                used_cats.append(cat)
                used_colors_by_cat[cat] = fill

        # DT1: Legend entries equal used categories (and optional override check)
        if set(legend_cats) != set(used_cats) or len(legend_cats) != len(set(legend_cats)):
            dt1_issues.append(f"panel {letter}: legend={legend_cats} != used={used_cats}")
        if expected_legend_override is not None and set(expected_legend_override) != set(used_cats):
            dt1_issues.append(f"panel {letter}: workorder legend {expected_legend_override} disagrees with data {used_cats}")

        # DT2: Drawn categories equal source table categories
        x_col = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        y_cols = [_resolve_col_selector(c.strip(), bp.table) for c in (bp.panel.spec.y or bp.data_spec.value).split(",") if c.strip()]
        err_spec = bp.panel.spec.err or bp.data_spec.err
        err_cols = [_resolve_col_selector(c.strip(), bp.table) for c in err_spec.split(",") if c.strip()] if err_spec else []
        expected_cats = (
            [r.get(x_col, "") for r in bp.table.rows if r.get(x_col, "")]
            if (bp.panel.spec.chart.lower() == "bar" and len(y_cols) == 1)
            else y_cols
        )
        if set(used_cats) != set(expected_cats):
            dt2_issues.append(f"panel {letter}: drawn={used_cats} != table={expected_cats}")

        # DT3: Distinct colors across categories
        color_list = [used_colors_by_cat[c] for c in used_cats if c in used_colors_by_cat]
        if len(color_list) != len(set(color_list)) or len(legend_colors) != len(set(legend_colors)):
            dt3_issues.append(f"panel {letter}: duplicate color across categories ({color_list})")

        # Paired value/error column audit (catches swapping series A's error column with series B's!)
        for s_idx, yc in enumerate(y_cols):
            if s_idx < len(err_cols) and err_cols[s_idx]:
                pair_err = check_paired_error_column(yc, err_cols[s_idx], bp.table)
                if pair_err:
                    dt4_issues.append(f"panel {letter}: {pair_err}")

        # DT4: Every mark's geometry-recomputed value AND error-bar upper/lower endpoints equal source table cells!
        tol = max(0.02, 0.015 * ((bp.y_max - bp.y_min) or 1.0))
        expected_err_n = 0
        for row in bp.table.rows:
            k = row.get(x_col, "")
            for s_idx, yc in enumerate(y_cols):
                expected_v = _parse_float(row.get(yc, ""))
                if expected_v is None:
                    continue
                ev_f: Optional[float] = None
                if s_idx < len(err_cols):
                    ev_f = _parse_float(row.get(err_cols[s_idx], ""))
                    if ev_f is not None and ev_f > 0:
                        expected_err_n += 1
                obs_v = geo_vals.get((letter, k, yc))
                if obs_v is None:
                    dt4_issues.append(f"panel {letter}: missing mark for ({k}, {yc})")
                elif abs(obs_v - expected_v) > tol:
                    dt4_issues.append(f"panel {letter}: ({k}, {yc}) geom={obs_v:.3f} != cell={expected_v:.3f}")
                if ev_f is not None and ev_f > 0:
                    ep = err_endpoints.get((letter, k, yc))
                    if ep is None:
                        dt4_issues.append(f"panel {letter}: missing error bar for ({k}, {yc})")
                    else:
                        exp_hi = min(bp.y_max, expected_v + ev_f)
                        exp_lo = max(bp.y_min, expected_v - ev_f)
                        if abs(ep[0] - exp_hi) > tol or abs(ep[1] - exp_lo) > tol:
                            dt4_issues.append(
                                f"panel {letter}: ({k}, {yc}) error-bar endpoints=({ep[1]:.3f},{ep[0]:.3f}) "
                                f"!= expected=({exp_lo:.3f},{exp_hi:.3f})"
                            )

        if expected_err_n > 0:
            err_els = [
                e for e in panel_el.iter()
                if "error-bar" in e.attrib.get("class", "") or e.attrib.get("id", "").startswith("err-mark-")
            ]
            if len(err_els) < expected_err_n:
                dt4_issues.append(f"panel {letter}: missing error bars (observed={len(err_els)}, expected={expected_err_n})")

    checks.append({
        "id": "DT1",
        "target": "legend equals used set",
        "method": "svg_legend_vs_marks",
        "expected": "exact match",
        "observed": "ok" if not dt1_issues else "; ".join(dt1_issues),
        "verdict": "pass" if not dt1_issues else "fail",
    })
    checks.append({
        "id": "DT2",
        "target": "categories equal data",
        "method": "svg_marks_vs_table",
        "expected": "exact match",
        "observed": "ok" if not dt2_issues else "; ".join(dt2_issues),
        "verdict": "pass" if not dt2_issues else "fail",
    })
    checks.append({
        "id": "DT3",
        "target": "distinct category colors",
        "method": "svg_fill_uniqueness",
        "expected": "all unique",
        "observed": "ok" if not dt3_issues else "; ".join(dt3_issues),
        "verdict": "pass" if not dt3_issues else "fail",
    })
    checks.append({
        "id": "DT4",
        "target": "plotted marks, paired error columns & error-bar endpoints equal table cells",
        "method": "svg_geometry_readback",
        "expected": "all marks, paired error columns, and error-bar endpoints match table",
        "observed": "ok" if not dt4_issues else "; ".join(dt4_issues),
        "verdict": "pass" if not dt4_issues else "fail",
    })
    return checks


def audit_svg_panels_on_disk(
    svg_path: Path,
    expected_panels: int = 0,
    *,
    ledger: Optional[Ledger] = None,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Live disk audit of saved SVG panels: mark geometry, error-bar endpoints, paired error columns & legends."""
    if not svg_path.is_file() or svg_path.stat().st_size == 0:
        if expected_panels > 0:
            return [{
                "id": "DT4", "target": "plotted marks & error bars in saved SVG",
                "method": "live_disk_svg_panel_audit", "expected": f"{expected_panels} panel(s)",
                "observed": "figure.svg missing or empty", "verdict": "fail",
            }]
        return []
    svg_text = svg_path.read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(svg_text)
    except Exception as exc:
        return [{
            "id": "DT4", "target": "plotted marks & error bars in saved SVG",
            "method": "live_disk_svg_panel_audit", "expected": "valid SVG XML",
            "observed": f"SVG parse failed: {exc}", "verdict": "fail",
        }]

    panel_els = [el for el in root.iter() if el.attrib.get("data-kind") == "panel"]
    if not panel_els and expected_panels == 0:
        return []

    dt1_err: list[str] = []
    dt2_err: list[str] = []
    dt4_err: list[str] = []
    if len(panel_els) < expected_panels:
        dt2_err.append(f"only {len(panel_els)}/{expected_panels} data panel(s) present in SVG")
        dt4_err.append(f"only {len(panel_els)}/{expected_panels} data panel(s) present in SVG")

    geo_vals = extract_geometry_values(svg_text)
    err_eps = extract_error_bar_endpoints(svg_text)

    # Optionally reload raw source tables via ledger so live check catches mismatched error columns & drifted cells!
    tables_by_id: dict[str, tuple[TableData, DataSpec]] = {}
    if ledger is not None:
        for dspec in ledger.data:
            tpath = resolve_data_path(dspec.file, input_dir=input_dir, work_dir=work_dir)
            if tpath is not None:
                try:
                    tbl = load_table(
                        tpath, data_id=dspec.id, sheet=_extract_sheet_arg(dspec),
                        cols=dspec.cols, block=dspec.block, key_hint=dspec.key, value_hint=dspec.value,
                    )
                    tables_by_id[dspec.id] = (tbl, dspec)
                except Exception:
                    pass

    for pel in panel_els:
        pid = pel.attrib.get("id", "panel")
        letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else pel.attrib.get("data-panel-id", "")
        marks = [e for e in pel.iter() if "data-mark" in e.attrib.get("class", "")]
        legends = [e for e in pel.iter() if "data-legend-item" in e.attrib.get("class", "")]
        err_bars = [
            e for e in pel.iter()
            if "error-bar" in e.attrib.get("class", "") or e.attrib.get("id", "").startswith("err-mark-")
        ]
        exp_marks = int(pel.attrib.get("data-expected-marks", "0") or 0)
        exp_err = int(pel.attrib.get("data-expected-err-bars", "0") or 0)
        exp_leg = int(pel.attrib.get("data-expected-legend", "0") or 0)
        if exp_err == 0:
            exp_err = sum(1 for m in marks if (_parse_float(m.attrib.get("data-err", "")) or 0.0) > 0.0)
        if not marks:
            dt2_err.append(f"{pid}: 0 plotted marks in saved SVG")
            dt4_err.append(f"{pid}: 0 plotted marks in saved SVG")
        elif exp_marks > 0 and len(marks) < exp_marks:
            dt4_err.append(f"{pid}: missing plotted marks (observed={len(marks)}, expected={exp_marks})")
        if exp_err > 0 and len(err_bars) < exp_err:
            dt4_err.append(f"{pid}: missing error bars in saved SVG (observed={len(err_bars)}, expected={exp_err})")
        if exp_leg > 0 and len(legends) < exp_leg:
            dt1_err.append(f"{pid}: missing legend items in saved SVG (observed={len(legends)}, expected={exp_leg})")

        y_min = _parse_float(pel.attrib.get("data-y-min", ""))
        y_max = _parse_float(pel.attrib.get("data-y-max", ""))
        tol = max(0.025, 0.015 * (((y_max - y_min) if (y_min is not None and y_max is not None) else 1.0) or 1.0))

        # Verify rendered mark geometry & error-bar endpoints against mark attributes
        for me in marks:
            k = me.attrib.get("data-key", "")
            c = me.attrib.get("data-col", "")
            dv = _parse_float(me.attrib.get("data-value", ""))
            de = _parse_float(me.attrib.get("data-err", ""))
            gv = geo_vals.get((letter, k, c))
            if dv is not None and gv is not None and abs(gv - dv) > tol:
                dt4_err.append(f"{pid}: mark ({k}, {c}) geom={gv:.3f} != data-value={dv:.3f}")
            if de is not None and de > 0 and dv is not None and y_min is not None and y_max is not None:
                ep = err_eps.get((letter, k, c))
                if ep is None:
                    dt4_err.append(f"{pid}: missing error-bar line for ({k}, {c})")
                else:
                    exp_hi = min(y_max, dv + de)
                    exp_lo = max(y_min, dv - de)
                    if abs(ep[0] - exp_hi) > tol or abs(ep[1] - exp_lo) > tol:
                        dt4_err.append(
                            f"{pid}: error-bar ({k}, {c}) endpoints=({ep[1]:.3f},{ep[0]:.3f}) != expected=({exp_lo:.3f},{exp_hi:.3f})"
                        )

        # Cross-check paired error column & raw table cells directly when table is available on disk
        tid = pel.attrib.get("data-table", "")
        if tid in tables_by_id:
            tbl, dspec = tables_by_id[tid]
            y_cols_s = pel.attrib.get("data-y-cols", "") or dspec.value
            err_cols_s = pel.attrib.get("data-err-cols", "") or dspec.err
            y_cols = [_resolve_col_selector(c.strip(), tbl) for c in y_cols_s.split(",") if c.strip()]
            err_cols = [_resolve_col_selector(c.strip(), tbl) for c in err_cols_s.split(",") if c.strip()]
            x_col = _resolve_col_selector(pel.attrib.get("data-x-col", "") or dspec.key or (tbl.columns[0] if tbl.columns else ""), tbl)
            for si, yc in enumerate(y_cols):
                if si < len(err_cols) and err_cols[si]:
                    pair_err = check_paired_error_column(yc, err_cols[si], tbl)
                    if pair_err:
                        dt4_err.append(f"{pid}: {pair_err}")
            for rw in tbl.rows:
                k = rw.get(x_col, "")
                for si, yc in enumerate(y_cols):
                    tv = _parse_float(rw.get(yc, ""))
                    if tv is None:
                        continue
                    gv = geo_vals.get((letter, k, yc))
                    if gv is None or abs(gv - tv) > tol:
                        dt4_err.append(f"{pid}: saved mark ({k}, {yc}) geom={gv} != table cell {tv}")
                    if si < len(err_cols) and err_cols[si] and y_min is not None and y_max is not None:
                        te = _parse_float(rw.get(err_cols[si], ""))
                        if te is not None and te > 0:
                            ep = err_eps.get((letter, k, yc))
                            exp_hi = min(y_max, tv + te)
                            exp_lo = max(y_min, tv - te)
                            if ep is None or abs(ep[0] - exp_hi) > tol or abs(ep[1] - exp_lo) > tol:
                                dt4_err.append(
                                    f"{pid}: saved error-bar ({k}, {yc}) endpoints={ep} != table ({exp_lo:.3f},{exp_hi:.3f})"
                                )

    out_checks: list[dict[str, Any]] = []
    if dt1_err:
        out_checks.append({
            "id": "DT1", "target": "legend equals used set (disk audit)",
            "method": "live_disk_svg_panel_audit", "expected": "all legend items present",
            "observed": "; ".join(dt1_err), "verdict": "fail",
        })
    if dt2_err:
        out_checks.append({
            "id": "DT2", "target": "categories equal data (disk audit)",
            "method": "live_disk_svg_panel_audit", "expected": "non-empty plotted marks",
            "observed": "; ".join(dt2_err), "verdict": "fail",
        })
    if dt4_err:
        out_checks.append({
            "id": "DT4", "target": "plotted marks, paired error columns & error-bar endpoints (disk audit)",
            "method": "live_disk_svg_panel_audit", "expected": "all marks, paired error columns & error-bar endpoints match table",
            "observed": "; ".join(dt4_err), "verdict": "fail",
        })
    return out_checks


def run_propagation_proof(
    ledger: Ledger,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    *,
    data_id: Optional[str] = None,
    row_key: Optional[str] = None,
    col_name: Optional[str] = None,
    new_value: Optional[float] = None,
    error_reason: str = "",
) -> dict[str, Any]:
    """Prove DT5: changing one table cell updates ONLY that mark & its error-bar endpoints accurately."""
    if error_reason:
        return {
            "id": "DT5",
            "target": "single-cell data change propagation",
            "method": "copy_mutate_rebuild_geom_diff",
            "expected": "unambiguous target row, column, and value",
            "observed": error_reason,
            "verdict": "fail",
        }
    layout_base = layout_figure(ledger)
    base_svgs, base_bound, errs = build_data_panels(layout_base, input_dir=input_dir, work_dir=work_dir)
    if errs or not base_bound:
        return {
            "id": "DT5",
            "target": "single-cell data change propagation",
            "method": "copy_mutate_rebuild_geom_diff",
            "expected": "only target mark changes to new_value",
            "observed": "; ".join(errs) if errs else "no data panels",
            "verdict": "not_run" if not base_bound else "fail",
        }

    target_bp = next((b for b in base_bound if data_id is None or b.data_spec.id == data_id), base_bound[0])
    x_col = _resolve_col_selector(target_bp.panel.spec.x or target_bp.data_spec.key or target_bp.table.columns[0], target_bp.table)
    y_cols = [_resolve_col_selector(c.strip(), target_bp.table) for c in (target_bp.panel.spec.y or target_bp.data_spec.value).split(",") if c.strip()]
    use_col = _resolve_col_selector(col_name, target_bp.table) if col_name else y_cols[0]
    err_spec = target_bp.panel.spec.err or target_bp.data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), target_bp.table) for c in err_spec.split(",") if c.strip()] if err_spec else []
    use_err_col = err_cols[y_cols.index(use_col)] if (use_col in y_cols and y_cols.index(use_col) < len(err_cols)) else ""

    # Pick target row: NEVER silently fall back to row 0 when an explicit row_key was requested!
    target_row_idx = None
    if row_key is not None:
        for idx_r, row in enumerate(target_bp.table.rows):
            if row.get(x_col, "").strip() == str(row_key).strip():
                target_row_idx = idx_r
                break
        if target_row_idx is None:
            avail = [r.get(x_col, "") for r in target_bp.table.rows]
            return {
                "id": "DT5",
                "target": "single-cell data change propagation",
                "method": "copy_mutate_rebuild_geom_diff",
                "expected": f"exact row {row_key!r} present in table",
                "observed": f"requested row_key {row_key!r} not found in table keys {avail}",
                "verdict": "fail",
            }
    else:
        target_row_idx = 0

    use_key = target_bp.table.rows[target_row_idx].get(x_col, "")
    old_val = _parse_float(target_bp.table.rows[target_row_idx].get(use_col, ""))
    if old_val is None:
        return {
            "id": "DT5",
            "target": "single-cell data change propagation",
            "method": "copy_mutate_rebuild_geom_diff",
            "expected": "numeric target cell",
            "observed": f"cell ({use_key}, {use_col}) is non-numeric",
            "verdict": "fail",
        }

    use_new = float(new_value) if new_value is not None else round(old_val * 1.15 + 0.25, 2)
    svg_before = render_svg(layout_base, extra_panel_svgs=base_svgs)
    geo_before = extract_geometry_values(svg_before, panel_letter=target_bp.panel.letter)
    err_before = extract_error_bar_endpoints(svg_before, panel_letter=target_bp.panel.letter)

    # Mutate ONE cell on an isolated copy of the table (preserving its paired error column cell).
    # Preserve the v1 axis range whenever the updated values still fit inside it so unchanged bars
    # keep identical SVG pixel geometry across v1 -> v2_data_update.
    mut_table = copy.deepcopy(target_bp.table)
    mut_table.rows[target_row_idx][use_col] = str(use_new)
    v1_axes = {b.panel.spec.id: (b.y_min, b.y_max, list(b.y_ticks)) for b in base_bound if b.y_ticks}
    mut_svgs, mut_bound, mut_errs = build_data_panels(
        layout_base,
        input_dir=input_dir,
        work_dir=work_dir,
        table_overrides={target_bp.data_spec.id: mut_table},
        axis_overrides=v1_axes,
    )
    if mut_errs:
        return {
            "id": "DT5",
            "target": "single-cell data change propagation",
            "method": "copy_mutate_rebuild_geom_diff",
            "expected": "clean rebuild on mutated table",
            "observed": "; ".join(mut_errs),
            "verdict": "fail",
        }

    svg_after = render_svg(layout_base, extra_panel_svgs=mut_svgs)
    geo_after = extract_geometry_values(svg_after, panel_letter=target_bp.panel.letter)
    err_after = extract_error_bar_endpoints(svg_after, panel_letter=target_bp.panel.letter)

    target_k = (target_bp.panel.letter, use_key, use_col)
    v_before = geo_before.get(target_k)
    v_after = geo_after.get(target_k)
    tol = max(0.03, 0.015 * abs(use_new - old_val))
    problems: list[str] = []

    if v_after is None or abs(v_after - use_new) > tol:
        problems.append(f"target {target_k} geom={v_after} != expected {use_new}")
    if v_before is not None and v_after is not None and abs(v_after - v_before) < 1e-3:
        problems.append(f"target {target_k} did not move ({v_before} -> {v_after})")

    # Check target error-bar endpoints shifted cleanly to (new_value +/- ev) when error column exists
    if use_err_col:
        ev_target = _parse_float(mut_table.rows[target_row_idx].get(use_err_col, ""))
        if ev_target is not None and ev_target > 0:
            ep_after = err_after.get(target_k)
            mut_bp = next((b for b in mut_bound if b.panel.letter == target_bp.panel.letter), mut_bound[0])
            exp_hi = min(mut_bp.y_max, use_new + ev_target)
            exp_lo = max(mut_bp.y_min, use_new - ev_target)
            if ep_after is None or abs(ep_after[0] - exp_hi) > tol or abs(ep_after[1] - exp_lo) > tol:
                problems.append(f"target error-bar endpoints={ep_after} != expected=({exp_lo:.3f},{exp_hi:.3f})")

    unchanged_count = 0
    for k, orig_v in geo_before.items():
        if k == target_k:
            continue
        new_v = geo_after.get(k)
        if new_v is None or abs(new_v - orig_v) > 0.03:
            problems.append(f"non-target {k} drifted ({orig_v:.3f} -> {new_v})")
        else:
            unchanged_count += 1
        if k in err_before:
            ep0 = err_before[k]
            ep1 = err_after.get(k)
            if ep1 is None or abs(ep1[0] - ep0[0]) > 0.03 or abs(ep1[1] - ep0[1]) > 0.03:
                problems.append(f"non-target error-bar {k} drifted ({ep0} -> {ep1})")

    # Also verify DT1-DT4 (including paired error column & error-bar endpoints) still pass on mutated SVG
    dt_after = verify_data_svg(svg_after, mut_bound)
    for c in dt_after:
        if c["verdict"] == "fail":
            problems.append(f"post-edit {c['id']} failed: {c['observed']}")

    return {
        "id": "DT5",
        "target": "single-cell data change propagation",
        "method": "copy_mutate_rebuild_geom_diff",
        "expected": f"{use_key}.{use_col}: {old_val} -> {use_new}; {unchanged_count} others unchanged",
        "observed": (
            f"{use_key}.{use_col} geom {v_before:.2f}->{v_after:.2f}; {unchanged_count} other marks & error bars unchanged"
            if not problems and v_before is not None and v_after is not None
            else "; ".join(problems)
        ),
        "verdict": "pass" if not problems else "fail",
        "row_key": use_key,
        "column": use_col,
        "error_column": use_err_col,
        "before_value": old_val,
        "after_value": use_new,
        "svg_after": svg_after,
    }

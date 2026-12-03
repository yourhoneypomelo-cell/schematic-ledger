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


def _load_xlsx_rows_pure_python(path: Path, sheet_name: str = "") -> tuple[list[str], list[list[str]]]:
    """Pure-Python stdlib reader for .xlsx worksheets (zero third-party dependencies)."""
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        # 1. Shared strings table
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if _local_tag(si.tag) == "si":
                    parts = [t.text or "" for t in si.iter() if _local_tag(t.tag) == "t"]
                    shared.append("".join(parts))

        # 2. Map sheet name -> worksheet XML path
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

        chosen_target = sheet_targets[0][1]
        if sheet_name:
            sl = sheet_name.strip().lower()
            for sname, tgt in sheet_targets:
                if sname.lower() == sl:
                    chosen_target = tgt
                    break

        ws_root = ET.fromstring(zf.read(chosen_target))
        grid_rows: list[list[str]] = []
        for row_el in ws_root.iter():
            if _local_tag(row_el.tag) != "row":
                continue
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
                        val_str = v_el.text.strip()
                        # Clean float formatting like "12.0" only if exact integer representation
                        if ctype == "" and re.match(r"^-?\d+\.0$", val_str):
                            val_str = val_str[:-2]
                row_vals[c_idx] = val_str.strip()
            if row_vals:
                max_c = max(row_vals.keys())
                arr = [row_vals.get(i, "") for i in range(max_c + 1)]
                if any(arr):
                    grid_rows.append(arr)

    if not grid_rows:
        return [], []

    # Skip leading single-cell title banner rows (common in Nature Source Data .xlsx workbooks)
    header_idx = 0
    for idx_r, arr in enumerate(grid_rows[:6]):
        non_empty = [x for x in arr if x]
        if len(non_empty) >= 2:
            header_idx = idx_r
            break
    header = [h.strip() or f"col{i + 1}" for i, h in enumerate(grid_rows[header_idx])]
    body = grid_rows[header_idx + 1 :]
    return header, body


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


def load_table(path: Path, data_id: str = "B", sheet: str = "") -> TableData:
    """Load CSV, TSV, XLSX, or JSON list-of-dicts table with exact string preservation."""
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        try:
            cols, body = _load_xlsx_rows_pure_python(path, sheet_name=sheet)
        except Exception:
            # Optional openpyxl fallback for exotic workbooks
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
            ws = wb[sheet] if (sheet and sheet in wb.sheetnames) else wb.active
            raw_rows = [
                ["" if v is None else str(v).strip() for v in r]
                for r in ws.iter_rows(values_only=True)
                if any(v is not None and str(v).strip() for v in r)
            ]
            wb.close()
            if not raw_rows:
                return TableData(data_id=data_id, path=path, columns=[], rows=[])
            h_i = next((i for i, r in enumerate(raw_rows[:6]) if sum(1 for x in r if x) >= 2), 0)
            cols = [c or f"col{i + 1}" for i, c in enumerate(raw_rows[h_i])]
            body = raw_rows[h_i + 1 :]
        rows: list[dict[str, str]] = []
        for r_idx, arr in enumerate(body, 1):
            row: dict[str, str] = {"_row_idx": str(r_idx)}
            for c_i, c_name in enumerate(cols):
                row[c_name] = arr[c_i].strip() if c_i < len(arr) else ""
            if any(row.get(c, "") for c in cols):
                rows.append(row)
        return TableData(data_id=data_id, path=path, columns=cols, rows=rows)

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
    # Convert FE_Oxygenates / FE_C2H4 -> FE_{Oxygenates} / FE_{C2H4} (protecting the subscript '_')
    s = re.sub(r"\b([A-Z]{1,3})_([A-Za-z0-9]+)\b", r"\1<SUB>{\2}", s)
    s = s.replace("_", " ").replace("<SUB>", "_")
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
) -> BoundPanel:
    """Render a publication-grade bar or line chart SVG fragment inside `placed_panel.rect`."""
    pspec = placed_panel.spec
    r = placed_panel.rect
    letter = placed_panel.letter
    font_stack = _font_stack(font_family)
    chart = pspec.chart.lower()

    x_col = pspec.x or data_spec.key or (table.columns[0] if table.columns else "")
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    y_cols = [c.strip() for c in y_spec.split(",") if c.strip()]
    err_spec = pspec.err or data_spec.err
    err_cols = [c.strip() for c in err_spec.split(",") if c.strip()] if err_spec else []

    title_raw = pspec.title or (
        f"{_format_sci_label(pspec.unit or y_spec)} by {_format_sci_label(x_col)}"
        if (pspec.unit or y_spec)
        else placed_panel.title
    )
    y_axis_label = _format_sci_label(pspec.unit or data_spec.unit or y_cols[0] if y_cols else "")
    x_axis_label = _format_sci_label(x_col).capitalize() if x_col.islower() else _format_sci_label(x_col)

    # Legend items: categories for single-series bar chart, or series names for multi-series / line chart
    if chart == "bar" and len(y_cols) == 1:
        categories = [row.get(x_col, "") for row in table.rows if row.get(x_col, "")]
        cmap = color_map if color_map is not None else build_color_map(categories)
    else:
        categories = list(y_cols)
        cmap = color_map if color_map is not None else build_color_map(categories)

    # Compute value range
    all_vals: list[float] = []
    all_hi: list[float] = []
    all_lo: list[float] = []
    for row in table.rows:
        for s_idx, yc in enumerate(y_cols):
            fv = _parse_float(row.get(yc, ""))
            if fv is None:
                continue
            ev = 0.0
            if s_idx < len(err_cols):
                ev = _parse_float(row.get(err_cols[s_idx], "")) or 0.0
            all_vals.append(fv)
            all_hi.append(fv + abs(ev))
            all_lo.append(fv - abs(ev))

    if not all_vals:
        all_lo, all_hi = [0.0], [1.0]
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
        f'data-y-min="{_f(y_min)}" data-y-max="{_f(y_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-zero-y="{_f(zero_y_pt)}">',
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
                        f'      <line id="err-{_esc(mark_id)}" x1="{_f(px)}" y1="{_f(eb_y1)}" '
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
    )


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
                tables_cache[dspec.id] = load_table(tpath, data_id=dspec.id, sheet=_extract_sheet_arg(dspec))
            except Exception as exc:
                errors.append(f"Data {dspec.id}: failed to load {dspec.file!r}: {exc}")
                continue
        if dspec.map_target.lower() != "fill":
            continue
        table = tables_cache[dspec.id]
        x_col = dspec.key or (table.columns[0] if table.columns else "")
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
            tables_cache[dspec.id] = load_table(tpath, data_id=dspec.id, sheet=_extract_sheet_arg(dspec))
        table = tables_cache[dspec.id]
        bp = render_data_panel_svg(pp, dspec, table, font_family=layout.font_family)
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


def verify_data_svg(
    svg_text: str,
    bound_panels: list[BoundPanel],
    expected_legend_override: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Run DT1-DT4 checks strictly against rendered SVG geometry & legend elements."""
    root = ET.fromstring(svg_text)
    checks: list[dict[str, Any]] = []

    if not bound_panels:
        for cid, target in (
            ("DT1", "legend equals used set"),
            ("DT2", "categories equal data"),
            ("DT3", "distinct category colors"),
            ("DT4", "plotted marks equal table cells"),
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

    geo_vals = extract_geometry_values(svg_text)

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
        x_col = bp.panel.spec.x or bp.data_spec.key or bp.table.columns[0]
        y_cols = [c.strip() for c in (bp.panel.spec.y or bp.data_spec.value).split(",") if c.strip()]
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

        # DT4: Every mark's geometry-recomputed value equals its source table cell within tolerance
        tol = max(0.02, 0.015 * ((bp.y_max - bp.y_min) or 1.0))
        for row in bp.table.rows:
            k = row.get(x_col, "")
            for yc in y_cols:
                expected_v = _parse_float(row.get(yc, ""))
                if expected_v is None:
                    continue
                obs_v = geo_vals.get((letter, k, yc))
                if obs_v is None:
                    dt4_issues.append(f"panel {letter}: missing mark for ({k}, {yc})")
                elif abs(obs_v - expected_v) > tol:
                    dt4_issues.append(f"panel {letter}: ({k}, {yc}) geom={obs_v:.3f} != cell={expected_v:.3f}")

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
        "target": "plotted marks equal table cells",
        "method": "svg_geometry_readback",
        "expected": "all marks within tolerance",
        "observed": "ok" if not dt4_issues else "; ".join(dt4_issues),
        "verdict": "pass" if not dt4_issues else "fail",
    })
    return checks


def run_propagation_proof(
    ledger: Ledger,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    *,
    data_id: Optional[str] = None,
    row_key: Optional[str] = None,
    col_name: Optional[str] = None,
    new_value: Optional[float] = None,
) -> dict[str, Any]:
    """Prove DT5: changing one table cell updates ONLY that mark's SVG geometry."""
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
    x_col = target_bp.panel.spec.x or target_bp.data_spec.key or target_bp.table.columns[0]
    y_cols = [c.strip() for c in (target_bp.panel.spec.y or target_bp.data_spec.value).split(",") if c.strip()]
    use_col = col_name or y_cols[0]

    # Pick target row (either requested or first numeric row)
    target_row_idx = None
    for idx_r, row in enumerate(target_bp.table.rows):
        if row_key is not None and row.get(x_col) == row_key:
            target_row_idx = idx_r
            break
    if target_row_idx is None:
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

    # Mutate ONE cell on an isolated copy of the table
    mut_table = copy.deepcopy(target_bp.table)
    mut_table.rows[target_row_idx][use_col] = str(use_new)
    mut_svgs, mut_bound, mut_errs = build_data_panels(
        layout_base,
        input_dir=input_dir,
        work_dir=work_dir,
        table_overrides={target_bp.data_spec.id: mut_table},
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

    target_k = (target_bp.panel.letter, use_key, use_col)
    v_before = geo_before.get(target_k)
    v_after = geo_after.get(target_k)
    tol = max(0.03, 0.015 * abs(use_new - old_val))
    problems: list[str] = []

    if v_after is None or abs(v_after - use_new) > tol:
        problems.append(f"target {target_k} geom={v_after} != expected {use_new}")
    if v_before is not None and v_after is not None and abs(v_after - v_before) < 1e-3:
        problems.append(f"target {target_k} did not move ({v_before} -> {v_after})")

    unchanged_count = 0
    for k, orig_v in geo_before.items():
        if k == target_k:
            continue
        new_v = geo_after.get(k)
        if new_v is None or abs(new_v - orig_v) > 0.03:
            problems.append(f"non-target {k} drifted ({orig_v:.3f} -> {new_v})")
        else:
            unchanged_count += 1

    # Also verify DT1-DT4 still pass on mutated SVG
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
            f"{use_key}.{use_col} geom {v_before:.2f}->{v_after:.2f}; {unchanged_count} other marks unchanged"
            if not problems and v_before is not None and v_after is not None
            else "; ".join(problems)
        ),
        "verdict": "pass" if not problems else "fail",
        "row_key": use_key,
        "column": use_col,
        "before_value": old_val,
        "after_value": use_new,
        "svg_after": svg_after,
    }

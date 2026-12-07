"""Data-bound color mapping, bar/line SVG panels, geometry verification (DT1-DT4) and
single-cell propagation proof (DT5) for figkit (W6 / T17, decision D10, AC9).

Plots source table values exactly as given — performs no statistical computation beyond
linear axis scaling. Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import copy
import csv
import io
import json
import math
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import DATA_PALETTE
from .layout import FigureLayout, PlacedPanel, Rect, attach_fill_legend, layout_figure, measure_text_pt, wrap_plain_text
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
    x_min: float = 0.0
    x_max: float = 1.0
    x_ticks: list[float] = field(default_factory=list)
    y_scale: str = "linear"
    x_scale: str = "linear"
    title_lines: list[str] = field(default_factory=list)
    hbar_top_pad: float = 0.0
    scatter_ols: list[dict[str, Any]] = field(default_factory=list)
    ref_hlines: list[dict[str, Any]] = field(default_factory=list)
    ref_vlines: list[dict[str, Any]] = field(default_factory=list)
    legend_cats: Optional[list[str]] = None
    render_errors: list[str] = field(default_factory=list)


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


_LAST_XLSX_MERGES: dict[tuple[str, str], list[tuple[int, int, int, int]]] = {}
_NA_CELL_RE = re.compile(r"^(?:n/?a|nd|n\.d\.|nan|null|none|-+|—+|–+|b\.?d\.?l\.?)$", re.IGNORECASE)
_TRAIL_UNGROUPED_COL_RE = re.compile(r"^(?:p[- ]?val(?:ue)?|p|notes?|remarks?|comments?|units?|source|ref(?:erence)?)$", re.IGNORECASE)
_AXIS_MARKER_RE = re.compile(
    r"^(?:x[- ]?axis|y[- ]?axis|z[- ]?axis|left[- ]?axis|right[- ]?axis|axis|error|sd|sem|std\.?\s*dev\.?)$",
    re.IGNORECASE,
)
_NUMERIC_HDR_COL0_RE = re.compile(
    r"^(?:sample|group|condition|treatment|catalyst|material|gene|protein|species|strain|cell|patient|"
    r"time|temp|temperature|dose|conc|concentration|metric|parameter|variable|factor|category|class|"
    r"item|name|id|label|year|month|day|week|panel|fig(?:ure)?|enzyme|substrate|compound|ligand)\b",
    re.IGNORECASE,
)


def _is_error_header_text(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    return bool(
        _ERR_COL_HINT_RE.search(s)
        or re.search(r"(?:standard\s+deviation|std\.?\s*dev\.?|std\.?\s*err\.?|error\s*bar)", s, re.IGNORECASE)
    )


def _norm_sheet_token(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", (name or "").strip().lower()).replace("figure", "fig")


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
                    # Extract direct <t> and rich-text <r>/<t>, skipping <rPh> phonetic ruby tags
                    parts: list[str] = []
                    for ch in si:
                        ctag = _local_tag(ch.tag)
                        if ctag == "t":
                            parts.append(ch.text or "")
                        elif ctag == "r":
                            for sub_r in ch:
                                if _local_tag(sub_r.tag) == "t":
                                    parts.append(sub_r.text or "")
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
                        raw_tgt = (rel.attrib.get("Target", "") or "").replace("\\", "/").strip()
                        if rid and raw_tgt:
                            if raw_tgt.startswith("/"):
                                tgt = posixpath.normpath(raw_tgt.lstrip("/"))
                            elif raw_tgt.startswith("xl/"):
                                tgt = posixpath.normpath(raw_tgt)
                            else:
                                tgt = posixpath.normpath(posixpath.join("xl", raw_tgt))
                            rels_map[rid] = tgt.lstrip("/")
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
            exact = [(sname, tgt) for sname, tgt in sheet_targets if sname.strip().lower() == sl]
            if exact:
                chosen_name, chosen_target = exact[0]
            else:
                sn_q = _norm_sheet_token(sheet_name)
                fuzzy = [(sname, tgt) for sname, tgt in sheet_targets if _norm_sheet_token(sname) == sn_q]
                if len(fuzzy) == 1:
                    chosen_name, chosen_target = fuzzy[0]
                else:
                    avail_names = [s for s, _ in sheet_targets]
                    raise ValueError(f"Sheet {sheet_name!r} not found in {path.name} (available: {avail_names})")

        ws_root = ET.fromstring(zf.read(chosen_target))
        merge_ranges: list[tuple[int, int, int, int]] = []
        for mc in ws_root.iter():
            if _local_tag(mc.tag) == "mergeCell":
                ref_m = (mc.attrib.get("ref") or "").strip().upper()
                mm = re.fullmatch(r"([A-Z]+)(\d+):([A-Z]+)(\d+)", ref_m)
                if mm:
                    mc1 = _col_ref_to_idx(mm.group(1) + "1")
                    mr1 = int(mm.group(2))
                    mc2 = _col_ref_to_idx(mm.group(3) + "1")
                    mr2 = int(mm.group(4))
                    merge_ranges.append((min(mr1, mr2), max(mr1, mr2), min(mc1, mc2), max(mc1, mc2)))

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
        _LAST_XLSX_MERGES[(str(path), chosen_name)] = merge_ranges
    return chosen_name, sparse


def _build_block_from_sparse(
    sheet_name: str,
    sparse: dict[int, dict[int, str]],
    c_start: int,
    c_end: int,
    row_min: Optional[int] = None,
    row_max: Optional[int] = None,
    merges: Optional[list[tuple[int, int, int, int]]] = None,
) -> Optional[XlsxBlock]:
    """Build one XlsxBlock from sparse cells strictly within `[c_start..c_end]` and optional `[row_min..row_max]`.

    Supports single-row headers, leading banner rows, AND multi-row grouped Excel headers honoring `<mergeCells>`.
    """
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

    first_data_pos: Optional[int] = None
    for idx_b, (_, sub) in enumerate(block_rows[:8]):
        vals_b = list(sub.values())
        if any(_parse_float(v) is not None for v in vals_b):
            has_full_hdr_above = (idx_b > 0 and len(block_rows[idx_b - 1][1]) >= len(sub))
            if not has_full_hdr_above and idx_b + 1 < len(block_rows):
                r0_items = sorted((c, v.strip()) for c, v in sub.items() if v.strip())
                r1_items = sorted((c, v.strip()) for c, v in block_rows[idx_b + 1][1].items() if v.strip())
                if (
                    len(r0_items) >= 2
                    and _parse_float(r0_items[0][1]) is None
                    and any(_parse_float(v) is not None for _, v in r1_items)
                ):
                    pat0 = tuple((c, (_parse_float(v) is not None or bool(_NA_CELL_RE.match(v)))) for c, v in r0_items)
                    pat1 = tuple((c, (_parse_float(v) is not None or bool(_NA_CELL_RE.match(v)))) for c, v in r1_items)
                    col0_is_hdr = (
                        bool(_NUMERIC_HDR_COL0_RE.match(r0_items[0][1]))
                        and not re.search(r"\d", r0_items[0][1])
                        and not (r1_items and bool(_NUMERIC_HDR_COL0_RE.match(r1_items[0][1])))
                    )
                    if (
                        (pat0 != pat1 and sum(1 for _, is_n in pat0 if not is_n) > sum(1 for _, is_n in pat1 if not is_n))
                        or col0_is_hdr
                    ):
                        continue
            first_data_pos = idx_b
            break
        if idx_b >= 1 and any(_NA_CELL_RE.match(v.strip()) for v in vals_b):
            if idx_b + 1 < len(block_rows) and any(_parse_float(v) is not None for v in block_rows[idx_b + 1][1].values()):
                first_data_pos = idx_b
                break

    title_parts: list[str] = []
    group_header_rows: list[tuple[int, dict[int, str]]] = []
    hdr_pos = 0

    if first_data_pos is not None and first_data_pos >= 2:
        hdr_pos = first_data_pos - 1
        header_rno_pre = block_rows[hdr_pos][0]
        leaf_ncols = len(block_rows[hdr_pos][1])
        slice_cols_pre = sorted({c for _, sub in block_rows[hdr_pos:] for c in sub.keys()})
        blk_c_min = slice_cols_pre[0] if slice_cols_pre else c_start
        blk_c_max = slice_cols_pre[-1] if slice_cols_pre else c_end
        for rno_g, sub in block_rows[:hdr_pos]:
            # Exclude cells that vertically merge all the way into header_rno_pre (those are leaf headers, not titles/supers)
            sub_eff = {
                c: v for c, v in sub.items()
                if not any(
                    mr1 <= rno_g < header_rno_pre <= mr2 and mc1 <= c <= mc2 and mr2 > mr1
                    for mr1, mr2, mc1, mc2 in (merges or [])
                )
            }
            vals = [v.strip() for v in sub_eff.values() if v.strip()]
            if not vals:
                continue
            has_row_merge = any(
                mr1 <= rno_g <= mr2 and mc1 <= blk_c_max and mc2 >= blk_c_min and mc2 > mc1
                for mr1, mr2, mc1, mc2 in (merges or [])
            )
            if len(vals) == 1 and not has_row_merge:
                if vals[0] not in title_parts:
                    title_parts.append(vals[0])
            elif len(vals) == 1 and has_row_merge:
                # Single merged super-header (e.g. "FE (%)" spanning B1:C1 above Mean/SD) vs full-block title banner
                m_spans = [
                    (mc1, mc2)
                    for mr1, mr2, mc1, mc2 in (merges or [])
                    if mr1 <= rno_g <= mr2 and mc1 <= blk_c_max and mc2 >= blk_c_min and mc2 > mc1
                ]
                is_full_banner = bool(m_spans and m_spans[0][0] <= blk_c_min and m_spans[0][1] >= blk_c_max)
                if is_full_banner:
                    if vals[0] not in title_parts:
                        title_parts.append(vals[0])
                else:
                    group_header_rows.append((rno_g, sub_eff))
            elif all(_AXIS_MARKER_RE.match(v) for v in vals):
                continue
            elif (
                len(vals) == 2
                and leaf_ncols >= 4
                and not has_row_merge
                and sorted(sub_eff.keys())[1] - sorted(sub_eff.keys())[0] == 1
                and any(len(v) > 26 or ":" in v or "figure" in v.lower() or "source" in v.lower() for v in vals)
            ):
                for v in vals:
                    if v not in title_parts:
                        title_parts.append(v)
            else:
                group_header_rows.append((rno_g, sub_eff))
    else:
        for idx_b, (rno, sub) in enumerate(block_rows[:6]):
            vals = list(sub.values())
            if len(vals) == 1 and _parse_float(vals[0]) is None:
                if idx_b + 1 < len(block_rows):
                    title_parts.append(vals[0])
                    hdr_pos = idx_b + 1
                    continue
            if len(vals) >= 2:
                hdr_pos = idx_b
                break
        if hdr_pos + 1 < len(block_rows):
            _, cur_sub = block_rows[hdr_pos]
            _, nxt_sub = block_rows[hdr_pos + 1]
            cur_num = sum(1 for v in cur_sub.values() if _parse_float(v) is not None)
            nxt_num = sum(1 for v in nxt_sub.values() if _parse_float(v) is not None)
            nxt_na = any(_NA_CELL_RE.match(v.strip()) for v in nxt_sub.values())
            if cur_num == 0 and nxt_num == 0 and not nxt_na and len(nxt_sub) > len(cur_sub):
                title_parts.extend(v for v in cur_sub.values() if v not in title_parts)
                hdr_pos += 1

    header_rno, hdr_cells_raw = block_rows[hdr_pos]
    hdr_cells = dict(hdr_cells_raw)
    cols_in_block = sorted({c for _, sub in block_rows[hdr_pos:] for c in sub.keys()})
    if not cols_in_block:
        cols_in_block = list(range(c_start, c_end + 1))
    # Propagate vertical header merges (e.g. A1:A3="Catalyst") into leaf hdr_cells
    for mr1, mr2, mc1, mc2 in (merges or []):
        if mr1 < header_rno <= mr2:
            v_lbl = sparse.get(mr1, {}).get(mc1, "").strip()
            if v_lbl:
                for c in range(max(c_start, mc1), min(c_end, mc2) + 1):
                    if c in cols_in_block and not hdr_cells.get(c, "").strip():
                        hdr_cells[c] = v_lbl

    col_super: dict[int, str] = {}
    shared_y_label = ""
    if group_header_rows:
        g_rno, g_row = group_header_rows[-1]
        for _, extra_g in group_header_rows[:-1]:
            for v in extra_g.values():
                if v.strip() and v.strip() not in title_parts:
                    title_parts.append(v.strip())
        row_merges = [
            (mc1, mc2)
            for mr1, mr2, mc1, mc2 in (merges or [])
            if mr1 <= g_rno <= mr2 and mc1 <= c_end and mc2 >= c_start and mc2 > mc1
        ]
        if row_merges:
            for c in cols_in_block:
                col_super[c] = ""
            for mc1, mc2 in row_merges:
                lbl_m = sparse.get(g_rno, {}).get(mc1, "").strip() or g_row.get(mc1, "").strip()
                if lbl_m:
                    for c in range(max(c_start, mc1), min(c_end, mc2) + 1):
                        if c in cols_in_block:
                            col_super[c] = lbl_m
            for c, gv in g_row.items():
                if c in cols_in_block and not col_super.get(c) and gv.strip():
                    col_super[c] = gv.strip()
        else:
            min_gcol = min(g_row.keys())
            cur_sup = ""
            for c in cols_in_block:
                raw_h_c = hdr_cells.get(c, "").strip()
                if c < min_gcol:
                    col_super[c] = ""
                elif c in g_row and g_row[c].strip():
                    cur_sup = g_row[c].strip()
                    col_super[c] = cur_sup
                elif _TRAIL_UNGROUPED_COL_RE.match(raw_h_c):
                    cur_sup = ""
                    col_super[c] = ""
                else:
                    col_super[c] = cur_sup

        leaf_groups: dict[str, set[str]] = {}
        group_leaves: dict[str, set[str]] = {}
        leaf_orig: dict[str, str] = {}
        for c in cols_in_block:
            sup = col_super.get(c, "")
            raw_h = hdr_cells.get(c, "").strip()
            if sup and raw_h and not _is_error_header_text(raw_h):
                kl = raw_h.lower()
                leaf_groups.setdefault(kl, set()).add(sup)
                group_leaves.setdefault(sup, set()).add(kl)
                leaf_orig.setdefault(kl, raw_h)
        max_leaves_per_group = max((len(ls) for ls in group_leaves.values()), default=0)
        repeated = [(len(gs), kl) for kl, gs in leaf_groups.items() if len(gs) >= 2]
        if repeated and max_leaves_per_group <= 1:
            repeated.sort(key=lambda t: (-t[0], t[1]))
            shared_y_label = leaf_orig[repeated[0][1]]

    columns: list[str] = []
    col_letters: dict[str, str] = {}
    col_by_idx: dict[int, str] = {}
    seen_names: set[str] = set()
    for c in cols_in_block:
        letter = _idx_to_col_ref(c)
        raw_hdr = hdr_cells.get(c, "").strip()
        sup = col_super.get(c, "").strip()
        if sup:
            if _is_error_header_text(raw_hdr):
                if re.search(r"^(?:standard\s+deviation|std\.?\s*dev\.?|sd)$", raw_hdr, re.IGNORECASE):
                    base = f"{sup} SD"
                else:
                    base = f"{sup} {raw_hdr}"
            elif shared_y_label and (not raw_hdr or raw_hdr.lower() == shared_y_label.lower()):
                base = sup
            elif not raw_hdr:
                base = sup
            else:
                base = f"{sup} - {raw_hdr}"
        else:
            base = raw_hdr or letter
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

    eff_c_lo = cols_in_block[0] if cols_in_block else c_start
    eff_c_hi = cols_in_block[-1] if cols_in_block else c_end
    if row_min is not None or row_max is not None:
        r_lo_eff = row_min if row_min is not None else block_rows[0][0]
        r_hi_eff = row_max if row_max is not None else block_rows[-1][0]
        bid = f"{_idx_to_col_ref(eff_c_lo)}{r_lo_eff}:{_idx_to_col_ref(eff_c_hi)}{r_hi_eff}"
    else:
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


def _split_vertical_row_runs(
    sparse: dict[int, dict[int, str]],
    cs: int,
    ce: int,
    merges: Optional[list[tuple[int, int, int, int]]] = None,
) -> list[tuple[int, int]]:
    """Split vertically stacked sub-tables separated by >=1 blank row while protecting banners & continuations."""
    rnos = sorted(r for r, row in sparse.items() if any(cs <= c <= ce and v.strip() for c, v in row.items()))
    if not rnos:
        return []
    if len(rnos) < 4:
        return [(rnos[0], rnos[-1])]

    v_merges = [
        (mr1, mr2)
        for mr1, mr2, mc1, mc2 in (merges or [])
        if mr2 > mr1 and mc1 <= ce and mc2 >= cs and sparse.get(mr1, {}).get(mc1, "").strip()
    ]
    raw_runs: list[list[int]] = [[rnos[0]]]
    for r_prev, r_next in zip(rnos, rnos[1:]):
        if r_next > r_prev + 1:
            gap_rows = range(r_prev + 1, r_next)
            covered_by_merge = all(any(mr1 < rg <= mr2 for mr1, mr2 in v_merges) for rg in gap_rows)
            if not covered_by_merge:
                raw_runs.append([r_next])
                continue
        raw_runs[-1].append(r_next)

    if len(raw_runs) <= 1:
        return [(rnos[0], rnos[-1])]

    def _seg_stats(r_list: list[int]) -> tuple[int, int, bool]:
        n_2p = 0
        n_num = 0
        first_num = False
        for idx_r, rno in enumerate(r_list):
            vals = [v for c, v in sparse.get(rno, {}).items() if cs <= c <= ce and v.strip()]
            if len(vals) >= 2:
                n_2p += 1
            if any(_parse_float(v) is not None for v in vals):
                n_num += 1
                if idx_r == 0:
                    first_num = True
        if first_num and len(r_list) >= 2:
            r0_items = sorted((c, v.strip()) for c, v in sparse.get(r_list[0], {}).items() if cs <= c <= ce and v.strip())
            r1_items = sorted((c, v.strip()) for c, v in sparse.get(r_list[1], {}).items() if cs <= c <= ce and v.strip())
            if len(r0_items) >= 2 and _parse_float(r0_items[0][1]) is None:
                pat0 = tuple((c, _parse_float(v) is not None) for c, v in r0_items)
                pat1 = tuple((c, _parse_float(v) is not None) for c, v in r1_items)
                if any(_parse_float(v) is not None for _, v in r1_items) and (
                    (pat0 != pat1 and sum(1 for _, is_n in pat0 if not is_n) > sum(1 for _, is_n in pat1 if not is_n))
                    or bool(_NUMERIC_HDR_COL0_RE.match(r0_items[0][1]))
                ):
                    first_num = False
        return n_2p, n_num, first_num

    merged: list[list[int]] = [list(raw_runs[0])]
    i = 1
    while i < len(raw_runs):
        cur = list(raw_runs[i])
        up_2p, up_num, _ = _seg_stats(merged[-1])
        lo_2p, lo_num, lo_first_num = _seg_stats(cur)
        if up_2p >= 2 and up_num >= 1 and lo_num == 0 and (i + 1) < len(raw_runs):
            nxt2_2p, nxt2_num, nxt2_first_num = _seg_stats(raw_runs[i + 1])
            if nxt2_2p >= 2 and nxt2_num >= 1 and not nxt2_first_num:
                merged.append(cur + list(raw_runs[i + 1]))
                i += 2
                continue
        if lo_first_num or not (up_2p >= 2 and up_num >= 1 and lo_2p >= 2 and lo_num >= 1):
            merged[-1].extend(cur)
        else:
            merged.append(cur)
        i += 1
    return [(run[0], run[-1]) for run in merged if run]


def extract_xlsx_blocks(
    path: Path,
    sheet_name: str = "",
    *,
    max_rows: Optional[int] = None,
) -> list[XlsxBlock]:
    """Detect all contiguous horizontal and vertically stacked table blocks in an .xlsx worksheet."""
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

    merges_sheet = _LAST_XLSX_MERGES.get((str(path), actual_sheet), [])
    blocks: list[XlsxBlock] = []
    for cs, ce in runs:
        v_segs = _split_vertical_row_runs(sparse, cs, ce, merges_sheet)
        if len(v_segs) <= 1:
            blk = _build_block_from_sparse(actual_sheet, sparse, cs, ce, merges=merges_sheet)
            if blk is not None:
                blocks.append(blk)
        else:
            for r_lo, r_hi in v_segs:
                blk = _build_block_from_sparse(
                    actual_sheet, sparse, cs, ce, row_min=r_lo, row_max=r_hi, merges=merges_sheet
                )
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
            merges_rng = _LAST_XLSX_MERGES.get((str(path), actual_sheet), [])
            blk = _build_block_from_sparse(actual_sheet, sparse, c1, c2, row_min=r1, row_max=r2, merges=merges_rng)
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

    raw_bytes = path.read_bytes()
    raw: Optional[str] = None
    # Try utf-8-sig and strict gb2312 first; if both fail, disambiguate Western CP1252 vs GBK/GB18030 by high-byte pairing
    iso_hi = len(re.findall(rb"(?<![\x80-\xff])[\x80-\xff](?![\x80-\xff])", raw_bytes))
    pair_hi = len(re.findall(rb"[\x80-\xff]{2}", raw_bytes))
    enc_order = (
        ("utf-8-sig", "gb2312", "cp1252", "gb18030", "latin-1")
        if iso_hi > pair_hi
        else ("utf-8-sig", "gb2312", "gb18030", "cp1252", "latin-1")
    )
    for enc in enc_order:
        try:
            raw = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if raw is None:
        raw = raw_bytes.decode("utf-8-sig", errors="replace")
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
    non_comment_lines = [ln for ln in raw.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if suffix == ".csv" and non_comment_lines:
        sample_lines = non_comment_lines[:4]
        if all("," not in ln for ln in sample_lines) and any(";" in ln for ln in sample_lines):
            delimiter = ";"

    parsed_rows: list[list[str]] = []
    for raw_r in csv.reader(io.StringIO("\n".join(non_comment_lines), newline=""), delimiter=delimiter):
        cells = [str(c or "").strip() for c in raw_r]
        if any(cells):
            parsed_rows.append(cells)

    if not parsed_rows:
        return TableData(data_id=data_id, path=path, columns=[], rows=[])

    # Skip 1..3 leading single-cell title/banner rows (e.g. Title + Panel subtitle) above the multi-column header
    hdr_idx = 0
    while hdr_idx + 1 < len(parsed_rows) and hdr_idx < 3:
        cur_nonempty = [c for c in parsed_rows[hdr_idx] if c]
        has_multi_below = any(len([c for c in r if c]) >= 2 for r in parsed_rows[hdr_idx + 1 : hdr_idx + 4])
        if len(cur_nonempty) == 1 and _parse_float(cur_nonempty[0]) is None and has_multi_below:
            hdr_idx += 1
        else:
            break

    raw_hdr = parsed_rows[hdr_idx]
    cols = []
    col_letters: dict[str, str] = {}
    seen_c: set[str] = set()
    for c_i, hc in enumerate(raw_hdr):
        cref = _idx_to_col_ref(c_i)
        base = hc or cref
        cname = base if base not in seen_c else f"{base} ({cref})"
        seen_c.add(cname)
        cols.append(cname)
        col_letters[cname] = cref

    rows = []
    for raw_row in parsed_rows[hdr_idx + 1 :]:
        row = {"_row_idx": str(len(rows) + 1)}
        for c_i, cname in enumerate(cols):
            row[cname] = raw_row[c_i] if c_i < len(raw_row) else ""
        if any(row.get(c, "") for c in cols):
            rows.append(row)
    return TableData(data_id=data_id, path=path, columns=cols, rows=rows, col_letters=col_letters)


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


def _num_keys_equal(a: str, b: str) -> bool:
    sa, sb = (a or "").strip(), (b or "").strip()
    if sa == sb:
        return True
    fa, fb = _parse_float(sa), _parse_float(sb)
    if fa is None or fb is None:
        return False
    return math.isclose(fa, fb, rel_tol=1e-9, abs_tol=1e-15)


def _nice_axis_bounds(
    lo_val: float, hi_val: float, include_zero: bool = True, sym_pad: bool = False
) -> tuple[float, float, list[float]]:
    if include_zero:
        lo_val = min(0.0, lo_val)
        hi_val = max(0.0, hi_val)
    span = hi_val - lo_val
    if span <= 1e-9:
        span = abs(hi_val) if abs(hi_val) > 1e-9 else 1.0
        hi_val = lo_val + span
    if sym_pad:
        hi_padded = hi_val + span * 0.06
        lo_padded = lo_val - span * 0.06
    else:
        # Add 16% headroom so data value labels above error bars never collide with top/legend
        hi_padded = hi_val + span * 0.16 if hi_val >= 0 else hi_val
        lo_padded = lo_val - span * 0.10 if lo_val < 0 else lo_val
    raw_step = (hi_padded - lo_padded) / 5.0
    mag = 10.0 ** math.floor(math.log10(max(raw_step, 1e-12)))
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


def _nice_log_axis_bounds(lo_val: float, hi_val: float) -> tuple[float, float, list[float]]:
    """Compute clean base-10 decade bounds and major ticks (capped <= 9 ticks to prevent overlap)."""
    lo_pos = max(float(lo_val), 1e-300)
    hi_pos = max(float(hi_val), lo_pos * 1.1)
    e_lo = math.floor(math.log10(lo_pos * 0.72))
    e_hi = math.ceil(math.log10(hi_pos * 1.55))
    if e_hi <= e_lo:
        e_hi = e_lo + 1
    step = max(1, int(math.ceil((e_hi - e_lo) / 7.0)))
    if step > 1:
        e_hi = e_lo + step * int(math.ceil((e_hi - e_lo) / float(step)))
    ticks = [10.0 ** e for e in range(e_lo, e_hi + 1, step)]
    return 10.0 ** e_lo, 10.0 ** e_hi, ticks


def _format_num(v: float) -> str:
    if v == 0.0:
        return "0"
    av = abs(v)
    if av < 1e-3 or av >= 1e5:
        s = f"{v:.2g}"
        return re.sub(r"e([+-])0+(\d)", r"e\1\2", s)
    if av < 0.01:
        return f"{v:.3f}".rstrip("0").rstrip(".")
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    if av >= 100:
        return f"{v:.1f}"
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _f_num(v: float) -> str:
    """Format numeric data attribute preserving scientific precision for tiny/huge values while keeping 2dp legacy format."""
    if v == 0.0 or (0.01 <= abs(v) < 1e6):
        return _f(v)
    return f"{v:.10g}"


def _format_tick_val(v: float, is_log: bool = False) -> str:
    """Format an axis tick label; uses 10^{k} superscript notation for clean decades on log axes."""
    if is_log and v > 0:
        lv = math.log10(v)
        r_lv = round(lv)
        if abs(lv - r_lv) < 1e-4:
            e = int(r_lv)
            exp_s = f"\u2212{abs(e)}" if e < 0 else str(e)
            return f"10^{{{exp_s}}}"
    return _format_num(v)


def _plain_sci_text(s: str) -> str:
    """Strip _{...}/^{...} markup for accurate width estimation."""
    t = re.sub(r"[_^]\{([^}]+)\}", r"\1", s or "")
    return t.replace("_", "").replace("^", "")


def _parse_ref_lines(spec: str) -> list[tuple[float, str]]:
    """Parse hline/vline spec like '1.0:Threshold,40:Target, n=3' safely without splitting comma inside labels."""
    raw = (spec or "").strip()
    if not raw:
        return []
    parts = re.split(r",(?=\s*[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?\s*(?::|,|$))", raw)
    out: list[tuple[float, str]] = []
    for p in parts:
        tok = p.strip()
        if not tok:
            continue
        if ":" in tok:
            v_s, lbl = tok.split(":", 1)
            lbl = lbl.strip()
        else:
            v_s, lbl = tok, ""
        fv = _parse_float(v_s.strip())
        if fv is not None and math.isfinite(fv):
            out.append((fv, lbl))
    return out


def _linear_ols(xs: list[float], ys: list[float]) -> Optional[tuple[float, float, float]]:
    """Ordinary least squares fit y = slope * x + intercept; returns (slope, intercept, r2)."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-18:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    syy = sum((y - my) ** 2 for y in ys)
    slope = sxy / sxx
    intercept = my - slope * mx
    if syy <= 1e-18:
        r2 = 1.0
    else:
        ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
        r2 = max(0.0, min(1.0, 1.0 - ss_res / syy))
    return slope, intercept, r2


def _clip_line_to_box(
    m: float, b: float, x1: float, x2: float, y1: float, y2: float
) -> Optional[tuple[float, float, float, float]]:
    """Exact Liang-Barsky clip of line y = m*x + b to axis-aligned box [x1, x2] x [y1, y2] with zero slope distortion."""
    if x2 <= x1 or y2 <= y1:
        return None
    dx = x2 - x1
    dy = (m * x2 + b) - (m * x1 + b)
    p0x, p0y = x1, m * x1 + b
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, p0x - x1),
        (dx, x2 - p0x),
        (-dy, p0y - y1),
        (dy, y2 - p0y),
    ):
        if abs(p) < 1e-15:
            if q < -1e-12:
                return None
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return None
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return None
                if t < t1:
                    t1 = t
    if t1 <= t0 + 1e-9:
        return None
    return (p0x + t0 * dx, p0y + t0 * dy, p0x + t1 * dx, p0y + t1 * dy)


def _ellipsize_sci_line(text: str, max_w: float, font_sz: float, *, bold: bool = True) -> str:
    """Truncate a scientific label with '...' cleanly without breaking _{...}/^{...} markup."""
    if not text or measure_text_pt(_plain_sci_text(text), font_sz, bold=bold) <= max_w:
        return text
    # Split into atomic units so _{...} and ^{...} stay intact
    atoms = re.findall(r"[_^]\{[^}]*\}|.", text)
    ell = "\u2026"
    kept: list[str] = []
    for atom in atoms:
        cand = "".join(kept) + atom + ell
        if measure_text_pt(_plain_sci_text(cand), font_sz, bold=bold) > max_w:
            break
        kept.append(atom)
    res = "".join(kept).rstrip(" ,;:-/")
    return (res + ell) if res else ell


def _wrap_sci_lines(
    text: str, max_w: float, font_sz: float, *, bold: bool = True, max_lines: int = 2
) -> list[str]:
    """Wrap scientific text using stripped _plain_sci_text width, never splitting inside _{...}/^{...}."""
    s = (text or "").strip()
    if not s:
        return [""]
    if measure_text_pt(_plain_sci_text(s), font_sz, bold=bold) <= max_w:
        return [s]
    # Keep _{...} / ^{...} atomic even if braces contain spaces, while preserving literal braces like Cu{111}
    words = re.findall(r"(?:[^\s_{}^]|[_^]\{[^}]*\}|[_^][^\s]|[{}_^])+", s)
    if not words:
        return [_ellipsize_sci_line(s, max_w, font_sz, bold=bold)]
    lines: list[str] = []
    cur = ""
    idx = 0
    while idx < len(words):
        w = words[idx]
        cand = f"{cur} {w}".strip() if cur else w
        if measure_text_pt(_plain_sci_text(cand), font_sz, bold=bold) <= max_w:
            cur = cand
            idx += 1
        elif not cur:
            # Single token wider than max_w
            if len(lines) + 1 >= max_lines:
                rem = " ".join(words[idx:])
                lines.append(_ellipsize_sci_line(rem, max_w, font_sz, bold=bold))
                cur = ""
                break
            lines.append(_ellipsize_sci_line(w, max_w, font_sz, bold=bold))
            idx += 1
        else:
            if len(lines) + 1 >= max_lines:
                rem = f"{cur} " + " ".join(words[idx:])
                lines.append(_ellipsize_sci_line(rem, max_w, font_sz, bold=bold))
                cur = ""
                break
            lines.append(cur)
            cur = ""
    if cur:
        lines.append(_ellipsize_sci_line(cur, max_w, font_sz, bold=bold))
    return lines[:max_lines] if lines else [""]


def _wrap_chart_title(title: str, max_w: float, font_sz: float = 7.8) -> list[str]:
    """Wrap narrow 2D panel titles to <= 2 lines ONLY when exceeding max_w (0 diff on single-line titles)."""
    if not title or measure_text_pt(_plain_sci_text(title), font_sz, bold=True) <= max_w:
        return [title] if title else [""]
    return _wrap_sci_lines(title, max(60.0, max_w), font_sz, bold=True, max_lines=2)


def _fit_hbar_cat_label(key_val: str, avail_w: float, font_sz: float = 6.3, slot_h: float = 20.0) -> list[str]:
    """Keep hbar category labels strictly inside avail_w (wrap <=2 lines if tall enough, else ellipsize)."""
    if not key_val or measure_text_pt(_plain_sci_text(key_val), font_sz, bold=True) <= avail_w:
        return [key_val]
    max_l = 2 if slot_h >= 16.0 else 1
    return _wrap_sci_lines(key_val, max(20.0, avail_w), font_sz, bold=True, max_lines=max_l)


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 1.0) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _render_ref_lines_svg(
    letter: str,
    plot_x1: float,
    plot_x2: float,
    plot_y1: float,
    plot_y2: float,
    font_stack: str,
    hlines: list[tuple[float, str, float]],
    vlines: list[tuple[float, str, float]],
    occupied_rects: list[tuple[float, float, float, float]],
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Render hline & vline reference lines strictly on top of all marks with opaque white halo pills (cures V2/V4/X4)."""
    out: list[str] = []
    h_meta: list[dict[str, Any]] = []
    v_meta: list[dict[str, Any]] = []
    lbl_fs = 5.8

    for idx, (rv, rlbl, ry) in enumerate(hlines):
        if ry < plot_y1 - 0.5 or ry > plot_y2 + 0.5:
            continue
        out.append(
            f'      <line id="hline-{_esc(letter)}-{idx}" class="ref-line ref-hline" '
            f'data-value="{_f_num(rv)}" x1="{_f(plot_x1)}" y1="{_f(ry)}" '
            f'x2="{_f(plot_x2)}" y2="{_f(ry)}" stroke="#334155" stroke-width="0.90" stroke-dasharray="4,2.5"/>'
        )
        rec: dict[str, Any] = {"value": rv, "label": rlbl, "x1": plot_x1, "y1": ry, "x2": plot_x2, "y2": ry}
        if rlbl:
            disp_lbl = _format_sci_label(rlbl)
            tw = measure_text_pt(_plain_sci_text(disp_lbl), lbl_fs, bold=True)
            pw = min(max(16.0, tw + 6.5), max(24.0, plot_x2 - plot_x1 - 4.0))
            ph = 9.0
            cands = [
                (plot_x2 - pw - 2.0, ry - ph - 1.5),
                (plot_x1 + 2.5, ry - ph - 1.5),
                (plot_x2 - pw - 2.0, ry + 1.5),
                (plot_x1 + 2.5, ry + 1.5),
            ]
            chosen = (
                max(plot_x1 + 1.5, min(plot_x2 - pw - 1.5, cands[0][0])),
                max(plot_y1 + 0.8, min(plot_y2 - ph - 0.8, cands[0][1])),
            )
            for cx, cy in cands:
                cx_c = max(plot_x1 + 1.5, min(plot_x2 - pw - 1.5, cx))
                cy_c = max(plot_y1 + 0.8, min(plot_y2 - ph - 0.8, cy))
                box = (cx_c, cy_c, cx_c + pw, cy_c + ph)
                if not any(_rects_overlap(box, o, pad=1.0) for o in occupied_rects):
                    chosen = (cx_c, cy_c)
                    break
            px, py = chosen
            occupied_rects.append((px, py, px + pw, py + ph))
            tx = px + pw * 0.5
            ty = py + ph * 0.5 + lbl_fs * 0.34
            out.append(
                f'      <rect id="hline-bg-{_esc(letter)}-{idx}" x="{_f(px)}" y="{_f(py)}" '
                f'width="{_f(pw)}" height="{_f(ph)}" rx="1.80" fill="#FFFFFF" fill-opacity="0.94" '
                f'stroke="#CBD5E1" stroke-width="0.45"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"hline-lbl-{letter}-{idx}",
                    [disp_lbl],
                    tx,
                    ty,
                    7.5,
                    font_stack,
                    lbl_fs,
                    "#1E293B",
                    anchor="middle",
                    all_bold=True,
                    css_class="ref-label",
                )
            )
            rec.update({"pill": (px, py, pw, ph), "tx": tx, "ty": py + ph * 0.5, "disp_label": disp_lbl})
        h_meta.append(rec)

    for idx, (rv, rlbl, rx) in enumerate(vlines):
        if rx < plot_x1 - 0.5 or rx > plot_x2 + 0.5:
            continue
        out.append(
            f'      <line id="vline-{_esc(letter)}-{idx}" class="ref-line ref-vline" '
            f'data-value="{_f_num(rv)}" x1="{_f(rx)}" y1="{_f(plot_y1)}" '
            f'x2="{_f(rx)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.90" stroke-dasharray="4,2.5"/>'
        )
        rec = {"value": rv, "label": rlbl, "x1": rx, "y1": plot_y1, "x2": rx, "y2": plot_y2}
        if rlbl:
            disp_lbl = _format_sci_label(rlbl)
            tw = measure_text_pt(_plain_sci_text(disp_lbl), lbl_fs, bold=True)
            pw = min(max(16.0, tw + 6.5), max(24.0, plot_x2 - plot_x1 - 4.0))
            ph = 9.0
            base_py = plot_y1 + 0.8
            cands = [
                (rx - pw * 0.5, base_py),
                (rx + 2.0, base_py),
                (rx - pw - 2.0, base_py),
                (rx + 2.0, base_py + ph + 1.5),
                (rx - pw - 2.0, base_py + ph + 1.5),
            ]
            chosen = (max(plot_x1 + 1.5, min(plot_x2 - pw - 1.5, cands[0][0])), base_py)
            for cx, cy in cands:
                cx_c = max(plot_x1 + 1.5, min(plot_x2 - pw - 1.5, cx))
                cy_c = max(plot_y1 + 0.6, min(plot_y2 - ph - 0.8, cy))
                box = (cx_c, cy_c, cx_c + pw, cy_c + ph)
                if not any(_rects_overlap(box, o, pad=1.0) for o in occupied_rects):
                    chosen = (cx_c, cy_c)
                    break
            px, py = chosen
            occupied_rects.append((px, py, px + pw, py + ph))
            tx = px + pw * 0.5
            ty = py + ph * 0.5 + lbl_fs * 0.34
            out.append(
                f'      <rect id="vline-bg-{_esc(letter)}-{idx}" x="{_f(px)}" y="{_f(py)}" '
                f'width="{_f(pw)}" height="{_f(ph)}" rx="1.80" fill="#FFFFFF" fill-opacity="0.94" '
                f'stroke="#CBD5E1" stroke-width="0.45"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"vline-lbl-{letter}-{idx}",
                    [disp_lbl],
                    tx,
                    ty,
                    7.5,
                    font_stack,
                    lbl_fs,
                    "#1E293B",
                    anchor="middle",
                    all_bold=True,
                    css_class="ref-label",
                )
            )
            rec.update({"pill": (px, py, pw, ph), "tx": tx, "ty": py + ph * 0.5, "disp_label": disp_lbl})
        v_meta.append(rec)

    return out, h_meta, v_meta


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


# ---------------------------------------------------------------------------
# SVG panel renderers (bar, hbar, line, scatter)
# ---------------------------------------------------------------------------

def _render_hbar_panel_svg(
    placed_panel: PlacedPanel,
    data_spec: DataSpec,
    table: TableData,
    font_family: str = "Arial",
    color_map: Optional[dict[str, str]] = None,
) -> BoundPanel:
    """Render a horizontal bar chart (hbar) with X2-clean attributes (no data-y-min/max), scale=log X, and top-z vlines."""
    pspec = placed_panel.spec
    r = placed_panel.rect
    letter = placed_panel.letter
    font_stack = _font_stack(font_family)
    is_log_x = (pspec.scale == "log")

    cat_col = _resolve_col_selector(pspec.x or data_spec.key or (table.columns[0] if table.columns else ""), table)
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    val_cols = [_resolve_col_selector(c.strip(), table) for c in y_spec.split(",") if c.strip()]
    err_spec = pspec.err or data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), table) for c in err_spec.split(",") if c.strip()] if err_spec else []

    explicit_ylabel = (pspec.ylabel or pspec.extra.get("ylabel") or pspec.extra.get("y_label") or "").strip()
    explicit_xlabel = (pspec.xlabel or pspec.extra.get("xlabel") or pspec.extra.get("x_label") or "").strip()
    title_raw = pspec.title or (
        f"{_format_sci_label(explicit_xlabel or pspec.unit or y_spec)} by {_format_sci_label(explicit_ylabel or cat_col)}"
        if (explicit_xlabel or pspec.unit or y_spec)
        else placed_panel.title
    )
    x_axis_label = _format_sci_label(explicit_xlabel or pspec.unit or data_spec.unit or (val_cols[0] if val_cols else ""))
    y_axis_label = _format_sci_label(explicit_ylabel) if explicit_ylabel else ""

    n_series = max(1, len(val_cols))
    row_cats = [row.get(cat_col, "") for row in table.rows if row.get(cat_col, "")]
    if n_series == 1:
        cmap = color_map if color_map is not None else build_color_map(row_cats)
        legend_cats: list[str] = []  # Single-series hbar puts category names directly on Y-axis (no redundant legend)
    else:
        legend_cats = []
        for vc in val_cols:
            for row in table.rows:
                fv_chk = _parse_float(row.get(vc, ""))
                if fv_chk is not None and (not is_log_x or fv_chk > 0):
                    legend_cats.append(vc)
                    break
        cmap = color_map if color_map is not None else build_color_map(legend_cats)

    ref_v_raw = _parse_ref_lines(pspec.vline)
    render_errors: list[str] = []
    all_vals: list[float] = []
    all_hi: list[float] = []
    all_lo: list[float] = []
    expected_marks = 0
    expected_err_bars = 0
    for row in table.rows:
        for s_idx, vc in enumerate(val_cols):
            fv = _parse_float(row.get(vc, ""))
            if fv is None:
                continue
            if is_log_x and fv <= 0:
                continue
            expected_marks += 1
            ev = 0.0
            if s_idx < len(err_cols):
                ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                if ev_raw is not None and abs(ev_raw) > 0:
                    ev = abs(ev_raw)
                    expected_err_bars += 1
            all_vals.append(fv)
            all_hi.append(fv + ev)
            if is_log_x:
                all_lo.append(fv - ev if (fv - ev > 0) else fv)
            else:
                all_lo.append(fv - ev)

    if is_log_x and not all_vals:
        render_errors.append(f"Panel {pspec.id}: scale=log requires positive values")

    for rv, _ in ref_v_raw:
        if is_log_x and rv <= 0:
            continue
        all_hi.append(rv)
        all_lo.append(rv)

    if not all_vals:
        x_min, x_max, x_ticks = (1.0, 10.0, [1.0, 10.0]) if is_log_x else (0.0, 1.0, [0.0, 0.5, 1.0])
    elif is_log_x:
        x_min, x_max, x_ticks = _nice_log_axis_bounds(min(all_lo), max(all_hi))
    else:
        lo_b, hi_b = min(all_lo), max(all_hi)
        if lo_b < 0:
            lo_b -= max(0.14 * max(abs(lo_b), hi_b - lo_b), 0.25)
        x_min, x_max, x_ticks = _nice_axis_bounds(lo_b, hi_b, include_zero=True)

    lx_min = math.log10(max(x_min, 1e-300)) if is_log_x else 0.0
    lx_span = (math.log10(max(x_max, 1e-300)) - lx_min) if is_log_x else ((x_max - x_min) or 1.0)
    if abs(lx_span) < 1e-12:
        lx_span = 1.0

    title_lines = _wrap_chart_title(title_raw, max(80.0, r.w - 30.0), 7.8)
    title_extra = (len(title_lines) - 1) * 9.5

    cat_font = 6.3
    max_cat_w = max((measure_text_pt(_plain_sci_text(str(rw.get(cat_col, ""))), cat_font, bold=True) for rw in table.rows), default=24.0)
    pad_left = min(r.w * 0.36, max(38.0, (16.0 if y_axis_label else 10.0) + max_cat_w + 8.0))
    avail_cat_w = max(24.0, pad_left - (18.0 if y_axis_label else 10.0) - 5.5)
    eff_max_cat_w = min(max_cat_w, avail_cat_w)
    max_val_lbl_w = max((measure_text_pt(_format_num(v), 6.0, bold=True) for v in all_vals), default=14.0)
    pad_right = max(24.0, max_val_lbl_w + 9.0)
    plot_x1 = r.x + pad_left
    plot_x2 = r.x2 - pad_right

    leg_font = 6.2
    leg_title = data_spec.legend.strip()
    leg_placements: list[tuple[int, str, str, str, float, float]] = []
    n_leg_rows = 0
    if legend_cats:
        cur_x0 = plot_x1
        max_leg_x = r.x2 - 8.0
        rows_cnt = 0
        if leg_title:
            cur_x0 += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for cat in legend_cats:
            disp_c = _format_sci_label(cat)
            iw0 = 10.0 + measure_text_pt(_plain_sci_text(disp_c), leg_font) + 11.0
            if cur_x0 > plot_x1 + 1.0 and cur_x0 + iw0 > max_leg_x:
                cur_x0 = plot_x1
                rows_cnt += 1
            cur_x0 += iw0
        n_leg_rows = rows_cnt + 1
    leg_top_y = (r.y + 20.0 + title_extra) if (n_leg_rows > 1) else (r.y + 22.0 + title_extra)
    leg_row_h = 8.5 if (n_leg_rows > 1) else 9.5
    if legend_cats:
        cur_x = plot_x1
        max_leg_x = r.x2 - 8.0
        row_idx = 0
        if leg_title:
            cur_x += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for c_idx, cat in enumerate(legend_cats):
            col_hex = cmap[cat]
            disp_c = _format_sci_label(cat)
            iw = 10.0 + measure_text_pt(_plain_sci_text(disp_c), leg_font) + 11.0
            if cur_x > plot_x1 + 1.0 and cur_x + iw > max_leg_x:
                cur_x = plot_x1
                row_idx += 1
            leg_placements.append((c_idx, cat, disp_c, col_hex, cur_x, leg_top_y + row_idx * leg_row_h))
            cur_x += iw

    if not legend_cats:
        pad_top = 24.0 + title_extra
    elif n_leg_rows == 1:
        pad_top = 40.0 + title_extra
    else:
        pad_top = 20.0 + title_extra + 13.0 + (n_leg_rows - 1) * leg_row_h
    pad_bottom = 28.0
    plot_y1 = r.y + pad_top
    plot_y2 = r.y2 - pad_bottom
    plot_w = max(40.0, plot_x2 - plot_x1)
    plot_h = max(36.0, plot_y2 - plot_y1)
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    has_labeled_vline = any(bool(lbl) for _, lbl in ref_v_raw)
    hbar_top_pad = 11.5 if has_labeled_vline else 0.0

    def x_to_pt(v: float) -> float:
        if is_log_x:
            lv = math.log10(max(v, 1e-300))
            return plot_x1 + ((lv - lx_min) / lx_span) * plot_w
        return plot_x1 + ((v - x_min) / lx_span) * plot_w

    zero_x_val = x_min if is_log_x else min(max(x_min, 0.0), x_max)
    zero_x_pt = x_to_pt(zero_x_val)
    scale_attr = ' data-x-scale="log"' if is_log_x else ""

    # CURE X2: hbar emits ONLY data-x-min/data-x-max (NEVER data-y-min/data-y-max on categorical Y!)
    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="hbar" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(cat_col)}" '
        f'data-y-cols="{_esc(",".join(val_cols))}" data-err-cols="{_esc(",".join(err_cols))}" '
        f'data-x-min="{_f_num(x_min)}" data-x-max="{_f_num(x_max)}"{scale_attr} '
        f'data-plot-x1="{_f(plot_x1)}" data-plot-x2="{_f(plot_x2)}" data-zero-x="{_f(zero_x_pt)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-expected-marks="{expected_marks}" data-expected-err-bars="{expected_err_bars}" '
        f'data-expected-legend="{len(legend_cats)}">',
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
            title_lines,
            r.x + 22.0,
            r.y + 12.5,
            9.5,
            font_stack,
            7.8,
            "#1E293B",
            anchor="start",
            all_bold=True,
            css_class="panel-title",
        ),
    ]

    if legend_cats:
        out.append(f'      <g id="legend-panel-{_esc(letter)}" class="data-legend" data-panel="{_esc(letter)}">')
        if leg_title:
            out.append(
                "        "
                + _render_multiline_text(
                    f"legend-title-{letter}",
                    [f"{leg_title}:"],
                    plot_x1,
                    leg_top_y + 5.5,
                    8.0,
                    font_stack,
                    leg_font,
                    "#475569",
                    anchor="start",
                    all_bold=True,
                )
            )
        for c_idx, cat, disp_c, col_hex, lx, ly in leg_placements:
            out.append(
                f'        <g id="legend-item-{_esc(letter)}-{c_idx}" class="data-legend-item" '
                f'data-panel="{_esc(letter)}" data-category="{_esc(cat)}" data-color="{_esc(col_hex)}">'
            )
            out.append(
                f'          <rect id="legend-swatch-{_esc(letter)}-{c_idx}" x="{_f(lx)}" y="{_f(ly + 0.5)}" width="7.50" height="6.00" '
                f'rx="1.20" fill="{_esc(col_hex)}" stroke="#334155" stroke-width="0.45"/>'
            )
            out.append(
                "          "
                + _render_multiline_text(
                    f"legend-cat-{letter}-{c_idx}",
                    [disp_c],
                    lx + 10.0,
                    ly + 5.5,
                    8.0,
                    font_stack,
                    leg_font,
                    "#1E293B",
                    anchor="start",
                )
            )
            out.append("        </g>")
        out.append("      </g>")

    ref_v_pts: list[tuple[float, str, float]] = [
        (rv, rlbl, x_to_pt(rv)) for rv, rlbl in ref_v_raw if (not is_log_x or rv > 0)
    ]
    has_zero_vline = any(abs(rv) < 1e-9 for rv, _, _ in ref_v_pts)

    tick_font = 6.0
    for t_idx, tv in enumerate(x_ticks):
        tx = x_to_pt(tv)
        if tx < plot_x1 - 0.5 or tx > plot_x2 + 0.5:
            continue
        near_ref = any(abs(tx - rx_p) < 0.85 for _, _, rx_p in ref_v_pts)
        if abs(tv - x_min) > 1e-9 and not near_ref:
            out.append(
                f'      <line id="grid-x-{_esc(letter)}-{t_idx}" x1="{_f(tx)}" y1="{_f(plot_y1)}" '
                f'x2="{_f(tx)}" y2="{_f(plot_y2)}" stroke="#E2E8F0" stroke-width="0.60" stroke-dasharray="3,2"/>'
            )
        out.append(
            f'      <line id="tick-x-{_esc(letter)}-{t_idx}" x1="{_f(tx)}" y1="{_f(plot_y2)}" '
            f'x2="{_f(tx)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.70"/>'
        )
        out.append(
            "      "
            + _render_multiline_text(
                f"xtick-lbl-{letter}-{t_idx}",
                [_format_tick_val(tv, is_log=is_log_x)],
                tx,
                plot_y2 + 10.5,
                8.0,
                font_stack,
                tick_font,
                "#334155",
                anchor="middle",
            )
        )

    if is_log_x and x_min > 0 and x_max > x_min:
        e0 = int(round(math.log10(x_min)))
        e1 = int(round(math.log10(x_max)))
        if 0 < (e1 - e0) <= 7 and len(x_ticks) == (e1 - e0) + 1:
            for dec in range(e0, e1):
                for mult in range(2, 10):
                    mv = mult * (10.0 ** dec)
                    if x_min < mv < x_max:
                        mx = x_to_pt(mv)
                        out.append(
                            f'      <line id="mtick-x-{_esc(letter)}-{dec}-{mult}" x1="{_f(mx)}" y1="{_f(plot_y2)}" '
                            f'x2="{_f(mx)}" y2="{_f(plot_y2 + 1.6)}" stroke="#64748B" stroke-width="0.55"/>'
                        )

    # Axes (+ deduplicated x=0 line when signed bars cross zero — CURE X1)
    out.append(
        f'      <line id="axis-y-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y1)}" '
        f'x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>'
    )
    out.append(
        f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" '
        f'x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>'
    )
    if (not is_log_x) and x_min < 0.0 < x_max and not has_zero_vline:
        out.append(
            f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(zero_x_pt)}" y1="{_f(plot_y1)}" '
            f'x2="{_f(zero_x_pt)}" y2="{_f(plot_y2)}" stroke="#475569" stroke-width="0.70"/>'
        )

    if y_axis_label:
        yl_x = max(r.x + 10.5, plot_x1 - 5.5 - eff_max_cat_w - 7.5)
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

    occupied_rects: list[tuple[float, float, float, float]] = []
    n_rows = len(table.rows)
    if n_rows > 0:
        bar_band_y1 = plot_y1 + hbar_top_pad
        bar_band_h = max(20.0, plot_y2 - bar_band_y1)
        slot_h = bar_band_h / n_rows
        group_h = slot_h * 0.66
        bar_h = min(22.0, group_h / n_series)
        for r_i, row in enumerate(table.rows):
            row_idx = row.get("_row_idx", str(r_i + 1))
            key_val = row.get(cat_col, f"r{row_idx}")
            slot_cy = bar_band_y1 + (r_i + 0.5) * slot_h
            out.append(
                f'      <line id="tick-y-{_esc(letter)}-{r_i}" x1="{_f(plot_x1 - 3.0)}" y1="{_f(slot_cy)}" '
                f'x2="{_f(plot_x1)}" y2="{_f(slot_cy)}" stroke="#334155" stroke-width="0.80"/>'
            )
            cat_lines = _fit_hbar_cat_label(key_val, avail_cat_w, cat_font, slot_h)
            y_cat_base = slot_cy + cat_font * 0.34 - (len(cat_lines) - 1) * 3.7
            out.append(
                "      "
                + _render_multiline_text(
                    f"ytick-lbl-{letter}-{r_i}",
                    cat_lines,
                    plot_x1 - 5.5,
                    y_cat_base,
                    7.4,
                    font_stack,
                    cat_font,
                    "#1E293B",
                    anchor="end",
                    all_bold=True,
                )
            )
            for s_i, vc in enumerate(val_cols):
                fv = _parse_float(row.get(vc, ""))
                if fv is None or (is_log_x and fv <= 0):
                    continue
                ev_raw = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                ev = abs(ev_raw) if ev_raw is not None else None
                cat_key = key_val if n_series == 1 else vc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[0])

                by = slot_cy - (bar_h * n_series) * 0.5 + s_i * bar_h
                val_x = x_to_pt(fv)
                bx = min(val_x, zero_x_pt)
                bw = max(0.5, abs(val_x - zero_x_pt))
                mark_id = f"mark-{letter}-r{row_idx}" if n_series == 1 else f"mark-{letter}-s{s_i}-r{row_idx}"
                err_attr = f' data-err="{_f_num(ev)}"' if ev is not None else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark hbar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_key)}" data-col="{_esc(vc)}" '
                    f'data-value="{_f_num(fv)}"{err_attr} '
                    f'x="{_f(bx)}" y="{_f(by)}" width="{_f(bw)}" height="{_f(bar_h)}" rx="1.60" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.88" stroke="#1E293B" stroke-width="0.65"/>'
                )

                right_edge = bx + bw
                left_edge = bx
                if ev is not None and ev > 0:
                    eb_cy = by + bar_h * 0.5
                    eb_x1 = x_to_pt(max(x_min, fv - ev))
                    eb_x2 = x_to_pt(min(x_max, fv + ev))
                    cap = min(3.4, bar_h * 0.28)
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-key="{_esc(key_val)}" data-col="{_esc(vc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev)}" '
                        f'x1="{_f(eb_x1)}" y1="{_f(eb_cy)}" x2="{_f(eb_x2)}" y2="{_f(eb_cy)}" '
                        f'stroke="#1E293B" stroke-width="0.90"/>'
                    )
                    out.append(
                        f'      <line id="errcap-l-{_esc(mark_id)}" x1="{_f(eb_x1)}" y1="{_f(eb_cy - cap)}" '
                        f'x2="{_f(eb_x1)}" y2="{_f(eb_cy + cap)}" stroke="#1E293B" stroke-width="0.90"/>'
                    )
                    out.append(
                        f'      <line id="errcap-r-{_esc(mark_id)}" x1="{_f(eb_x2)}" y1="{_f(eb_cy - cap)}" '
                        f'x2="{_f(eb_x2)}" y2="{_f(eb_cy + cap)}" stroke="#1E293B" stroke-width="0.90"/>'
                    )
                    right_edge = max(right_edge, eb_x2)
                    left_edge = min(left_edge, eb_x1)

                v_txt = _format_num(fv)
                vw = measure_text_pt(v_txt, 5.9, bold=True)
                if fv < 0:
                    vx = max(plot_x1 + 2.0, left_edge - 3.0)
                    anc = "end"
                    occupied_rects.append((vx - vw, by, vx, by + bar_h))
                else:
                    vx = min(r.x2 - 3.0, right_edge + 3.5)
                    anc = "start"
                    occupied_rects.append((vx, by, vx + vw, by + bar_h))
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}",
                        [v_txt],
                        vx,
                        by + bar_h * 0.5 + 2.0,
                        7.5,
                        font_stack,
                        5.9,
                        "#0F172A",
                        anchor=anc,
                        all_bold=True,
                        css_class="bar-value-label",
                    )
                )

    ref_svg, h_meta, v_meta = _render_ref_lines_svg(
        letter, plot_x1, plot_x2, plot_y1, plot_y2, font_stack, [], ref_v_pts, occupied_rects
    )
    out.extend(ref_svg)
    out.append("    </g>")

    return BoundPanel(
        panel=placed_panel,
        data_spec=data_spec,
        table=table,
        color_map=cmap,
        svg_fragment="\n".join(out),
        y_min=0.0,
        y_max=max(1.0, float(n_rows)),
        plot_rect=plot_rect,
        y_ticks=[],
        x_min=x_min,
        x_max=x_max,
        x_ticks=list(x_ticks),
        y_scale="categorical",
        x_scale="log" if is_log_x else "linear",
        title_lines=title_lines,
        hbar_top_pad=hbar_top_pad,
        scatter_ols=[],
        ref_hlines=h_meta,
        ref_vlines=v_meta,
        legend_cats=list(legend_cats),
        render_errors=render_errors,
    )


def render_data_panel_svg(
    placed_panel: PlacedPanel,
    data_spec: DataSpec,
    table: TableData,
    font_family: str = "Arial",
    color_map: Optional[dict[str, str]] = None,
) -> BoundPanel:
    """Render a publication-grade bar, hbar, line, or scatter chart SVG fragment inside `placed_panel.rect`."""
    pspec = placed_panel.spec
    chart = pspec.chart.lower()
    if chart == "hbar":
        return _render_hbar_panel_svg(placed_panel, data_spec, table, font_family=font_family, color_map=color_map)

    r = placed_panel.rect
    letter = placed_panel.letter
    font_stack = _font_stack(font_family)
    is_log = (pspec.scale == "log")

    x_col = _resolve_col_selector(pspec.x or data_spec.key or (table.columns[0] if table.columns else ""), table)
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    y_cols = [_resolve_col_selector(c.strip(), table) for c in y_spec.split(",") if c.strip()]
    err_spec = pspec.err or data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), table) for c in err_spec.split(",") if c.strip()] if err_spec else []
    color_by_col = _resolve_col_selector(pspec.color_by, table) if pspec.color_by else ""

    explicit_ylabel = (pspec.ylabel or pspec.extra.get("ylabel") or pspec.extra.get("y_label") or "").strip()
    explicit_xlabel = (pspec.xlabel or pspec.extra.get("xlabel") or pspec.extra.get("x_label") or "").strip()
    title_raw = pspec.title or (
        f"{_format_sci_label(explicit_ylabel or pspec.unit or y_spec)} by {_format_sci_label(explicit_xlabel or x_col)}"
        if (explicit_ylabel or pspec.unit or y_spec)
        else placed_panel.title
    )
    y_axis_label = _format_sci_label(explicit_ylabel or pspec.unit or data_spec.unit or (y_cols[0] if y_cols else ""))
    x_axis_label = _format_sci_label(explicit_xlabel) if explicit_xlabel else (
        _format_sci_label(x_col).capitalize() if x_col.islower() else _format_sci_label(x_col)
    )

    # Legend items: categories for single-series bar, color_by groups for grouped scatter, else series names
    # Filter by plotted data so scale=log non-positive / blank rows never emit dead legend swatches (DT1/DT5 parity)
    if chart == "bar" and len(y_cols) == 1:
        seen_bc: list[str] = []
        yc0 = y_cols[0]
        for row in table.rows:
            kv = row.get(x_col, "")
            if not kv:
                continue
            fv_chk = _parse_float(row.get(yc0, ""))
            if fv_chk is None or (is_log and fv_chk <= 0):
                continue
            if kv not in seen_bc:
                seen_bc.append(kv)
        categories = seen_bc
        cmap = color_map if color_map is not None else build_color_map(categories)
    elif chart == "scatter" and color_by_col and len(y_cols) == 1:
        seen_cb: list[str] = []
        for row in table.rows:
            if _parse_float(row.get(x_col, "")) is None:
                continue
            fv_chk = _parse_float(row.get(y_cols[0], ""))
            if fv_chk is None or (is_log and fv_chk <= 0):
                continue
            gv = row.get(color_by_col, "").strip() or y_cols[0]
            if gv not in seen_cb:
                seen_cb.append(gv)
        categories = seen_cb
        cmap = color_map if color_map is not None else build_color_map(categories)
    else:
        seen_yc: list[str] = []
        for yc in y_cols:
            for row in table.rows:
                if chart == "scatter" and _parse_float(row.get(x_col, "")) is None:
                    continue
                fv_chk = _parse_float(row.get(yc, ""))
                if fv_chk is not None and (not is_log or fv_chk > 0):
                    seen_yc.append(yc)
                    break
        categories = seen_yc
        cmap = color_map if color_map is not None else build_color_map(categories)

    ref_h_raw = _parse_ref_lines(pspec.hline)
    ref_v_raw = _parse_ref_lines(pspec.vline)
    render_errors: list[str] = []

    # Compute value range and exact expected mark/error-bar counts for disk-truth verification
    all_vals: list[float] = []
    all_hi: list[float] = []
    all_lo: list[float] = []
    scatter_xs: list[float] = []
    expected_marks = 0
    expected_err_bars = 0
    for row in table.rows:
        xv_sc = _parse_float(row.get(x_col, "")) if chart == "scatter" else None
        if chart == "scatter" and xv_sc is None:
            continue
        for s_idx, yc in enumerate(y_cols):
            fv = _parse_float(row.get(yc, ""))
            if fv is None:
                continue
            if is_log and fv <= 0:
                continue
            expected_marks += 1
            if xv_sc is not None:
                scatter_xs.append(xv_sc)
            ev = 0.0
            if s_idx < len(err_cols):
                ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                if ev_raw is not None and abs(ev_raw) > 0:
                    ev = abs(ev_raw)
                    expected_err_bars += 1
            all_vals.append(fv)
            all_hi.append(fv + abs(ev))
            if is_log:
                all_lo.append(fv - abs(ev) if (fv - abs(ev) > 0) else fv)
            else:
                all_lo.append(fv - abs(ev))

    if is_log and not all_vals:
        render_errors.append(f"Panel {pspec.id}: scale=log requires positive values")

    for rv, _ in ref_h_raw:
        if is_log and rv <= 0:
            continue
        all_hi.append(rv)
        all_lo.append(rv)

    if not all_vals:
        y_min, y_max, ticks = (1.0, 10.0, [1.0, 10.0]) if is_log else (0.0, 1.0, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
    elif is_log:
        y_min, y_max, ticks = _nice_log_axis_bounds(min(all_lo), max(all_hi))
    else:
        lo_bound, hi_bound = min(all_lo), max(all_hi)
        if chart == "bar" and lo_bound < 0:
            # Leave ~16% bottom headroom so negative bar value labels sit cleanly above the X-axis
            lo_bound -= max(0.16 * max(abs(lo_bound), hi_bound - lo_bound), 0.25)
        y_min, y_max, ticks = _nice_axis_bounds(lo_bound, hi_bound, include_zero=(chart == "bar"))

    ly_min = math.log10(max(y_min, 1e-300)) if is_log else 0.0
    y_span = (math.log10(max(y_max, 1e-300)) - ly_min) if is_log else ((y_max - y_min) or 1.0)
    if abs(y_span) < 1e-12:
        y_span = 1.0

    # Scatter numeric X bounds
    x_min_sc, x_max_sc, x_ticks_sc = 0.0, 1.0, []
    if chart == "scatter":
        x_pool = list(scatter_xs) + [rv for rv, _ in ref_v_raw]
        if x_pool:
            x_min_sc, x_max_sc, x_ticks_sc = _nice_axis_bounds(min(x_pool), max(x_pool), include_zero=False, sym_pad=True)
        else:
            x_min_sc, x_max_sc, x_ticks_sc = 0.0, 1.0, [0.0, 0.5, 1.0]

    title_lines = _wrap_chart_title(title_raw, max(80.0, r.w - 30.0), 7.8)
    title_extra = (len(title_lines) - 1) * 9.5

    # Inner geometry inside r — size left margin dynamically from actual Y-tick label width,
    # pre-wrap data legend rows before plot_y1, and rotate crowded X-tick labels cleanly.
    tick_font = 6.2
    max_ytick_w = max((measure_text_pt(_plain_sci_text(_format_tick_val(tv, is_log=is_log)), tick_font) for tv in ticks), default=10.0)
    pad_left = max(32.0, 22.0 + max_ytick_w + 8.0)
    pad_right = 18.0
    plot_x1 = r.x + pad_left
    plot_x2 = r.x2 - pad_right
    slot_w_est = max(40.0, plot_x2 - plot_x1) / max(1, len(table.rows))
    max_xtick_w = max((measure_text_pt(str(rw.get(x_col, "")), 6.4, bold=True) for rw in table.rows), default=0.0)
    rotate_xticks = bool(chart == "bar" and len(table.rows) > 1 and max_xtick_w > slot_w_est - 2.5)
    leg_font = 6.2
    leg_title = data_spec.legend.strip()
    leg_placements: list[tuple[int, str, str, str, float, float]] = []
    n_leg_rows = 0
    if categories:
        cur_x0 = plot_x1
        max_leg_x = r.x2 - 8.0
        rows_cnt = 0
        if leg_title:
            cur_x0 += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for cat in categories:
            disp_cat0 = _format_sci_label(cat) if (chart != "bar" or len(y_cols) > 1) else cat
            item_w0 = 10.0 + measure_text_pt(_plain_sci_text(disp_cat0), leg_font) + 11.0
            if cur_x0 > plot_x1 + 1.0 and cur_x0 + item_w0 > max_leg_x:
                cur_x0 = plot_x1
                rows_cnt += 1
            cur_x0 += item_w0
        n_leg_rows = rows_cnt + 1
    leg_top_y = (r.y + 20.0 + title_extra) if (n_leg_rows > 1) else (r.y + 22.0 + title_extra)
    leg_row_h = 8.5 if (n_leg_rows > 1) else 9.5
    if categories:
        cur_x = plot_x1
        max_leg_x = r.x2 - 8.0
        row_idx = 0
        if leg_title:
            cur_x += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for c_idx, cat in enumerate(categories):
            col_hex = cmap[cat]
            disp_cat = _format_sci_label(cat) if (chart != "bar" or len(y_cols) > 1) else cat
            item_w = 10.0 + measure_text_pt(_plain_sci_text(disp_cat), leg_font) + 11.0
            if cur_x > plot_x1 + 1.0 and cur_x + item_w > max_leg_x:
                cur_x = plot_x1
                row_idx += 1
            leg_placements.append((c_idx, cat, disp_cat, col_hex, cur_x, leg_top_y + row_idx * leg_row_h))
            cur_x += item_w
    if not categories:
        legend_h = 0.0
        pad_top = 24.0 + title_extra
    elif n_leg_rows == 1:
        legend_h = 16.0
        pad_top = 40.0 + title_extra
    else:
        legend_h = 13.0 + (n_leg_rows - 1) * leg_row_h
        pad_top = 20.0 + title_extra + legend_h
    if rotate_xticks:
        xt_font = 5.6
        max_xt_rot = max((measure_text_pt(str(rw.get(x_col, "")), xt_font, bold=True) for rw in table.rows), default=0.0)
        pad_bottom = min(40.0, max(32.0, 15.0 + max_xt_rot * math.sin(math.radians(28.0))))
    else:
        pad_bottom = 28.0
    plot_y1 = r.y + pad_top
    plot_y2 = r.y2 - pad_bottom
    plot_w = max(40.0, plot_x2 - plot_x1)
    plot_h = max(36.0, plot_y2 - plot_y1)
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    def y_to_pt(v: float) -> float:
        if is_log:
            lv = math.log10(max(v, 1e-300))
            return plot_y2 - ((lv - ly_min) / y_span) * plot_h
        return plot_y2 - ((v - y_min) / y_span) * plot_h

    zero_val = y_min if is_log else min(max(y_min, 0.0), y_max)
    zero_y_pt = y_to_pt(zero_val)

    extra_panel_attrs = ""
    if is_log:
        extra_panel_attrs += ' data-y-scale="log"'
    if chart == "scatter":
        extra_panel_attrs += (
            f' data-x-min="{_f_num(x_min_sc)}" data-x-max="{_f_num(x_max_sc)}"'
            f' data-plot-x1="{_f(plot_x1)}" data-plot-x2="{_f(plot_x2)}"'
        )

    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="{_esc(chart)}" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" '
        f'data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="{_esc(",".join(err_cols))}" '
        f'data-y-min="{_f_num(y_min)}" data-y-max="{_f_num(y_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-zero-y="{_f(zero_y_pt)}"{extra_panel_attrs} '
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
            title_lines,
            r.x + 22.0,
            r.y + 12.5,
            9.5 if len(title_lines) > 1 else 10.0,
            font_stack,
            7.8,
            "#1E293B",
            anchor="start",
            all_bold=True,
            css_class="panel-title",
        ),
    ]

    # Data legend strip cleanly above the plot area (wraps cleanly across rows, zero off-canvas or plot overlap!)
    if categories:
        out.append(f'      <g id="legend-panel-{_esc(letter)}" class="data-legend" data-panel="{_esc(letter)}">')
        if leg_title:
            out.append(
                "        "
                + _render_multiline_text(
                    f"legend-title-{letter}",
                    [f"{leg_title}:"],
                    plot_x1,
                    leg_top_y + 5.5,
                    8.0,
                    font_stack,
                    leg_font,
                    "#475569",
                    anchor="start",
                    all_bold=True,
                )
            )
        for c_idx, cat, disp_cat, col_hex, lx, ly in leg_placements:
            out.append(
                f'        <g id="legend-item-{_esc(letter)}-{c_idx}" class="data-legend-item" '
                f'data-panel="{_esc(letter)}" data-category="{_esc(cat)}" data-color="{_esc(col_hex)}">'
            )
            out.append(
                f'          <rect id="legend-swatch-{_esc(letter)}-{c_idx}" x="{_f(lx)}" y="{_f(ly + 0.5)}" width="7.50" height="6.00" '
                f'rx="1.20" fill="{_esc(col_hex)}" stroke="#334155" stroke-width="0.45"/>'
            )
            out.append(
                "          "
                + _render_multiline_text(
                    f"legend-cat-{letter}-{c_idx}",
                    [disp_cat],
                    lx + 10.0,
                    ly + 5.5,
                    8.0,
                    font_stack,
                    leg_font,
                    "#1E293B",
                    anchor="start",
                )
            )
            out.append("        </g>")
        out.append("      </g>")

    ref_h_pts: list[tuple[float, str, float]] = [
        (rv, rlbl, y_to_pt(rv)) for rv, rlbl in ref_h_raw if (not is_log or rv > 0)
    ]
    has_zero_hline = any(abs(rv) < 1e-9 for rv, _, _ in ref_h_pts)

    # Horizontal gridlines & Y ticks
    for t_idx, tv in enumerate(ticks):
        ty = y_to_pt(tv)
        if ty < plot_y1 - 0.5 or ty > plot_y2 + 0.5:
            continue
        near_ref = any(abs(ty - ry_p) < 0.85 for _, _, ry_p in ref_h_pts)
        if abs(tv - y_min) > 1e-9 and not near_ref:
            out.append(
                f'      <line id="grid-y-{_esc(letter)}-{t_idx}" x1="{_f(plot_x1)}" y1="{_f(ty)}" '
                f'x2="{_f(plot_x2)}" y2="{_f(ty)}" stroke="#E2E8F0" stroke-width="0.60" stroke-dasharray="3,2"/>'
            )
        out.append(
            f'      <line id="tick-y-{_esc(letter)}-{t_idx}" x1="{_f(plot_x1 - 3.0)}" y1="{_f(ty)}" '
            f'x2="{_f(plot_x1)}" y2="{_f(ty)}" stroke="#334155" stroke-width="0.70"/>'
        )
        out.append(
            "      "
            + _render_multiline_text(
                f"ytick-lbl-{letter}-{t_idx}",
                [_format_tick_val(tv, is_log=is_log)],
                plot_x1 - 5.5,
                ty + tick_font * 0.34,
                8.0,
                font_stack,
                tick_font,
                "#334155",
                anchor="end",
            )
        )

    # Minor decade ticks on log Y-axis (only when step == 1 and <= 7 decades to prevent dense tick smear)
    if is_log and y_min > 0 and y_max > y_min:
        e0 = int(round(math.log10(y_min)))
        e1 = int(round(math.log10(y_max)))
        if 0 < (e1 - e0) <= 7 and len(ticks) == (e1 - e0) + 1:
            for dec in range(e0, e1):
                for mult in range(2, 10):
                    mv = mult * (10.0 ** dec)
                    if y_min < mv < y_max:
                        my = y_to_pt(mv)
                        out.append(
                            f'      <line id="mtick-y-{_esc(letter)}-{dec}-{mult}" x1="{_f(plot_x1 - 1.6)}" y1="{_f(my)}" '
                            f'x2="{_f(plot_x1)}" y2="{_f(my)}" stroke="#64748B" stroke-width="0.55"/>'
                        )

    # Axes (+ crisp solid y=0 reference line whenever bars cross zero and no hline=0 duplicates it — CURE X1)
    out.append(
        f'      <line id="axis-y-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y1)}" '
        f'x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>'
    )
    out.append(
        f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" '
        f'x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>'
    )
    if (not is_log) and y_min < 0.0 < y_max and not has_zero_hline:
        out.append(
            f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(zero_y_pt)}" '
            f'x2="{_f(plot_x2)}" y2="{_f(zero_y_pt)}" stroke="#475569" stroke-width="0.70"/>'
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

    occupied_rects: list[tuple[float, float, float, float]] = []
    ref_v_pts: list[tuple[float, str, float]] = []
    scatter_ols_meta: list[dict[str, Any]] = []
    x_min_ln, x_max_ln = x_min_sc, x_max_sc
    x_scale_ln = "linear"

    # Data marks
    n_rows = len(table.rows)
    if chart == "bar" and n_rows > 0:
        n_series = max(1, len(y_cols))
        slot_w = plot_w / n_rows
        group_w = slot_w * 0.62
        bar_w = min(42.0, group_w / n_series)
        zero_y = y_to_pt(zero_val)

        for r_i, row in enumerate(table.rows):
            row_idx = row.get("_row_idx", str(r_i + 1))
            key_val = row.get(x_col, f"r{row_idx}")
            slot_cx = plot_x1 + (r_i + 0.5) * slot_w

            # X tick and category label (auto-rotated -28 deg when crowded so labels never collide)
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{r_i}" x1="{_f(slot_cx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(slot_cx)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.80"/>'
            )
            if rotate_xticks:
                rx_p = slot_cx + 1.5
                ry_p = plot_y2 + 6.0
                out.append(f'      <g transform="rotate(-28 {_f(rx_p)} {_f(ry_p)})">')
                out.append(
                    "        "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{r_i}",
                        [key_val],
                        rx_p,
                        ry_p + 2.0,
                        7.0,
                        font_stack,
                        5.6,
                        "#1E293B",
                        anchor="end",
                        all_bold=True,
                    )
                )
                out.append("      </g>")
            else:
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
                if fv is None or (is_log and fv <= 0):
                    continue
                ev_raw = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                ev = abs(ev_raw) if ev_raw is not None else None
                cat_key = key_val if n_series == 1 else yc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[0])

                bx = slot_cx - (bar_w * n_series) * 0.5 + s_i * bar_w
                val_y = y_to_pt(fv)
                by = min(val_y, zero_y)
                bh = max(0.5, abs(zero_y - val_y))
                mark_id = f"mark-{letter}-r{row_idx}" if n_series == 1 else f"mark-{letter}-s{s_i}-r{row_idx}"
                err_attr = f' data-err="{_f_num(ev)}"' if ev is not None else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark bar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(fv)}"{err_attr} '
                    f'x="{_f(bx)}" y="{_f(by)}" width="{_f(bar_w)}" height="{_f(bh)}" rx="1.80" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.88" stroke="#1E293B" stroke-width="0.65"/>'
                )

                top_label_y = by
                bot_label_y = by + bh
                if ev is not None and ev > 0:
                    eb_cx = bx + bar_w * 0.5
                    eb_y1 = y_to_pt(min(y_max, fv + ev))
                    eb_lo_v = max(y_min, fv - ev)
                    eb_y2 = y_to_pt(eb_lo_v)
                    cap = min(4.0, bar_w * 0.25)
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev)}" '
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
                v_str = _format_num(fv)
                vw = measure_text_pt(v_str, 6.1, bold=True)
                vcx = bx + bar_w * 0.5
                occupied_rects.append((vcx - vw * 0.5 - 1.0, val_lbl_y - 6.5, vcx + vw * 0.5 + 1.0, val_lbl_y + 1.0))
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}",
                        [v_str],
                        vcx,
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
            raw_x_lo = min(v for v in x_nums if v is not None)
            raw_x_hi = max(v for v in x_nums if v is not None)
            pad_in = plot_w * 0.06
            use_log_x = (raw_x_lo > 0.0 and (raw_x_hi / raw_x_lo) >= 100.0)
            x_pool_ln = [v for v in x_nums if v is not None] + [
                rv for rv, _ in ref_v_raw if (not use_log_x or rv > 0)
            ]
            x_min_v = min(x_pool_ln)
            x_max_v = max(x_pool_ln)
            x_min_ln, x_max_ln = x_min_v, x_max_v
            x_scale_ln = "log" if use_log_x else "linear"
            if use_log_x:
                lx_min_l = math.log10(max(x_min_v, 1e-300))
                lx_span_l = (math.log10(max(x_max_v, 1e-300)) - lx_min_l) or 1.0

                def x_to_pt(idx_r: int) -> float:
                    xv = x_nums[idx_r]
                    assert xv is not None
                    return plot_x1 + pad_in + ((math.log10(max(xv, 1e-300)) - lx_min_l) / lx_span_l) * (plot_w - 2.0 * pad_in)

                for rv, rlbl in ref_v_raw:
                    if rv > 0:
                        rx_p = plot_x1 + pad_in + ((math.log10(max(rv, 1e-300)) - lx_min_l) / lx_span_l) * (plot_w - 2.0 * pad_in)
                        ref_v_pts.append((rv, rlbl, rx_p))
            else:
                x_span_l = (x_max_v - x_min_v) or 1.0

                def x_to_pt(idx_r: int) -> float:
                    xv = x_nums[idx_r]
                    assert xv is not None
                    return plot_x1 + pad_in + ((xv - x_min_v) / x_span_l) * (plot_w - 2.0 * pad_in)

                for rv, rlbl in ref_v_raw:
                    rx_p = plot_x1 + pad_in + ((rv - x_min_v) / x_span_l) * (plot_w - 2.0 * pad_in)
                    ref_v_pts.append((rv, rlbl, rx_p))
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
                if fv is None or (is_log and fv <= 0):
                    continue
                ev_raw = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                ev = abs(ev_raw) if ev_raw is not None else None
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
                    eb_y1 = y_to_pt(min(y_max, fv + ev))
                    eb_y2 = y_to_pt(max(y_min, fv - ev))
                    cap = 3.2
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev)}" '
                        f'x1="{_f(px)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(px)}" y2="{_f(eb_y2)}" stroke="{_esc(stroke_hex)}" stroke-width="0.90"/>'
                    )
                    out.append(
                        f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(px + cap)}" y2="{_f(eb_y1)}" stroke="{_esc(stroke_hex)}" stroke-width="0.90"/>'
                    )
                    out.append(
                        f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y2)}" '
                        f'x2="{_f(px + cap)}" y2="{_f(eb_y2)}" stroke="{_esc(stroke_hex)}" stroke-width="0.90"/>'
                    )
                out.append(
                    f'      <circle id="{_esc(mark_id)}" class="data-mark line-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(yc)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(fv)}" cx="{_f(px)}" cy="{_f(py)}" r="2.20" '
                    f'fill="{_esc(stroke_hex)}" stroke="none"/>'
                )

    elif chart == "scatter" and n_rows > 0:
        x_span_sc = (x_max_sc - x_min_sc) or 1.0

        def sx_to_pt(xv: float) -> float:
            return plot_x1 + ((xv - x_min_sc) / x_span_sc) * plot_w

        ref_v_pts = [(rv, rlbl, sx_to_pt(rv)) for rv, rlbl in ref_v_raw]
        for t_idx, txv in enumerate(x_ticks_sc):
            tx = sx_to_pt(txv)
            if tx < plot_x1 - 0.5 or tx > plot_x2 + 0.5:
                continue
            near_v = any(abs(tx - rx_p) < 0.85 for _, _, rx_p in ref_v_pts)
            if abs(txv - x_min_sc) > 1e-9 and not near_v:
                out.append(
                    f'      <line id="grid-x-{_esc(letter)}-{t_idx}" x1="{_f(tx)}" y1="{_f(plot_y1)}" '
                    f'x2="{_f(tx)}" y2="{_f(plot_y2)}" stroke="#E2E8F0" stroke-width="0.60" stroke-dasharray="3,2"/>'
                )
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{t_idx}" x1="{_f(tx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(tx)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.70"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"xtick-lbl-{letter}-{t_idx}",
                    [_format_num(txv)],
                    tx,
                    plot_y2 + 10.5,
                    8.0,
                    font_stack,
                    6.0,
                    "#334155",
                    anchor="middle",
                )
            )

        # Build series list: grouped color_by (1 Y col) OR multi-Y cols
        shapes_cycle = ("circle", "square", "diamond", "triangle")
        series_defs: list[tuple[int, str, str, str, list[tuple[str, str, float, float, Optional[float], str]]]] = []
        if color_by_col and len(y_cols) == 1:
            yc0 = y_cols[0]
            ec0 = err_cols[0] if err_cols else ""
            for s_i, grp_name in enumerate(categories):
                g_pts: list[tuple[str, str, float, float, Optional[float], str]] = []
                for r_i, row in enumerate(table.rows):
                    xv = _parse_float(row.get(x_col, ""))
                    yv = _parse_float(row.get(yc0, ""))
                    if xv is None or yv is None or (is_log and yv <= 0):
                        continue
                    gv = row.get(color_by_col, "").strip() or yc0
                    if gv != grp_name:
                        continue
                    ev_raw = _parse_float(row.get(ec0, "")) if ec0 else None
                    ev = abs(ev_raw) if ev_raw is not None else None
                    row_idx = row.get("_row_idx", str(r_i + 1))
                    g_pts.append((row_idx, row.get(x_col, ""), xv, yv, ev, ec0))
                series_defs.append((s_i, grp_name, yc0, cmap.get(grp_name, DATA_PALETTE[s_i % len(DATA_PALETTE)]), g_pts))
        else:
            for s_i, yc in enumerate(y_cols):
                ec = err_cols[s_i] if s_i < len(err_cols) else ""
                s_pts: list[tuple[str, str, float, float, Optional[float], str]] = []
                for r_i, row in enumerate(table.rows):
                    xv = _parse_float(row.get(x_col, ""))
                    yv = _parse_float(row.get(yc, ""))
                    if xv is None or yv is None or (is_log and yv <= 0):
                        continue
                    ev_raw = _parse_float(row.get(ec, "")) if ec else None
                    ev = abs(ev_raw) if ev_raw is not None else None
                    row_idx = row.get("_row_idx", str(r_i + 1))
                    s_pts.append((row_idx, row.get(x_col, ""), xv, yv, ev, ec))
                series_defs.append((s_i, yc, yc, cmap.get(yc, DATA_PALETTE[s_i % len(DATA_PALETTE)]), s_pts))

        for s_i, cat_name, yc, col_hex, s_pts in series_defs:
            shape_k = shapes_cycle[s_i % len(shapes_cycle)]
            for row_idx, key_val, xv, yv, ev, ec in s_pts:
                px = sx_to_pt(xv)
                py = y_to_pt(yv)
                mark_id = f"mark-{letter}-s{s_i}-r{row_idx}"
                if ev is not None and ev > 0:
                    eb_y1 = y_to_pt(min(y_max, yv + ev))
                    eb_y2 = y_to_pt(max(y_min, yv - ev))
                    cap = 2.8
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(ec)}" data-err="{_f_num(ev)}" '
                        f'x1="{_f(px)}" y1="{_f(eb_y1)}" x2="{_f(px)}" y2="{_f(eb_y2)}" '
                        f'stroke="{_esc(col_hex)}" stroke-width="0.85"/>'
                    )
                    out.append(
                        f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(px + cap)}" y2="{_f(eb_y1)}" stroke="{_esc(col_hex)}" stroke-width="0.85"/>'
                    )
                    out.append(
                        f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y2)}" '
                        f'x2="{_f(px + cap)}" y2="{_f(eb_y2)}" stroke="{_esc(col_hex)}" stroke-width="0.85"/>'
                    )
                err_attr = f' data-err="{_f_num(ev)}"' if ev is not None else ""
                common_attrs = (
                    f'id="{_esc(mark_id)}" class="data-mark scatter-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_name)}" data-col="{_esc(yc)}" '
                    f'data-x="{_f_num(xv)}" data-value="{_f_num(yv)}" data-cx="{_f(px)}" data-cy="{_f(py)}"{err_attr}'
                )
                if shape_k == "circle":
                    out.append(
                        f'      <circle {common_attrs} cx="{_f(px)}" cy="{_f(py)}" r="2.50" '
                        f'fill="{_esc(col_hex)}" fill-opacity="0.90" stroke="none"/>'
                    )
                elif shape_k == "square":
                    out.append(
                        f'      <rect {common_attrs} x="{_f(px - 2.25)}" y="{_f(py - 2.25)}" width="4.50" height="4.50" '
                        f'fill="{_esc(col_hex)}" fill-opacity="0.90" stroke="none"/>'
                    )
                elif shape_k == "diamond":
                    pts_d = f"{_f(px)},{_f(py - 3.0)} {_f(px + 3.0)},{_f(py)} {_f(px)},{_f(py + 3.0)} {_f(px - 3.0)},{_f(py)}"
                    out.append(
                        f'      <polygon {common_attrs} points="{pts_d}" '
                        f'fill="{_esc(col_hex)}" fill-opacity="0.90" stroke="none"/>'
                    )
                else:
                    pts_t = f"{_f(px)},{_f(py - 3.0)} {_f(px + 2.8)},{_f(py + 2.4)} {_f(px - 2.8)},{_f(py + 2.4)}"
                    out.append(
                        f'      <polygon {common_attrs} points="{pts_t}" '
                        f'fill="{_esc(col_hex)}" fill-opacity="0.90" stroke="none"/>'
                    )
                occupied_rects.append((px - 3.5, py - 3.5, px + 3.5, py + 3.5))

            if pspec.fit == "linear" and len(s_pts) >= 2:
                xs_f = [p[2] for p in s_pts]
                ys_f = [math.log10(p[3]) if is_log else p[3] for p in s_pts]
                ols = _linear_ols(xs_f, ys_f)
                if ols is not None:
                    slope, intercept, r2 = ols
                    box_y1 = ly_min if is_log else y_min
                    box_y2 = (ly_min + y_span) if is_log else y_max
                    clipped = _clip_line_to_box(slope, intercept, x_min_sc, x_max_sc, box_y1, box_y2)
                    if clipped is not None:
                        cx1_d, cy1_d, cx2_d, cy2_d = clipped
                        fx1 = sx_to_pt(cx1_d)
                        fx2 = sx_to_pt(cx2_d)
                        fy1 = y_to_pt(10.0 ** cy1_d if is_log else cy1_d)
                        fy2 = y_to_pt(10.0 ** cy2_d if is_log else cy2_d)
                        out.append(
                            f'      <line id="fit-{_esc(letter)}-{s_i}" class="ols-fit" '
                            f'data-r2="{r2:.4f}" data-slope="{slope:.4g}" '
                            f'x1="{_f(fx1)}" y1="{_f(fy1)}" x2="{_f(fx2)}" y2="{_f(fy2)}" '
                            f'stroke="{_esc(col_hex)}" stroke-width="1.15" stroke-dasharray="4,2.5"/>'
                        )
                        if len(series_defs) > 1:
                            fit_lbl = f"{cat_name}: R^{{2}}={r2:.3f}"
                        elif plot_w < 175.0:
                            fit_lbl = f"R^{{2}} = {r2:.3f}"
                        else:
                            fit_lbl = f"R^{{2}} = {r2:.3f}, m = {_format_num(slope)}"
                        lbl_fs = 5.6
                        tw = measure_text_pt(_plain_sci_text(fit_lbl), lbl_fs, bold=True)
                        pw = min(max(24.0, tw + 6.5), max(30.0, plot_w - 6.0))
                        ph = 9.0
                        # Prefer corner opposite trendline slope, stacking cleanly for multiple series
                        y_stack = plot_y1 + 2.5 + s_i * (ph + 2.0)
                        cands = (
                            [
                                (plot_x1 + 3.0, y_stack),
                                (plot_x2 - pw - 3.0, plot_y2 - ph - 3.0 - s_i * (ph + 2.0)),
                                (plot_x2 - pw - 3.0, y_stack),
                            ]
                            if slope >= 0
                            else [
                                (plot_x2 - pw - 3.0, y_stack),
                                (plot_x1 + 3.0, plot_y2 - ph - 3.0 - s_i * (ph + 2.0)),
                                (plot_x1 + 3.0, y_stack),
                            ]
                        )
                        chosen = (
                            max(plot_x1 + 1.5, min(plot_x2 - pw - 1.5, cands[0][0])),
                            max(plot_y1 + 1.0, min(plot_y2 - ph - 1.0, cands[0][1])),
                        )
                        for cx, cy in cands:
                            cx_c = max(plot_x1 + 1.5, min(plot_x2 - pw - 1.5, cx))
                            cy_c = max(plot_y1 + 1.0, min(plot_y2 - ph - 1.0, cy))
                            box = (cx_c, cy_c, cx_c + pw, cy_c + ph)
                            if not any(_rects_overlap(box, o, pad=1.0) for o in occupied_rects):
                                chosen = (cx_c, cy_c)
                                break
                        px_b, py_b = chosen
                        occupied_rects.append((px_b, py_b, px_b + pw, py_b + ph))
                        out.append(
                            f'      <rect id="fit-bg-{_esc(letter)}-{s_i}" x="{_f(px_b)}" y="{_f(py_b)}" '
                            f'width="{_f(pw)}" height="{_f(ph)}" rx="1.80" fill="#FFFFFF" fill-opacity="0.93" '
                            f'stroke="{_esc(col_hex)}" stroke-width="0.50"/>'
                        )
                        out.append(
                            "      "
                            + _render_multiline_text(
                                f"fit-lbl-{letter}-{s_i}",
                                [fit_lbl],
                                px_b + pw * 0.5,
                                py_b + ph * 0.5 + lbl_fs * 0.34,
                                7.5,
                                font_stack,
                                lbl_fs,
                                col_hex,
                                anchor="middle",
                                all_bold=True,
                                css_class="ols-label",
                            )
                        )
                        scatter_ols_meta.append({
                            "series": cat_name,
                            "color": col_hex,
                            "x1": fx1,
                            "y1": fy1,
                            "x2": fx2,
                            "y2": fy2,
                            "r2": r2,
                            "slope": slope,
                            "label": fit_lbl,
                            "pill": (px_b, py_b, pw, ph),
                            "tx": px_b + pw * 0.5,
                            "ty": py_b + ph * 0.5,
                        })

    # Render hline & vline strictly LAST (above all marks/error-bars/value-labels/OLS lines — CURE V4/X4)
    ref_svg, h_meta, v_meta = _render_ref_lines_svg(
        letter, plot_x1, plot_x2, plot_y1, plot_y2, font_stack, ref_h_pts, ref_v_pts, occupied_rects
    )
    out.extend(ref_svg)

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
        x_min=x_min_ln if chart == "line" else x_min_sc,
        x_max=x_max_ln if chart == "line" else x_max_sc,
        x_ticks=list(x_ticks_sc),
        y_scale="log" if is_log else "linear",
        x_scale=x_scale_ln if chart == "line" else "linear",
        title_lines=title_lines,
        hbar_top_pad=0.0,
        scatter_ols=scatter_ols_meta,
        ref_hlines=h_meta,
        ref_vlines=v_meta,
        legend_cats=list(categories),
        render_errors=render_errors,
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
    """Apply explicit `data ... map=fill` table bindings to matching schematic nodes and attach fill legend (cures V1/X3).

    Returns (loaded_tables, matched_node_colors, errors).
    """
    tables_cache: dict[str, TableData] = dict(table_overrides or {})
    matched_colors: dict[str, str] = {}
    errors: list[str] = []
    fill_groups: list[tuple[str, list[tuple[str, str, str]]]] = []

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
        if (dspec.map_target or "").strip().lower() != "fill":
            continue
        table = tables_cache[dspec.id]
        x_col = _resolve_col_selector(dspec.key or (table.columns[0] if table.columns else ""), table)
        if not x_col:
            continue
        cats = [r.get(x_col, "") for r in table.rows if r.get(x_col, "")]
        cmap = build_color_map(cats)
        cat_lookup = {c.strip().lower(): (c, cmap[c]) for c in cats}
        matched_entries: list[tuple[str, str, str]] = []
        seen_cats: set[str] = set()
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
                cat_orig, stroke_hex = hit
                fill_hex = _tint_hex(stroke_hex, 0.84)
                pn.stroke = stroke_hex
                pn.accent = stroke_hex
                pn.fill = fill_hex
                matched_colors[pn.spec.id] = stroke_hex
                if cat_orig not in seen_cats:
                    seen_cats.add(cat_orig)
                    matched_entries.append((cat_orig, stroke_hex, fill_hex))
        if matched_entries:
            fill_groups.append(((dspec.legend or x_col or "Fill").strip(), matched_entries))

    if fill_groups:
        attach_fill_legend(layout, fill_groups)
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
            if any(e.startswith(f"Data {dspec.id}:") for e in errors):
                continue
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
        table = tables_cache[dspec.id]
        bp = render_data_panel_svg(pp, dspec, table, font_family=layout.font_family)
        if bp.render_errors:
            errors.extend(bp.render_errors)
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
        elif c.op == "pct_decrease":
            if abs(b_val) < 1e-12:
                issues.append(f"{c.id}: division by zero in pct_decrease")
                continue
            comp = ((b_val - a_val) / b_val) * 100.0
        elif c.op == "pp":
            comp = a_val - b_val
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
            "target": "derived numbers match source arithmetic (diff/ratio/fold/pct_change/pct_decrease/pp)",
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


def _decode_axis_coord(
    pos_pt: float,
    p1: float,
    p2: float,
    v_min: float,
    v_max: float,
    *,
    is_log: bool = False,
    inverted: bool = True,
) -> float:
    span = p2 - p1
    if abs(span) <= 1e-9:
        return v_min
    frac = ((p2 - pos_pt) / span) if inverted else ((pos_pt - p1) / span)
    if is_log:
        lmin = math.log10(max(v_min, 1e-300))
        lmax = math.log10(max(v_max, 1e-300))
        return 10.0 ** (lmin + frac * (lmax - lmin))
    return v_min + frac * (v_max - v_min)


def _val_tol(
    val: float,
    v_min: float,
    v_max: float,
    is_log: bool,
    *,
    base_rel: float = 0.015,
    floor_lin: float = 0.02,
) -> float:
    if is_log:
        return max(1e-300, 0.035 * abs(val))
    return max(floor_lin, base_rel * (abs(v_max - v_min) or 1.0))


def _extract_geometry_maps(
    svg_text: str, panel_letter: Optional[str] = None
) -> tuple[dict[tuple[str, str, str], float], dict[tuple[str, str, str], float], dict[tuple[str, str, str], float]]:
    """Read back plotted numerical values STRICTLY from SVG mark geometry across bar, hbar, line, scatter (linear/log).

    Returns (by_key, by_row, scatter_x_by_row) keyed by (panel_letter, key_or_row, col_name).
    """
    root = ET.fromstring(svg_text)
    by_key: dict[tuple[str, str, str], float] = {}
    by_row: dict[tuple[str, str, str], float] = {}
    scatter_x_by_row: dict[tuple[str, str, str], float] = {}

    for el in root.iter():
        if el.attrib.get("data-kind") != "panel":
            continue
        pid = el.attrib.get("id", "")
        letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if panel_letter and letter != panel_letter:
            continue
        chart = el.attrib.get("data-chart", "").lower()

        if chart == "hbar":
            if "data-x-min" not in el.attrib or "data-plot-x1" not in el.attrib:
                continue
            x_min = float(el.attrib["data-x-min"])
            x_max = float(el.attrib["data-x-max"])
            plot_x1 = float(el.attrib["data-plot-x1"])
            plot_x2 = float(el.attrib["data-plot-x2"])
            if plot_x2 - plot_x1 <= 1e-6:
                continue
            is_log_x = (el.attrib.get("data-x-scale", "linear").lower() == "log")
            if "data-zero-x" in el.attrib:
                zero_x = float(el.attrib["data-zero-x"])
            else:
                zv = x_min if is_log_x else min(max(x_min, 0.0), x_max)
                zero_x = plot_x1 if is_log_x else (plot_x1 + ((zv - x_min) / ((x_max - x_min) or 1.0)) * (plot_x2 - plot_x1))
            for child in el.iter():
                if "data-mark" not in child.attrib.get("class", ""):
                    continue
                if _local_tag(child.tag) != "rect" or "x" not in child.attrib:
                    continue
                key = child.attrib.get("data-key", "")
                row_id = child.attrib.get("data-row", "")
                col = child.attrib.get("data-col", "")
                lx = float(child.attrib["x"])
                bw = float(child.attrib.get("width", "0"))
                if (not is_log_x) and x_min < 0.0 and abs((lx + bw) - zero_x) <= 0.85 and lx < zero_x - 0.85:
                    ref_x = lx
                else:
                    ref_x = lx + bw
                val = _decode_axis_coord(ref_x, plot_x1, plot_x2, x_min, x_max, is_log=is_log_x, inverted=False)
                by_key[(letter, key, col)] = val
                if row_id:
                    by_row[(letter, row_id, col)] = val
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
        is_log_y = (el.attrib.get("data-y-scale", "linear").lower() == "log")
        if "data-zero-y" in el.attrib:
            zero_y = float(el.attrib["data-zero-y"])
        else:
            zv = y_min if is_log_y else min(max(y_min, 0.0), y_max)
            zero_y = plot_y2 if is_log_y else (plot_y2 - ((zv - y_min) / ((y_max - y_min) or 1.0)) * plot_h)

        has_sc_x = ("data-x-min" in el.attrib and "data-plot-x1" in el.attrib and "data-plot-x2" in el.attrib)
        sc_x_min = float(el.attrib["data-x-min"]) if has_sc_x else 0.0
        sc_x_max = float(el.attrib["data-x-max"]) if has_sc_x else 1.0
        sc_px1 = float(el.attrib["data-plot-x1"]) if has_sc_x else 0.0
        sc_px2 = float(el.attrib["data-plot-x2"]) if has_sc_x else 1.0

        for child in el.iter():
            cls = child.attrib.get("class", "")
            if "data-mark" not in cls:
                continue
            tag = _local_tag(child.tag)
            key = child.attrib.get("data-key", "")
            row_id = child.attrib.get("data-row", "")
            col = child.attrib.get("data-col", "")
            if "scatter-mark" in cls or chart == "scatter":
                cx_pt: Optional[float] = None
                cy_pt: Optional[float] = None
                if tag == "circle" and "cx" in child.attrib and "cy" in child.attrib:
                    cx_pt = float(child.attrib["cx"])
                    cy_pt = float(child.attrib["cy"])
                elif tag == "rect" and "x" in child.attrib and "y" in child.attrib:
                    cx_pt = float(child.attrib["x"]) + float(child.attrib.get("width", "0")) * 0.5
                    cy_pt = float(child.attrib["y"]) + float(child.attrib.get("height", "0")) * 0.5
                elif "data-cx" in child.attrib and "data-cy" in child.attrib:
                    cx_pt = float(child.attrib["data-cx"])
                    cy_pt = float(child.attrib["data-cy"])
                elif tag == "polygon" and "points" in child.attrib:
                    pairs = [p.split(",") for p in child.attrib["points"].split() if "," in p]
                    if pairs:
                        cx_pt = sum(float(a) for a, _ in pairs) / len(pairs)
                        cy_pt = sum(float(b) for _, b in pairs) / len(pairs)
                if cy_pt is not None:
                    val = _decode_axis_coord(cy_pt, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
                    by_key[(letter, key, col)] = val
                    if row_id:
                        by_row[(letter, row_id, col)] = val
                if cx_pt is not None and has_sc_x and (sc_px2 - sc_px1) > 1e-6 and row_id:
                    xval = _decode_axis_coord(cx_pt, sc_px1, sc_px2, sc_x_min, sc_x_max, is_log=False, inverted=False)
                    scatter_x_by_row[(letter, row_id, col)] = xval
            elif tag == "rect" and "y" in child.attrib:
                top_y = float(child.attrib["y"])
                bh = float(child.attrib.get("height", "0"))
                # Negative bars start at zero_y and extend downward to top_y + height!
                if (not is_log_y) and y_min < 0.0 and abs(top_y - zero_y) <= 0.85 and (top_y + bh) > zero_y + 0.85:
                    ref_y = top_y + bh
                else:
                    ref_y = top_y
                val = _decode_axis_coord(ref_y, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
                by_key[(letter, key, col)] = val
                if row_id:
                    by_row[(letter, row_id, col)] = val
            elif tag == "circle" and "cy" in child.attrib:
                cy = float(child.attrib["cy"])
                val = _decode_axis_coord(cy, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
                by_key[(letter, key, col)] = val
                if row_id:
                    by_row[(letter, row_id, col)] = val
    return by_key, by_row, scatter_x_by_row


def extract_geometry_values(svg_text: str, panel_letter: Optional[str] = None) -> dict[tuple[str, str, str], float]:
    """Read back plotted numerical values STRICTLY from SVG mark geometry (y/cy/x vs axis scale).

    Returns {(panel_letter, row_key, col_name): geom_value}.
    """
    by_key, _, _ = _extract_geometry_maps(svg_text, panel_letter=panel_letter)
    return by_key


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


def _extract_error_bar_maps(
    svg_text: str,
    panel_letter: Optional[str] = None,
) -> tuple[dict[tuple[str, str, str], tuple[float, float]], dict[tuple[str, str, str], tuple[float, float]]]:
    """Read back rendered error-bar upper/lower data endpoints strictly from SVG <line> geometry (bar/hbar/line/scatter, linear/log)."""
    root = ET.fromstring(svg_text)
    by_key: dict[tuple[str, str, str], tuple[float, float]] = {}
    by_row: dict[tuple[str, str, str], tuple[float, float]] = {}

    for el in root.iter():
        if el.attrib.get("data-kind") != "panel":
            continue
        pid = el.attrib.get("id", "")
        letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if panel_letter and letter != panel_letter:
            continue
        chart = el.attrib.get("data-chart", "").lower()

        mark_meta: dict[str, tuple[str, str, str]] = {}
        for ch in el.iter():
            if "data-mark" in ch.attrib.get("class", ""):
                mid = ch.attrib.get("id", "")
                if mid:
                    mark_meta[mid] = (
                        ch.attrib.get("data-key", ""),
                        ch.attrib.get("data-col", ""),
                        ch.attrib.get("data-row", ""),
                    )

        if chart == "hbar":
            if "data-x-min" not in el.attrib or "data-plot-x1" not in el.attrib:
                continue
            x_min = float(el.attrib["data-x-min"])
            x_max = float(el.attrib["data-x-max"])
            px1 = float(el.attrib["data-plot-x1"])
            px2 = float(el.attrib["data-plot-x2"])
            if px2 - px1 <= 1e-6:
                continue
            is_log_x = (el.attrib.get("data-x-scale", "linear").lower() == "log")
            for ch in el.iter():
                cls = ch.attrib.get("class", "")
                eid = ch.attrib.get("id", "")
                if "error-bar" not in cls and not eid.startswith("err-mark-"):
                    continue
                if _local_tag(ch.tag) != "line" or "x1" not in ch.attrib or "x2" not in ch.attrib:
                    continue
                key = ch.attrib.get("data-key", "")
                col = ch.attrib.get("data-col", "")
                row_id = ch.attrib.get("data-row", "")
                if (not key or not col or not row_id) and eid.startswith("err-"):
                    mk = mark_meta.get(eid[4:])
                    if mk:
                        key = key or mk[0]
                        col = col or mk[1]
                        row_id = row_id or mk[2]
                v1 = _decode_axis_coord(float(ch.attrib["x1"]), px1, px2, x_min, x_max, is_log=is_log_x, inverted=False)
                v2 = _decode_axis_coord(float(ch.attrib["x2"]), px1, px2, x_min, x_max, is_log=is_log_x, inverted=False)
                hi_v, lo_v = (v1, v2) if v1 >= v2 else (v2, v1)
                by_key[(letter, key, col)] = (hi_v, lo_v)
                if row_id:
                    by_row[(letter, row_id, col)] = (hi_v, lo_v)
            continue

        if "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib:
            continue
        y_min = float(el.attrib["data-y-min"])
        y_max = float(el.attrib["data-y-max"])
        plot_y1 = float(el.attrib["data-plot-y1"])
        plot_y2 = float(el.attrib["data-plot-y2"])
        if plot_y2 - plot_y1 <= 1e-6:
            continue
        is_log_y = (el.attrib.get("data-y-scale", "linear").lower() == "log")

        for ch in el.iter():
            cls = ch.attrib.get("class", "")
            eid = ch.attrib.get("id", "")
            if "error-bar" not in cls and not eid.startswith("err-mark-"):
                continue
            if _local_tag(ch.tag) != "line" or "y1" not in ch.attrib or "y2" not in ch.attrib:
                continue
            key = ch.attrib.get("data-key", "")
            col = ch.attrib.get("data-col", "")
            row_id = ch.attrib.get("data-row", "")
            if (not key or not col or not row_id) and eid.startswith("err-"):
                mk = mark_meta.get(eid[4:])
                if mk:
                    key = key or mk[0]
                    col = col or mk[1]
                    row_id = row_id or mk[2]
            v1 = _decode_axis_coord(float(ch.attrib["y1"]), plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
            v2 = _decode_axis_coord(float(ch.attrib["y2"]), plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
            hi_v, lo_v = (v1, v2) if v1 >= v2 else (v2, v1)
            by_key[(letter, key, col)] = (hi_v, lo_v)
            if row_id:
                by_row[(letter, row_id, col)] = (hi_v, lo_v)
    return by_key, by_row


def extract_error_bar_endpoints(
    svg_text: str,
    panel_letter: Optional[str] = None,
) -> dict[tuple[str, str, str], tuple[float, float]]:
    """Read back rendered error-bar upper/lower data endpoints (hi_val, lo_val) strictly from SVG <line> geometry."""
    by_key, _ = _extract_error_bar_maps(svg_text, panel_letter=panel_letter)
    return by_key


_ERR_KW_RE = re.compile(r"\b(?:sd|s\.d\.|se|sem|err(?:or)?|std(?:dev)?|uncertainty)\b|标准差|误差", re.IGNORECASE)
_NUM_SCI_PAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_PM_OPT_PAT = rf"(?:\s*(?:±|\+/-|\+-)\s*({_NUM_SCI_PAT}))?"


def _parse_data_edit_clauses(er_str: str) -> tuple[list[tuple[int, int]], list[dict[str, Any]]]:
    """Parse prose edit_request into (keep_spans, edit_specs) supporting multi-cell & paired value+SD updates."""
    keep_patterns = (
        r"(?:while\s+|and\s+)?(?:keep(?:ing)?|retain(?:ing)?|preserv(?:e|ing)|leav(?:e|ing))\b(?:(?!\.(?:\s|$))[^;\n])*?(?:unchanged|intact|constant|fixed|as[- ]?is|same|unmodified)",
        r"(?:保持|保留|维持|其余|其他)[^。；;\n]*?(?:不变|原样|一致|相同|原值)",
        r"(?:(?!\.(?:\s|$))[^,;，。\n])*?(?:remain(?:s|ing)?\s+unchanged|stay(?:s)?\s+unchanged)",
    )
    keep_spans: list[tuple[int, int]] = []
    for kp in keep_patterns:
        for km in re.finditer(kp, er_str, flags=re.IGNORECASE):
            keep_spans.append((km.start(), km.end()))

    def _in_keep(abs_s: int, abs_e: int) -> bool:
        return any(ks <= abs_s and abs_e <= ke for ks, ke in keep_spans)

    def _extract_spec(seg: str, off: int) -> dict[str, Any]:
        o_v = n_v = o_e = n_e = None
        op_start: Optional[int] = None
        m_p = re.search(
            rf"(?:from|从|由)\s*({_NUM_SCI_PAT}){_PM_OPT_PAT}\s*(?:to|改为|修改为|更新为|调整为|变为|改成|换成|->|→|=>)\s*({_NUM_SCI_PAT}){_PM_OPT_PAT}",
            seg,
            flags=re.IGNORECASE,
        )
        if m_p:
            op_start = m_p.start()
            o_v = _parse_float(m_p.group(1))
            o_e = _parse_float(m_p.group(2)) if m_p.group(2) else None
            n_v = _parse_float(m_p.group(3))
            n_e = _parse_float(m_p.group(4)) if m_p.group(4) else None
        else:
            m_a = re.search(rf"({_NUM_SCI_PAT}){_PM_OPT_PAT}\s*(?:->|→|=>)\s*({_NUM_SCI_PAT}){_PM_OPT_PAT}", seg)
            if m_a:
                op_start = m_a.start()
                o_v = _parse_float(m_a.group(1))
                o_e = _parse_float(m_a.group(2)) if m_a.group(2) else None
                n_v = _parse_float(m_a.group(3))
                n_e = _parse_float(m_a.group(4)) if m_a.group(4) else None
        if n_v is None:
            v_ms = [
                m for m in re.finditer(
                    rf"(?:改为|修改为|更新为|调整为|设为|变为|改成|换成|为|\bto\b|->|→|=>)\s*({_NUM_SCI_PAT}){_PM_OPT_PAT}",
                    seg,
                    flags=re.IGNORECASE,
                )
                if not _in_keep(off + m.start(), off + m.end())
            ]
            if not v_ms:
                v_ms = [
                    m for m in re.finditer(rf"(?<![=<>!])=\s*({_NUM_SCI_PAT}){_PM_OPT_PAT}", seg, flags=re.IGNORECASE)
                    if not _in_keep(off + m.start(), off + m.end())
                    and not re.search(r"\b(?:x|y|t|n|p|k|m|r|ph|temp|id|col|row|panel|fig)\s*$", seg[: m.start()], flags=re.IGNORECASE)
                ]
            if v_ms:
                op_start = v_ms[-1].start()
                n_v = _parse_float(v_ms[-1].group(1))
                n_e = _parse_float(v_ms[-1].group(2)) if v_ms[-1].group(2) else None
        # Only classify as SD-only when the error keyword sits in the edit subject before the operator (outside parens)
        subj_clean = re.sub(r"\([^)]*\)|（[^）]*）", " ", seg[:op_start] if op_start is not None else seg)
        is_err_only = bool(o_e is None and n_e is None and n_v is not None and _ERR_KW_RE.search(subj_clean))
        return {
            "text": seg.strip(),
            "offset": off,
            "old_val": o_v,
            "new_val": n_v,
            "old_err": o_e,
            "new_err": n_e,
            "is_err_only": is_err_only,
        }

    raw_parts = [
        p.strip()
        for p in re.split(
            r"(?:[;。]|(?:\s+\band\b\s+|[,，]\s*)(?=(?:and\s+)?(?:keep(?:ing)?|retain(?:ing)?|preserv(?:e|ing)|leav(?:e|ing)|while\s+(?:keep|retain|preserv|leav)|保持|保留|维持))|[,，]\s*(?=[^,;，。\n]*(?:remain(?:s|ing)?|stay(?:s)?)\s+unchanged)|(?=\bwhile\s+(?:keep|retain|preserv|leav))|(?=(?:其余|其他|并保持|且保持)))",
            er_str,
            flags=re.IGNORECASE,
        )
        if p and p.strip()
    ]
    change_cue_re = re.compile(
        rf"(?:(?:from|从|由)\s*{_NUM_SCI_PAT}|{_NUM_SCI_PAT}\s*(?:->|→|=>)|\bto\s+{_NUM_SCI_PAT}|改为|修改为|更新为|调整为|设为|变为|改成|换成|{_ERR_KW_RE.pattern})",
        re.IGNORECASE,
    )
    and_split_re = re.compile(
        rf"(?:,?\s+\band\b\s+|，\s*(?:并|且)?\s*|以及\s*)(?=[^;。\n]*(?:(?:from|从|由)\s*{_NUM_SCI_PAT}|{_NUM_SCI_PAT}\s*(?:->|→|=>)|\bto\s+{_NUM_SCI_PAT}|改为|修改为|更新为|调整为|设为|变为|改成|换成|{_ERR_KW_RE.pattern}))",
        re.IGNORECASE,
    )

    def _split_commas(seg: str) -> list[str]:
        out_segs: list[str] = []
        cur = seg
        while True:
            hit = None
            for cm in re.finditer(r"[,，]\s*", cur):
                lhs, rhs = cur[: cm.start()], cur[cm.end() :]
                if re.search(r"\d", lhs) and change_cue_re.search(rhs):
                    hit = cm
                    break
            if hit is None:
                if cur.strip():
                    out_segs.append(cur.strip())
                break
            if cur[: hit.start()].strip():
                out_segs.append(cur[: hit.start()].strip())
            cur = cur[hit.end() :]
        return out_segs

    edit_specs: list[dict[str, Any]] = []
    search_cursor = 0
    for part in raw_parts:
        is_prot = bool(
            re.search(
                r"(?:remain(?:s|ing)?|stay(?:s)?)\s+(?:unchanged|intact|constant|fixed|as[- ]?is|same|unmodified)"
                r"|(?:keep(?:ing)?|retain(?:ing)?|preserv(?:e|ing)|leav(?:e|ing)|保持|保留|维持|其余|其他).*(?:unchanged|intact|constant|fixed|as[- ]?is|same|unmodified|不变|原样|一致|相同|原值)",
                part,
                re.IGNORECASE,
            )
        )
        if is_prot:
            continue
        sub_segs: list[str] = []
        for a_seg in and_split_re.split(part):
            if a_seg and a_seg.strip():
                sub_segs.extend(_split_commas(a_seg.strip()))
        for ss in sub_segs:
            pos = er_str.find(ss, search_cursor)
            if pos < 0:
                pos = max(0, er_str.find(ss))
            else:
                search_cursor = pos + len(ss)
            sp = _extract_spec(ss, pos)
            if sp["new_val"] is not None:
                edit_specs.append(sp)
    return keep_spans, edit_specs


def _resolve_data_edit_on_panel(
    raw_er: Any,
    bp0: BoundPanel,
) -> dict[str, Any]:
    """Resolve exact row key(s), column, new value, and optional paired SD against a single BoundPanel."""
    x_col0 = _resolve_col_selector(bp0.panel.spec.x or bp0.data_spec.key or (bp0.table.columns[0] if bp0.table.columns else ""), bp0.table)
    y_cols0 = [_resolve_col_selector(c.strip(), bp0.table) for c in (bp0.panel.spec.y or bp0.data_spec.value).split(",") if c.strip()]
    row_keys = [rw.get(x_col0, "").strip() for rw in bp0.table.rows if rw.get(x_col0, "").strip()]
    err_spec0 = bp0.panel.spec.err or bp0.data_spec.err
    err_cols0 = [_resolve_col_selector(c.strip(), bp0.table) for c in err_spec0.split(",") if c.strip()] if err_spec0 else []

    def _paired_err_col(col_name: Optional[str]) -> str:
        if col_name and col_name in y_cols0:
            idx_c = y_cols0.index(col_name)
            if idx_c < len(err_cols0) and err_cols0[idx_c]:
                return err_cols0[idx_c]
        if err_cols0:
            return err_cols0[0]
        # Fallback: locate a table error column matching col_name or sole error column
        err_cands = [c for c in bp0.table.columns if c and c != x_col0 and _ERR_COL_HINT_RE.search(c)]
        if len(err_cands) == 1:
            return err_cands[0]
        if col_name and err_cands:
            for ec in err_cands:
                if check_paired_error_column(col_name, ec, bp0.table) is None:
                    return ec
        return ""

    def _resolve_dict_item(item_d: dict[str, Any]) -> tuple[Optional[dict[str, Any]], str]:
        er_row = next(
            (item_d[k] for k in ("row", "row_key", "catalyst", "key", "sample") if item_d.get(k) is not None and str(item_d[k]).strip() != ""),
            None,
        )
        if er_row is None:
            return None, ""
        er_col = item_d.get("column") or item_d.get("col") or item_d.get("field")
        er_err_col = item_d.get("error_column") or item_d.get("err_col")
        er_new_d: Optional[float] = None
        for k_v in ("new_value", "after", "value", "updated_value", "to"):
            if item_d.get(k_v) is not None:
                fv = _parse_float(str(item_d[k_v]))
                if fv is not None:
                    er_new_d = fv
                    break
        er_new_e: Optional[float] = None
        for k_e in ("new_error", "err_new", "sd_new", "error_after", "new_sd", "sd", "error"):
            if item_d.get(k_e) is not None:
                fv = _parse_float(str(item_d[k_e]))
                if fv is not None:
                    er_new_e = fv
                    break
        rk_s = str(er_row).strip()
        canon_rk: Optional[str] = rk_s if rk_s in row_keys else None
        if canon_rk is None:
            num_hits = [k for k in row_keys if _num_keys_equal(k, rk_s)]
            if len(num_hits) == 1:
                canon_rk = num_hits[0]
        col_res = _resolve_col_selector(str(er_col), bp0.table) if er_col else (y_cols0[0] if y_cols0 else None)
        ec_res = _resolve_col_selector(str(er_err_col), bp0.table) if er_err_col else _paired_err_col(col_res)
        if canon_rk is None:
            return {
                "row_key": rk_s, "col_name": col_res, "err_col": ec_res,
                "new_value": er_new_d, "new_error": er_new_e,
            }, f"requested row_key {rk_s!r} not found in table keys {row_keys}"
        return {
            "row_key": canon_rk, "col_name": col_res, "err_col": ec_res,
            "new_value": er_new_d, "new_error": er_new_e,
        }, ""

    # Structured dict form (supports both `edits: [...]` multi-cell list and single-row dict + paired SD)
    if isinstance(raw_er, dict):
        if isinstance(raw_er.get("edits"), list) and raw_er["edits"]:
            res_eds: list[dict[str, Any]] = []
            first_err = ""
            for sub_d in raw_er["edits"]:
                if not isinstance(sub_d, dict):
                    continue
                merged_d = {k: v for k, v in raw_er.items() if k in ("column", "col", "field", "error_column", "err_col")}
                merged_d.update(sub_d)
                r_it, r_err = _resolve_dict_item(merged_d)
                if r_it is not None:
                    res_eds.append(r_it)
                if r_err and not first_err:
                    first_err = r_err
            if res_eds:
                e0 = res_eds[0]
                return {
                    "has_request": True, "row_key": e0["row_key"], "col_name": e0["col_name"],
                    "new_value": e0["new_value"], "err_col": e0["err_col"], "new_error": e0["new_error"],
                    "edits": res_eds, "error": first_err,
                }
        single_ed, single_err = _resolve_dict_item(raw_er)
        if single_ed is not None:
            return {
                "has_request": True, "row_key": single_ed["row_key"], "col_name": single_ed["col_name"],
                "new_value": single_ed["new_value"], "err_col": single_ed["err_col"], "new_error": single_ed["new_error"],
                "edits": [single_ed], "error": single_err,
            }
        # Dict without explicit row key (e.g. schematic rename edit_request) -> check if it has description/text
        desc = " ".join(str(v) for v in raw_er.values() if isinstance(v, str))
        if not desc:
            return {
                "has_request": False, "row_key": None, "col_name": None,
                "new_value": None, "err_col": "", "new_error": None, "edits": [], "error": "",
            }
        er_str = desc
    elif isinstance(raw_er, str):
        er_str = raw_er.strip()
    else:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "new_value": None, "err_col": "", "new_error": None, "edits": [], "error": "",
        }

    val_col_names = [
        c for c in bp0.table.columns
        if c and c != x_col0 and not _ERR_COL_HINT_RE.search(c)
    ]

    def _is_non_key_numeric_context(s: str, start: int) -> bool:
        prefix = s[max(0, start - 26) : start]
        if re.search(r"(?:figure|fig\.?|panel|table|sheet|图|表|面板)\s*$", prefix, flags=re.I):
            return True
        if re.search(r"(?:\bfrom|\bto|由|从|改为|修改为|更新为|调整为|设为|变为|改成|换成|为|->|→|=>|±|\+/-|\+-)\s*$", prefix, flags=re.I):
            return True
        if re.search(r"\b(?:value|val|sd|se|sem|err(?:or)?)\s*=\s*$", prefix, flags=re.I):
            return True
        for vc in val_col_names:
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(vc)}\s*=\s*$", prefix, flags=re.I):
                return True
        return False

    def _match_keys_in_text(txt: str) -> list[tuple[int, int, str]]:
        spans: list[tuple[int, int, str]] = []
        for kv in sorted(set(row_keys), key=lambda s: (-len(s), s)):
            pat = re.compile(rf"(?<![A-Za-z0-9/_.\-]){re.escape(kv)}(?![A-Za-z0-9/_\-])(?!\.\d)")
            for m in pat.finditer(txt):
                s0, e0 = m.start(), m.end()
                if _parse_float(kv) is not None and _is_non_key_numeric_context(txt, s0):
                    continue
                if any(ms <= s0 and e0 <= me for ms, me, _ in spans):
                    continue
                spans.append((s0, e0, kv))
        numeric_rks = [kv for kv in row_keys if _parse_float(kv) is not None]
        if numeric_rks:
            num_pat = re.compile(rf"(?<![A-Za-z0-9/_.\-])({_NUM_SCI_PAT})(?![A-Za-z0-9/_\-])(?!\.\d)")
            for m in num_pat.finditer(txt):
                s0, e0 = m.start(), m.end()
                if any(not (e0 <= ms or s0 >= me) for ms, me, _ in spans):
                    continue
                if _is_non_key_numeric_context(txt, s0):
                    continue
                tok = m.group(1)
                for kv in numeric_rks:
                    if _num_keys_equal(kv, tok):
                        spans.append((s0, e0, kv))
                        break
        return sorted(spans, key=lambda t: t[0])

    def _match_col_in_text(txt: str) -> Optional[str]:
        for cname in sorted(bp0.table.columns, key=lambda s: (-len(s), s)):
            if cname == x_col0 or _ERR_COL_HINT_RE.search(cname):
                continue
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(cname)}(?![A-Za-z0-9_])", txt, flags=re.IGNORECASE):
                return cname
        return None

    keep_spans, edit_specs = _parse_data_edit_clauses(er_str)
    matched_spans = _match_keys_in_text(er_str)
    matched_keys: list[str] = []
    for _, _, kv in matched_spans:
        if kv not in matched_keys:
            matched_keys.append(kv)

    # Identify explicitly protected ("keep unchanged") keys
    keep_keys: set[str] = set()
    for s0, e0, kv in matched_spans:
        if any(ks <= s0 and e0 <= ke for ks, ke in keep_spans):
            keep_keys.add(kv)
            continue
        raw_after = er_str[e0 : min(len(er_str), e0 + 22)]
        after_clause = re.split(r"[,;，；。.]|\b(?:while|whereas|and|but)\b|而|同时", raw_after, maxsplit=1, flags=re.I)[0]
        raw_before = er_str[max(0, s0 - 18) : s0]
        before_clause = re.split(r"[,;，；。.]|\b(?:to|from)\b|改为|更新为", raw_before, flags=re.I)[-1]
        if re.search(r"(?:保持|不变|unchanged|remains)", after_clause, re.IGNORECASE) or re.search(
            r"(?:保持|keep(?:ing)?|retain(?:ing)?)", before_clause, re.IGNORECASE
        ):
            keep_keys.add(kv)

    er_col = _match_col_in_text(er_str) or (y_cols0[0] if y_cols0 else None)

    # Multi-clause / paired-SD resolution ("Update Cu val to 50 and SD to 3.5" OR "Change Cu to 50 and Ag to 10")
    if len(edit_specs) >= 2:
        multi_edits: list[dict[str, Any]] = []
        unresolved_sub: list[str] = []
        ambiguous_sub: list[str] = []
        for sp in edit_specs:
            stxt = sp["text"]
            sub_keys: list[str] = []
            for _, _, kv in _match_keys_in_text(stxt):
                if kv not in keep_keys and kv not in sub_keys:
                    sub_keys.append(kv)
            col_sub = _match_col_in_text(stxt) or er_col
            if sp.get("is_err_only") and not sub_keys and multi_edits:
                prev_ed = multi_edits[-1]
                ec_p = prev_ed.get("err_col") or _paired_err_col(prev_ed.get("col_name"))
                if not ec_p:
                    unresolved_sub.append(f"no paired error column for {prev_ed['row_key']}")
                    continue
                prev_ed["err_col"] = ec_p
                prev_ed["new_error"] = sp["new_val"]
                continue
            if len(sub_keys) == 1:
                rk_sub = sub_keys[0]
                ec_sub = _paired_err_col(col_sub)
                existing_me = next((m for m in multi_edits if m["row_key"] == rk_sub and m["col_name"] == col_sub), None)
                if sp.get("is_err_only"):
                    if not ec_sub:
                        unresolved_sub.append(f"no paired error column for {rk_sub}")
                        continue
                    # Merge onto any existing edit for same (row_key, col_name)
                    if existing_me is not None:
                        existing_me["err_col"] = ec_sub
                        existing_me["new_error"] = sp["new_val"]
                    else:
                        multi_edits.append({
                            "row_key": rk_sub, "col_name": col_sub, "err_col": ec_sub,
                            "new_value": None, "new_error": sp["new_val"],
                        })
                else:
                    if existing_me is not None:
                        existing_me["new_value"] = sp["new_val"]
                        if sp["new_err"] is not None:
                            existing_me["err_col"] = ec_sub
                            existing_me["new_error"] = sp["new_err"]
                    else:
                        multi_edits.append({
                            "row_key": rk_sub, "col_name": col_sub, "err_col": ec_sub,
                            "new_value": sp["new_val"], "new_error": sp["new_err"],
                        })
            elif len(sub_keys) > 1:
                ambiguous_sub.append(f"{stxt!r} matched {sub_keys}")
            else:
                unresolved_sub.append(stxt)

        if unresolved_sub or ambiguous_sub:
            err_bits = (
                ([f"unresolved sub-clause(s): {unresolved_sub}"] if unresolved_sub else [])
                + ([f"ambiguous sub-clause(s): {ambiguous_sub}"] if ambiguous_sub else [])
            )
            return {
                "has_request": True, "row_key": None, "col_name": er_col,
                "new_value": edit_specs[0]["new_val"], "err_col": "", "new_error": None,
                "edits": [], "error": "; ".join(err_bits),
            }
        if multi_edits:
            e0 = multi_edits[0]
            return {
                "has_request": True, "row_key": e0["row_key"], "col_name": e0["col_name"],
                "new_value": e0["new_value"], "err_col": e0["err_col"], "new_error": e0["new_error"],
                "edits": multi_edits, "error": "",
            }

    # Single-clause path (supports single-cell, "20 +/- 1.2 -> 50 +/- 3.5", and SD-only "Update Cu SD to 3.5")
    er_new: Optional[float] = None
    er_new_err: Optional[float] = None
    is_err_only_single = False
    if edit_specs:
        sp0 = edit_specs[0]
        if sp0.get("is_err_only"):
            is_err_only_single = True
            er_new_err = sp0["new_val"]
        else:
            er_new = sp0["new_val"]
            er_new_err = sp0["new_err"]
    else:
        _NUM_VAL = rf"({_NUM_SCI_PAT})"
        val_matches = list(
            re.finditer(
                rf"(?:改为|修改为|更新为|调整为|设为|变为|改成|换成|\bto\b|->|→|=>)\s*{_NUM_VAL}",
                er_str,
                flags=re.IGNORECASE,
            )
        )
        if not val_matches:
            val_eq_pats = [r"\b(?:value|val)\s*=\s*" + _NUM_VAL] + [
                rf"(?<![A-Za-z0-9_]){re.escape(vc)}\s*=\s*{_NUM_VAL}" for vc in val_col_names
            ]
            for vp in val_eq_pats:
                ms_v = list(re.finditer(vp, er_str, flags=re.IGNORECASE))
                if ms_v:
                    val_matches = ms_v
                    break
        if not val_matches:
            val_matches = list(re.finditer(rf"=\s*{_NUM_VAL}", er_str, flags=re.IGNORECASE))
        if val_matches:
            er_new = _parse_float(val_matches[-1].group(1))

    explicit_data_kw = bool(
        re.search(
            r"(?<![A-Za-z0-9_-])(?:data\s+cell|table\s+cell|cell\s+value|value|row|column|bar\s+height|ratio|table|propagat\w*|error\s*bar|sd)(?![A-Za-z0-9_-])|(?:数据|表格|比值|数值|误差棒|柱高)",
            er_str,
            re.IGNORECASE,
        )
    )
    looks_schematic_rename = bool(
        re.search(
            r"(?<![A-Za-z0-9_-])(?:rename|recolor|retype|relabel|node|box|arrow|edge|group|label|title|caption|compartment|pathway|schematic)(?![A-Za-z0-9_-])|(?:节点|标签|箭头|方框|标题|分组|重命名|改名)",
            er_str,
            re.IGNORECASE,
        )
    )
    if er_new is None and er_new_err is None and looks_schematic_rename and not explicit_data_kw:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "new_value": None, "err_col": "", "new_error": None, "edits": [], "error": "",
        }
    is_data_edit_str = bool(
        matched_keys
        or er_new is not None
        or er_new_err is not None
        or explicit_data_kw
    )
    if not is_data_edit_str:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "new_value": None, "err_col": "", "new_error": None, "edits": [], "error": "",
        }

    if len(matched_keys) > 1:
        edit_cands = [k for k in matched_keys if k not in keep_keys]
        if len(edit_cands) == 1:
            matched_keys = edit_cands
        else:
            return {
                "has_request": True, "row_key": None, "col_name": er_col,
                "new_value": er_new, "err_col": "", "new_error": er_new_err, "edits": [],
                "error": f"ambiguous data edit_request matches multiple row keys: {matched_keys}",
            }

    if not matched_keys:
        return {
            "has_request": True, "row_key": None, "col_name": er_col,
            "new_value": er_new, "err_col": "", "new_error": er_new_err, "edits": [],
            "error": f"data edit_request {er_str!r} did not resolve to any exact row key in {row_keys}",
        }

    ec_single = _paired_err_col(er_col)
    if is_err_only_single and not ec_single:
        return {
            "has_request": True, "row_key": matched_keys[0], "col_name": er_col,
            "new_value": None, "err_col": "", "new_error": er_new_err, "edits": [],
            "error": f"error-bar edit requested for {matched_keys[0]!r} but no paired error column exists",
        }
    single_obj = {
        "row_key": matched_keys[0],
        "col_name": er_col,
        "err_col": ec_single,
        "new_value": er_new,
        "new_error": er_new_err,
    }
    return {
        "has_request": True,
        "row_key": matched_keys[0],
        "col_name": er_col,
        "new_value": er_new,
        "err_col": ec_single,
        "new_error": er_new_err,
        "edits": [single_obj],
        "error": "",
    }


def resolve_data_edit_request(
    workorder: dict[str, Any],
    bound_panels: list[BoundPanel],
) -> dict[str, Any]:
    """Resolve exact target panel, table, row key(s), column, new value, and paired SD across all bound panels."""
    raw_er = workorder.get("edit_request")
    if not raw_er or not bound_panels:
        return {
            "has_request": False, "row_key": None, "col_name": None,
            "new_value": None, "err_col": "", "new_error": None, "edits": [],
            "data_id": None, "panel_letter": None, "error": "",
        }

    if len(bound_panels) == 1:
        r0 = _resolve_data_edit_on_panel(raw_er, bound_panels[0])
        r0["data_id"] = bound_panels[0].data_spec.id
        r0["panel_letter"] = bound_panels[0].panel.letter
        return r0

    er_blob = (
        json.dumps(raw_er, ensure_ascii=False)
        if isinstance(raw_er, dict)
        else str(raw_er)
    )
    er_low = er_blob.lower()

    best_score = -10**9
    best_res: Optional[dict[str, Any]] = None
    for idx_bp, bp in enumerate(bound_panels):
        res = _resolve_data_edit_on_panel(raw_er, bp)
        res["data_id"] = bp.data_spec.id
        res["panel_letter"] = bp.panel.letter
        score = 0
        ltr = (bp.panel.letter or "").strip()
        pid = (bp.panel.spec.id or "").strip()
        did = (bp.data_spec.id or "").strip()
        ttl = (bp.panel.spec.title or "").strip()
        raw_tpath = getattr(bp.table, "path", None)
        tbl_file = str((raw_tpath.name if isinstance(raw_tpath, Path) else raw_tpath) or bp.data_spec.file or "").strip()
        tbl_sheet = str(getattr(bp.table, "sheet_name", "") or bp.data_spec.sheet or "").strip()
        # Explicit panel/table selector mention in dict or prose
        if isinstance(raw_er, dict):
            req_p = str(raw_er.get("panel") or raw_er.get("panel_id") or "").strip().lower()
            req_d = str(raw_er.get("data_id") or raw_er.get("table") or "").strip().lower()
            req_s = str(raw_er.get("sheet") or "").strip().lower()
            if req_p and req_p in (ltr.lower(), pid.lower(), f"panel {ltr.lower()}", f"panel-{ltr.lower()}"):
                score += 120
            if req_d and req_d in (did.lower(), tbl_file.lower()):
                score += 100
            if req_s and tbl_sheet and req_s == tbl_sheet.lower():
                score += 90
        if ltr and re.search(
            rf"(?:(?<![A-Za-z0-9_])panel\s*{re.escape(ltr)}(?![A-Za-z0-9_])|(?:子图|面板)\s*{re.escape(ltr)}(?![A-Za-z0-9_])|图\s*\d*\s*{re.escape(ltr)}(?![A-Za-z0-9_]))",
            er_blob,
            re.I,
        ):
            score += 100
        if did and re.search(rf"(?<![A-Za-z0-9_]){re.escape(did)}(?![A-Za-z0-9_])", er_blob):
            score += 60
        if ttl and len(ttl) >= 5 and ttl.lower() in er_low:
            score += 45
        if tbl_sheet and len(tbl_sheet) >= 3 and tbl_sheet.lower() in er_low:
            score += 40
        if res.get("has_request") and not res.get("error") and (res.get("edits") or res.get("row_key")):
            score += 50
            cn = str(res.get("col_name") or "")
            if cn and re.search(rf"(?<![A-Za-z0-9_]){re.escape(cn)}(?![A-Za-z0-9_])", er_blob, re.I):
                score += 15
        elif res.get("has_request") and "ambiguous" in str(res.get("error") or "").lower():
            score += 10
        # Slight tie-break favoring earlier panel only when scores tie
        if score > best_score:
            best_score = score
            best_res = res

    assert best_res is not None
    return best_res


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
    for de in d_errs:
        if de not in dt4_issues:
            dt4_issues.append(de)

    geo_vals, geo_by_row, scatter_x_by_row = _extract_geometry_maps(svg_text)
    err_endpoints, err_by_row = _extract_error_bar_maps(svg_text)

    for bp in bound_panels:
        letter = bp.panel.letter
        chart = bp.panel.spec.chart.lower()
        is_hbar = (chart == "hbar")
        is_log = (bp.x_scale == "log") if is_hbar else (bp.y_scale == "log")
        v_min = bp.x_min if is_hbar else bp.y_min
        v_max = bp.x_max if is_hbar else bp.y_max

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

        x_col = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        y_cols = [_resolve_col_selector(c.strip(), bp.table) for c in (bp.panel.spec.y or bp.data_spec.value).split(",") if c.strip()]
        err_spec = bp.panel.spec.err or bp.data_spec.err
        err_cols = [_resolve_col_selector(c.strip(), bp.table) for c in err_spec.split(",") if c.strip()] if err_spec else []
        color_by_col = _resolve_col_selector(bp.panel.spec.color_by, bp.table) if bp.panel.spec.color_by else ""

        # DT1: Legend entries equal used categories (single-series hbar intentionally omits redundant legend)
        skip_single_hbar_leg = (is_hbar and len(y_cols) == 1 and not legend_cats and int(panel_el.attrib.get("data-expected-legend", "0") or 0) == 0)
        if not skip_single_hbar_leg:
            if set(legend_cats) != set(used_cats) or len(legend_cats) != len(set(legend_cats)):
                dt1_issues.append(f"panel {letter}: legend={legend_cats} != used={used_cats}")
        if expected_legend_override is not None and set(expected_legend_override) != set(used_cats):
            dt1_issues.append(f"panel {letter}: workorder legend {expected_legend_override} disagrees with data {used_cats}")

        # DT2: Drawn categories equal source table categories
        if chart in ("bar", "hbar") and len(y_cols) == 1:
            expected_cats = [
                r.get(x_col, "") for r in bp.table.rows
                if r.get(x_col, "")
                and (_parse_float(r.get(y_cols[0], "")) is not None)
                and (not is_log or (_parse_float(r.get(y_cols[0], "")) or 0.0) > 0)
            ]
        elif chart == "scatter" and color_by_col and len(y_cols) == 1:
            expected_cats = []
            for r in bp.table.rows:
                if _parse_float(r.get(x_col, "")) is None:
                    continue
                fv_c = _parse_float(r.get(y_cols[0], ""))
                if fv_c is None or (is_log and fv_c <= 0):
                    continue
                gv = r.get(color_by_col, "").strip() or y_cols[0]
                if gv not in expected_cats:
                    expected_cats.append(gv)
        else:
            expected_cats = [
                yc for yc in y_cols
                if any(
                    (_parse_float(r.get(yc, "")) is not None)
                    and (not is_log or (_parse_float(r.get(yc, "")) or 0.0) > 0)
                    and (chart != "scatter" or _parse_float(r.get(x_col, "")) is not None)
                    for r in bp.table.rows
                )
            ]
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

        # DT4: Every mark's geometry-recomputed value (plus scatter X) AND error-bar endpoints equal table cells!
        x_tol_sc = max(0.02, 0.015 * (abs(bp.x_max - bp.x_min) or 1.0)) if chart == "scatter" else 0.02
        expected_err_n = 0
        for r_i, row in enumerate(bp.table.rows):
            row_id = f"r{row.get('_row_idx', str(r_i + 1))}"
            k = row.get(x_col, "")
            xv_sc = _parse_float(k) if chart == "scatter" else None
            if chart == "scatter" and xv_sc is None:
                continue
            for s_idx, yc in enumerate(y_cols):
                expected_v = _parse_float(row.get(yc, ""))
                if expected_v is None or (is_log and expected_v <= 0):
                    continue
                tol = _val_tol(expected_v, v_min, v_max, is_log)
                ev_f: Optional[float] = None
                if s_idx < len(err_cols):
                    ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                    ev_f = abs(ev_raw) if ev_raw is not None else None
                    if ev_f is not None and ev_f > 0:
                        expected_err_n += 1
                obs_v = geo_by_row.get((letter, row_id, yc))
                if obs_v is None:
                    obs_v = geo_vals.get((letter, k, yc))
                if obs_v is None:
                    dt4_issues.append(f"panel {letter}: missing mark for ({k}, {yc})")
                elif abs(obs_v - expected_v) > tol:
                    dt4_issues.append(f"panel {letter}: ({k}, {yc}) geom={obs_v:.4g} != cell={expected_v:.4g}")
                if chart == "scatter" and xv_sc is not None:
                    obs_x = scatter_x_by_row.get((letter, row_id, yc))
                    if obs_x is None or abs(obs_x - xv_sc) > x_tol_sc:
                        dt4_issues.append(f"panel {letter}: ({row_id}, {yc}) scatter x={obs_x} != cell={xv_sc}")
                if ev_f is not None and ev_f > 0:
                    ep = err_by_row.get((letter, row_id, yc)) or err_endpoints.get((letter, k, yc))
                    if ep is None:
                        dt4_issues.append(f"panel {letter}: missing error bar for ({k}, {yc})")
                    else:
                        exp_hi = min(v_max, expected_v + ev_f)
                        exp_lo = max(v_min, expected_v - ev_f)
                        tol_hi = _val_tol(exp_hi, v_min, v_max, is_log)
                        tol_lo = _val_tol(exp_lo, v_min, v_max, is_log)
                        if abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                            dt4_issues.append(
                                f"panel {letter}: ({k}, {yc}) error-bar endpoints=({ep[1]:.4g},{ep[0]:.4g}) "
                                f"!= expected=({exp_lo:.4g},{exp_hi:.4g})"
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

    geo_vals, geo_by_row, scatter_x_by_row = _extract_geometry_maps(svg_text)
    err_eps, err_by_row = _extract_error_bar_maps(svg_text)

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
        chart = pel.attrib.get("data-chart", "").lower()
        is_hbar = (chart == "hbar")
        is_log = (pel.attrib.get("data-x-scale" if is_hbar else "data-y-scale", "linear").lower() == "log")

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
            exp_err = sum(1 for m in marks if abs(_parse_float(m.attrib.get("data-err", "")) or 0.0) > 0.0)
        if not marks:
            dt2_err.append(f"{pid}: 0 plotted marks in saved SVG")
            dt4_err.append(f"{pid}: 0 plotted marks in saved SVG")
        elif exp_marks > 0 and len(marks) < exp_marks:
            dt4_err.append(f"{pid}: missing plotted marks (observed={len(marks)}, expected={exp_marks})")
        if exp_err > 0 and len(err_bars) < exp_err:
            dt4_err.append(f"{pid}: missing error bars in saved SVG (observed={len(err_bars)}, expected={exp_err})")
        if exp_leg > 0 and len(legends) < exp_leg:
            dt1_err.append(f"{pid}: missing legend items in saved SVG (observed={len(legends)}, expected={exp_leg})")

        v_min = _parse_float(pel.attrib.get("data-x-min" if is_hbar else "data-y-min", ""))
        v_max = _parse_float(pel.attrib.get("data-x-max" if is_hbar else "data-y-max", ""))
        vmin_f = v_min if v_min is not None else 0.0
        vmax_f = v_max if v_max is not None else 1.0
        sc_xmin = _parse_float(pel.attrib.get("data-x-min", "")) if chart == "scatter" else None
        sc_xmax = _parse_float(pel.attrib.get("data-x-max", "")) if chart == "scatter" else None
        x_tol_sc = max(0.025, 0.015 * (abs((sc_xmax or 1.0) - (sc_xmin or 0.0)) or 1.0)) if chart == "scatter" else 0.025

        # Verify rendered mark geometry & error-bar endpoints against mark attributes
        for me in marks:
            k = me.attrib.get("data-key", "")
            row_id = me.attrib.get("data-row", "")
            c = me.attrib.get("data-col", "")
            dv = _parse_float(me.attrib.get("data-value", ""))
            de_raw = _parse_float(me.attrib.get("data-err", ""))
            de = abs(de_raw) if de_raw is not None else None
            gv = geo_by_row.get((letter, row_id, c)) if row_id else None
            if gv is None:
                gv = geo_vals.get((letter, k, c))
            if dv is not None and gv is not None:
                tol = _val_tol(dv, vmin_f, vmax_f, is_log, floor_lin=0.025)
                if abs(gv - dv) > tol:
                    dt4_err.append(f"{pid}: mark ({k}, {c}) geom={gv:.4g} != data-value={dv:.4g}")
            if chart == "scatter" and row_id:
                dx_attr = _parse_float(me.attrib.get("data-x", ""))
                gx = scatter_x_by_row.get((letter, row_id, c))
                if dx_attr is not None and gx is not None and abs(gx - dx_attr) > x_tol_sc:
                    dt4_err.append(f"{pid}: scatter mark ({row_id}, {c}) x={gx:.4g} != data-x={dx_attr:.4g}")
            if de is not None and de > 0 and dv is not None and v_min is not None and v_max is not None:
                ep = (err_by_row.get((letter, row_id, c)) if row_id else None) or err_eps.get((letter, k, c))
                if ep is None:
                    dt4_err.append(f"{pid}: missing error-bar line for ({k}, {c})")
                else:
                    exp_hi = min(v_max, dv + de)
                    exp_lo = max(v_min, dv - de)
                    tol_hi = _val_tol(exp_hi, vmin_f, vmax_f, is_log, floor_lin=0.025)
                    tol_lo = _val_tol(exp_lo, vmin_f, vmax_f, is_log, floor_lin=0.025)
                    if abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                        dt4_err.append(
                            f"{pid}: error-bar ({k}, {c}) endpoints=({ep[1]:.4g},{ep[0]:.4g}) != expected=({exp_lo:.4g},{exp_hi:.4g})"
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
            for r_i, rw in enumerate(tbl.rows):
                row_id = f"r{rw.get('_row_idx', str(r_i + 1))}"
                k = rw.get(x_col, "")
                if chart == "scatter" and _parse_float(k) is None:
                    continue
                for si, yc in enumerate(y_cols):
                    tv = _parse_float(rw.get(yc, ""))
                    if tv is None or (is_log and tv <= 0):
                        continue
                    tol = _val_tol(tv, vmin_f, vmax_f, is_log, floor_lin=0.025)
                    gv = geo_by_row.get((letter, row_id, yc))
                    if gv is None:
                        gv = geo_vals.get((letter, k, yc))
                    if gv is None or abs(gv - tv) > tol:
                        dt4_err.append(f"{pid}: saved mark ({k}, {yc}) geom={gv} != table cell {tv}")
                    if si < len(err_cols) and err_cols[si] and v_min is not None and v_max is not None:
                        te_raw = _parse_float(rw.get(err_cols[si], ""))
                        te = abs(te_raw) if te_raw is not None else None
                        if te is not None and te > 0:
                            ep = err_by_row.get((letter, row_id, yc)) or err_eps.get((letter, k, yc))
                            exp_hi = min(v_max, tv + te)
                            exp_lo = max(v_min, tv - te)
                            tol_hi = _val_tol(exp_hi, vmin_f, vmax_f, is_log, floor_lin=0.025)
                            tol_lo = _val_tol(exp_lo, vmin_f, vmax_f, is_log, floor_lin=0.025)
                            if ep is None or abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                                dt4_err.append(
                                    f"{pid}: saved error-bar ({k}, {yc}) endpoints={ep} != table ({exp_lo:.4g},{exp_hi:.4g})"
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
    panel_letter: Optional[str] = None,
    row_key: Optional[str] = None,
    col_name: Optional[str] = None,
    new_value: Optional[float] = None,
    new_error: Optional[float] = None,
    edits: Optional[list[dict[str, Any]]] = None,
    error_reason: str = "",
    base_layout: Optional[FigureLayout] = None,
) -> dict[str, Any]:
    """Prove DT5: changing one or more target cells (and optional paired SD) updates ONLY those marks & error bars."""
    if error_reason:
        return {
            "id": "DT5",
            "target": "single-cell data change propagation",
            "method": "copy_mutate_rebuild_geom_diff",
            "expected": "unambiguous target row, column, and value",
            "observed": error_reason,
            "verdict": "fail",
        }
    layout_base = copy.deepcopy(base_layout) if base_layout is not None else layout_figure(ledger)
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

    req_edits: list[dict[str, Any]] = [dict(e) for e in (edits or []) if isinstance(e, dict)]
    if not req_edits:
        req_edits = [{
            "data_id": data_id,
            "row_key": row_key,
            "col_name": col_name,
            "new_value": new_value,
            "new_error": new_error,
        }]

    target_bp: Optional[BoundPanel] = None
    if panel_letter:
        pl_low = panel_letter.strip().lower()
        target_bp = next((b for b in base_bound if (b.panel.letter or "").strip().lower() == pl_low), None)
    if target_bp is None and data_id is not None:
        target_bp = next((b for b in base_bound if b.data_spec.id == data_id), None)
    if target_bp is None:
        target_bp = base_bound[0]

    target_chart = target_bp.panel.spec.chart.lower()
    target_is_hbar = (target_chart == "hbar")
    target_is_log = (target_bp.x_scale == "log") if target_is_hbar else (target_bp.y_scale == "log")

    x_col = _resolve_col_selector(target_bp.panel.spec.x or target_bp.data_spec.key or target_bp.table.columns[0], target_bp.table)
    y_cols = [_resolve_col_selector(c.strip(), target_bp.table) for c in (target_bp.panel.spec.y or target_bp.data_spec.value).split(",") if c.strip()]
    err_spec = target_bp.panel.spec.err or target_bp.data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), target_bp.table) for c in err_spec.split(",") if c.strip()] if err_spec else []

    mut_table = copy.deepcopy(target_bp.table)
    resolved_targets: list[dict[str, Any]] = []
    targets_by_cell: dict[tuple[int, str], dict[str, Any]] = {}
    for req_e in req_edits:
        e_rk = req_e.get("row_key")
        e_cn = req_e.get("col_name")
        e_nv = req_e.get("new_value")
        e_ne = req_e.get("new_error")
        e_ec_req = req_e.get("err_col")
        use_col = _resolve_col_selector(str(e_cn), target_bp.table) if e_cn else y_cols[0]
        if e_ec_req:
            use_err_col = _resolve_col_selector(str(e_ec_req), target_bp.table)
        else:
            use_err_col = err_cols[y_cols.index(use_col)] if (use_col in y_cols and y_cols.index(use_col) < len(err_cols)) else ""

        target_row_idx = None
        if e_rk is not None:
            for idx_r, row in enumerate(target_bp.table.rows):
                if row.get(x_col, "").strip() == str(e_rk).strip():
                    target_row_idx = idx_r
                    break
            if target_row_idx is None:
                for idx_r, row in enumerate(target_bp.table.rows):
                    if _num_keys_equal(row.get(x_col, ""), str(e_rk)):
                        target_row_idx = idx_r
                        break
            if target_row_idx is None:
                avail = [r.get(x_col, "") for r in target_bp.table.rows]
                return {
                    "id": "DT5",
                    "target": "single-cell data change propagation",
                    "method": "copy_mutate_rebuild_geom_diff",
                    "expected": f"exact row {e_rk!r} present in table",
                    "observed": f"requested row_key {e_rk!r} not found in table keys {avail}",
                    "verdict": "fail",
                }
        else:
            # Prefer first valid numeric (>0 if log) row
            for idx_r, row in enumerate(target_bp.table.rows):
                fv_c = _parse_float(row.get(use_col, ""))
                if fv_c is not None and (not target_is_log or fv_c > 0):
                    target_row_idx = idx_r
                    break
            if target_row_idx is None:
                target_row_idx = 0

        use_key = target_bp.table.rows[target_row_idx].get(x_col, "")
        use_row_id = f"r{target_bp.table.rows[target_row_idx].get('_row_idx', str(target_row_idx + 1))}"
        old_val = _parse_float(target_bp.table.rows[target_row_idx].get(use_col, ""))
        if old_val is None or (target_is_log and old_val <= 0):
            return {
                "id": "DT5",
                "target": "single-cell data change propagation",
                "method": "copy_mutate_rebuild_geom_diff",
                "expected": "positive numeric target cell" if target_is_log else "numeric target cell",
                "observed": f"cell ({use_key}, {use_col}) is invalid ({old_val})",
                "verdict": "fail",
            }
        old_err = _parse_float(target_bp.table.rows[target_row_idx].get(use_err_col, "")) if use_err_col else None
        use_new_err = abs(float(e_ne)) if (e_ne is not None and use_err_col) else None
        cell_k = (target_row_idx, use_col)
        prev_rt = targets_by_cell.get(cell_k)
        if prev_rt is not None:
            if e_nv is not None:
                if target_is_log and float(e_nv) <= 0:
                    return {
                        "id": "DT5",
                        "target": "single-cell data change propagation",
                        "method": "copy_mutate_rebuild_geom_diff",
                        "expected": "positive target value on scale=log panel",
                        "observed": f"requested new_value={e_nv} <= 0 on scale=log panel {target_bp.panel.letter}",
                        "verdict": "fail",
                    }
                prev_rt["after_value"] = float(e_nv)
                mut_table.rows[target_row_idx][use_col] = str(float(e_nv))
            if use_new_err is not None and use_err_col:
                prev_rt["error_column"] = use_err_col
                prev_rt["before_error"] = old_err if prev_rt["before_error"] is None else prev_rt["before_error"]
                prev_rt["after_error"] = use_new_err
                prev_rt["err_mutated"] = True
                mut_table.rows[target_row_idx][use_err_col] = str(use_new_err)
            continue

        if e_nv is not None:
            use_new = float(e_nv)
            if target_is_log and use_new <= 0:
                return {
                    "id": "DT5",
                    "target": "single-cell data change propagation",
                    "method": "copy_mutate_rebuild_geom_diff",
                    "expected": "positive target value on scale=log panel",
                    "observed": f"requested new_value={e_nv} <= 0 on scale=log panel {target_bp.panel.letter}",
                    "verdict": "fail",
                }
        elif e_ne is not None and use_err_col:
            use_new = old_val
        else:
            use_new = (old_val * 2.5) if target_is_log else round(old_val * 1.15 + 0.25, 2)

        mut_table.rows[target_row_idx][use_col] = str(use_new)
        if use_new_err is not None and use_err_col:
            mut_table.rows[target_row_idx][use_err_col] = str(use_new_err)
        rt_entry = {
            "row_idx": target_row_idx,
            "row_id": use_row_id,
            "row_key": use_key,
            "column": use_col,
            "error_column": use_err_col,
            "before_value": old_val,
            "after_value": use_new,
            "before_error": old_err,
            "after_error": use_new_err if use_new_err is not None else old_err,
            "err_mutated": use_new_err is not None,
        }
        resolved_targets.append(rt_entry)
        targets_by_cell[cell_k] = rt_entry

    svg_before = render_svg(layout_base, extra_panel_svgs=base_svgs)
    _, geo_row_before, _ = _extract_geometry_maps(svg_before, panel_letter=None)
    _, err_row_before = _extract_error_bar_maps(svg_before, panel_letter=None)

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
    _, geo_row_after, _ = _extract_geometry_maps(svg_after, panel_letter=None)
    _, err_row_after = _extract_error_bar_maps(svg_after, panel_letter=None)

    mut_bp = next((b for b in mut_bound if b.panel.letter == target_bp.panel.letter), mut_bound[0])
    panel_meta: dict[str, tuple[float, float, bool]] = {}
    for b_p in base_bound:
        m_p = next((mb for mb in mut_bound if mb.panel.letter == b_p.panel.letter), b_p)
        p_hbar = (b_p.panel.spec.chart.lower() == "hbar")
        p_log = (b_p.x_scale == "log") if p_hbar else (b_p.y_scale == "log")
        p_vmin = min(b_p.x_min, m_p.x_min) if p_hbar else min(b_p.y_min, m_p.y_min)
        p_vmax = max(b_p.x_max, m_p.x_max) if p_hbar else max(b_p.y_max, m_p.y_max)
        panel_meta[b_p.panel.letter] = (p_vmin, p_vmax, p_log)

    t_vmin, t_vmax, t_log = panel_meta.get(target_bp.panel.letter, (0.0, 1.0, target_is_log))
    mut_vmin = mut_bp.x_min if target_is_hbar else mut_bp.y_min
    mut_vmax = mut_bp.x_max if target_is_hbar else mut_bp.y_max
    problems: list[str] = []
    target_row_keys: set[tuple[str, str, str]] = set()

    for rt in resolved_targets:
        use_key = rt["row_key"]
        use_row_id = rt["row_id"]
        use_col = rt["column"]
        use_err_col = rt["error_column"]
        old_val = rt["before_value"]
        use_new = rt["after_value"]
        rk = (target_bp.panel.letter, use_row_id, use_col)
        target_row_keys.add(rk)
        v_before = geo_row_before.get(rk)
        v_after = geo_row_after.get(rk)
        rt["v_before"] = v_before
        rt["v_after"] = v_after
        tol = max(
            _val_tol(use_new, t_vmin, t_vmax, t_log, base_rel=0.005, floor_lin=0.03),
            0.015 * abs(use_new - old_val),
        )
        if v_after is None or abs(v_after - use_new) > tol:
            problems.append(f"target ({target_bp.panel.letter}, {use_key}, {use_col}) geom={v_after} != expected {use_new}")
        val_delta = abs(use_new - old_val)
        if val_delta > 1e-12:
            move_eps = min(1e-3, 0.1 * val_delta)
            if v_before is not None and v_after is not None and abs(v_after - v_before) < move_eps:
                problems.append(f"target ({target_bp.panel.letter}, {use_key}, {use_col}) did not move ({v_before} -> {v_after})")
        elif rt["err_mutated"]:
            ep_b = err_row_before.get(rk)
            ep_a = err_row_after.get(rk)
            b_err = rt.get("before_error")
            a_err = rt.get("after_error")
            err_delta = abs(float(a_err) - float(b_err)) if (b_err is not None and a_err is not None) else 0.0
            err_eps = min(1e-3, 0.1 * err_delta) if err_delta > 1e-12 else 1e-3
            if ep_b is not None and ep_a is not None and err_delta > 1e-12 and abs(ep_a[0] - ep_b[0]) < err_eps and abs(ep_a[1] - ep_b[1]) < err_eps:
                problems.append(f"target error bar ({use_key}, {use_col}) did not move ({ep_b} -> {ep_a})")

        if use_err_col:
            ev_raw = _parse_float(mut_table.rows[rt["row_idx"]].get(use_err_col, ""))
            ev_target = abs(ev_raw) if ev_raw is not None else None
            if ev_target is not None and ev_target > 0:
                ep_after = err_row_after.get(rk)
                exp_hi = min(mut_vmax, use_new + ev_target)
                exp_lo = max(mut_vmin, use_new - ev_target)
                tol_hi = max(tol, _val_tol(exp_hi, t_vmin, t_vmax, t_log, base_rel=0.015, floor_lin=0.03))
                tol_lo = max(tol, _val_tol(exp_lo, t_vmin, t_vmax, t_log, base_rel=0.015, floor_lin=0.03))
                if ep_after is None or abs(ep_after[0] - exp_hi) > tol_hi or abs(ep_after[1] - exp_lo) > tol_lo:
                    problems.append(f"target error-bar endpoints={ep_after} != expected=({exp_lo:.4g},{exp_hi:.4g})")

    unchanged_count = 0
    for rk, orig_v in geo_row_before.items():
        if rk in target_row_keys:
            continue
        p_vmin, p_vmax, p_log = panel_meta.get(rk[0], (t_vmin, t_vmax, t_log))
        k_tol = _val_tol(orig_v, p_vmin, p_vmax, p_log, base_rel=0.005, floor_lin=0.03)
        new_v = geo_row_after.get(rk)
        if new_v is None or abs(new_v - orig_v) > k_tol:
            problems.append(f"non-target {rk} drifted ({orig_v:.4g} -> {new_v})")
        else:
            unchanged_count += 1
        if rk in err_row_before:
            ep0 = err_row_before[rk]
            ep1 = err_row_after.get(rk)
            tol0 = _val_tol(ep0[0], p_vmin, p_vmax, p_log, base_rel=0.005, floor_lin=0.03)
            tol1 = _val_tol(ep0[1], p_vmin, p_vmax, p_log, base_rel=0.005, floor_lin=0.03)
            if ep1 is None or abs(ep1[0] - ep0[0]) > tol0 or abs(ep1[1] - ep0[1]) > tol1:
                problems.append(f"non-target error-bar {rk} drifted ({ep0} -> {ep1})")

    dt_after = verify_data_svg(svg_after, mut_bound)
    for c in dt_after:
        if c["verdict"] == "fail":
            problems.append(f"post-edit {c['id']} failed: {c['observed']}")

    rt0 = resolved_targets[0]
    exp_parts = [
        f"{rt['row_key']}.{rt['column']}: {rt['before_value']} -> {rt['after_value']}"
        + (f" (err {rt['before_error']}->{rt['after_error']})" if rt["err_mutated"] else "")
        for rt in resolved_targets
    ]
    obs_parts = [
        f"{rt['row_key']}.{rt['column']} geom {rt['v_before']:.4g}->{rt['v_after']:.4g}"
        + (f" err={rt['after_error']}" if rt["err_mutated"] else "")
        for rt in resolved_targets
        if rt.get("v_before") is not None and rt.get("v_after") is not None
    ]
    edits_public = [
        {
            "row_key": rt["row_key"],
            "column": rt["column"],
            "error_column": rt["error_column"],
            "before_value": rt["before_value"],
            "after_value": rt["after_value"],
            "before_error": rt["before_error"],
            "after_error": rt["after_error"],
        }
        for rt in resolved_targets
    ]
    return {
        "id": "DT5",
        "target": "single-cell data change propagation",
        "method": "copy_mutate_rebuild_geom_diff",
        "expected": "; ".join(exp_parts) + f"; {unchanged_count} others unchanged",
        "observed": (
            "; ".join(obs_parts) + f"; {unchanged_count} other marks & error bars unchanged"
            if not problems and len(obs_parts) == len(resolved_targets)
            else "; ".join(problems)
        ),
        "verdict": "pass" if not problems else "fail",
        "row_key": rt0["row_key"],
        "column": rt0["column"],
        "error_column": rt0["error_column"],
        "before_value": rt0["before_value"],
        "after_value": rt0["after_value"],
        "before_error": rt0["before_error"],
        "after_error": rt0["after_error"],
        "edits": edits_public,
        "svg_after": svg_after,
    }

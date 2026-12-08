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
        ticks.append(float(f"{cur:.10g}"))
        cur += step
    return y_min, y_max, ticks


def _f_exact(v: float) -> str:
    if abs(v) < 1e-12:
        return "0"
    return f"{v:.10g}"


def _format_num(v: float) -> str:
    if abs(v) < 1e-12:
        return "0"
    if abs(v) >= 0.5 and abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    if abs(v) >= 100:
        return f"{v:.1f}"
    if abs(v) < 0.01:
        return f"{v:.2g}"
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-") else f"{v:.2g}"


def _format_sci_label(raw: str) -> str:
    """Turn underscore scientific column identifiers (e.g. FE_Oxygenates) into clean sub/superscript notation."""
    if not raw:
        return ""
    s = raw.strip().replace("_to_", " / ")
    s = re.sub(r"([a-z]{3,})\(", r"\1 (", s)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+\)", ")", s)
    # Split glued scientific unit exponents (e.g. cm-2v-1s-1 -> cm-2 V-1 s-1) without splitting chemical formulas (H2O, Ag2Se, H3K9me2)
    s = re.sub(r"(?<![A-Za-z])(cm|mm|nm|μm|um|mol|min|mA|mW|eV)([-−]\d|[23])(?=[A-Za-z])", r"\1\2 ", s)
    s = re.sub(r"(?<![A-Za-z])(m|s|v|V|k|K|g|h)([-−]\d)(?=[A-Za-z])", r"\1\2 ", s)
    s = re.sub(r"\bv([-−]\d)\b", r"V\1", s)
    # Preserve already-braced _{...} / ^{...} notation AND convert FE_Oxygenates -> FE_{Oxygenates}
    s = re.sub(r"_\{([^}]+)\}", r"<SUB>{\1}", s)
    s = re.sub(r"\^\{([^}]+)\}", r"<SUP>{\1}", s)
    s = re.sub(r"\b([A-Z]{1,3})_([A-Za-z0-9]+)\b", r"\1<SUB>{\2}", s)
    s = s.replace("_", " ").replace("<SUB>", "_").replace("<SUP>", "^")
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

    x_col = _resolve_col_selector(pspec.x or data_spec.key or (table.columns[0] if table.columns else ""), table)
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    y_cols = [_resolve_col_selector(c.strip(), table) for c in y_spec.split(",") if c.strip()]
    err_spec = pspec.err or data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), table) for c in err_spec.split(",") if c.strip()] if err_spec else []

    explicit_ylabel = (pspec.extra.get("ylabel") or pspec.extra.get("y_label") or "").strip()
    explicit_xlabel = (pspec.extra.get("xlabel") or pspec.extra.get("x_label") or "").strip()
    title_raw = pspec.title or (
        f"{_format_sci_label(explicit_ylabel or pspec.unit or y_spec)} by {_format_sci_label(explicit_xlabel or x_col)}"
        if (explicit_ylabel or pspec.unit or y_spec)
        else placed_panel.title
    )
    y_axis_label = _format_sci_label(explicit_ylabel or pspec.unit or data_spec.unit or (y_cols[0] if y_cols else ""))
    x_axis_label = _format_sci_label(explicit_xlabel) if explicit_xlabel else (
        _format_sci_label(x_col).capitalize() if x_col.islower() else _format_sci_label(x_col)
    )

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
                if ev_raw is not None and abs(ev_raw) > 0:
                    ev = abs(ev_raw)
                    expected_err_bars += 1
            all_vals.append(fv)
            all_hi.append(fv + abs(ev))
            all_lo.append(fv - abs(ev))

    if not all_vals:
        all_lo, all_hi = [0.0], [1.0]
    lo_bound, hi_bound = min(all_lo), max(all_hi)
    if chart == "bar" and lo_bound < 0:
        # Leave ~16% bottom headroom so negative bar value labels sit cleanly above the X-axis
        lo_bound -= max(0.16 * max(abs(lo_bound), hi_bound - lo_bound), 0.25)
    y_min, y_max, ticks = _nice_axis_bounds(lo_bound, hi_bound, include_zero=(chart == "bar"))
    y_span = (y_max - y_min) or 1.0

    # Inner geometry inside r — size left margin dynamically from actual Y-tick label width,
    # pre-wrap data legend rows before plot_y1, and rotate crowded X-tick labels cleanly.
    tick_font = 6.2
    max_ytick_w = max((measure_text_pt(_format_num(tv), tick_font) for tv in ticks), default=10.0)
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
        # First pass to count wrapped rows so single-row legends keep exact legacy geometry
        cur_x0 = plot_x1
        max_leg_x = r.x2 - 8.0
        rows_cnt = 0
        if leg_title:
            cur_x0 += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for cat in categories:
            if chart == "line" and len(y_cols) == 1 and explicit_ylabel:
                disp_cat0 = _format_sci_label(explicit_ylabel)
            else:
                disp_cat0 = _format_sci_label(cat) if (chart != "bar" or len(y_cols) > 1) else cat
            item_w0 = 10.0 + measure_text_pt(disp_cat0, leg_font) + 11.0
            if cur_x0 > plot_x1 + 1.0 and cur_x0 + item_w0 > max_leg_x:
                cur_x0 = plot_x1
                rows_cnt += 1
            cur_x0 += item_w0
        n_leg_rows = rows_cnt + 1
    leg_top_y = (r.y + 20.0) if (n_leg_rows > 1) else (r.y + 22.0)
    leg_row_h = 8.5 if (n_leg_rows > 1) else 9.5
    if categories:
        cur_x = plot_x1
        max_leg_x = r.x2 - 8.0
        row_idx = 0
        if leg_title:
            cur_x += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        for c_idx, cat in enumerate(categories):
            col_hex = cmap[cat]
            if chart == "line" and len(y_cols) == 1 and explicit_ylabel:
                disp_cat = _format_sci_label(explicit_ylabel)
            else:
                disp_cat = _format_sci_label(cat) if (chart != "bar" or len(y_cols) > 1) else cat
            item_w = 10.0 + measure_text_pt(disp_cat, leg_font) + 11.0
            if cur_x > plot_x1 + 1.0 and cur_x + item_w > max_leg_x:
                cur_x = plot_x1
                row_idx += 1
            leg_placements.append((c_idx, cat, disp_cat, col_hex, cur_x, leg_top_y + row_idx * leg_row_h))
            cur_x += item_w
    if not categories:
        legend_h = 0.0
        pad_top = 24.0
    elif n_leg_rows == 1:
        legend_h = 16.0
        pad_top = 40.0
    else:
        legend_h = 13.0 + (n_leg_rows - 1) * leg_row_h
        pad_top = 20.0 + legend_h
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
        return plot_y2 - ((v - y_min) / y_span) * plot_h

    zero_val = min(max(y_min, 0.0), y_max)
    zero_y_pt = y_to_pt(zero_val)

    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="{_esc(chart)}" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" '
        f'data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="{_esc(",".join(err_cols))}" '
        f'data-y-min="{_f_exact(y_min)}" data-y-max="{_f_exact(y_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-zero-y="{_f(zero_y_pt)}" '
        f'data-expected-marks="{expected_marks}" data-expected-err-bars="{expected_err_bars}" '
        f'data-expected-legend="{len(categories)}">',
        f'      <rect id="box-panel-{_esc(letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" rx="4.00" ry="4.00" '
        f'fill="#FFFFFF" stroke="none"/>',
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

    # Y ticks (clean gridless CNS styling)
    for t_idx, tv in enumerate(ticks):
        ty = y_to_pt(tv)
        if ty < plot_y1 - 0.5 or ty > plot_y2 + 0.5:
            continue
        out.append(
            f'      <line id="tick-y-{_esc(letter)}-{t_idx}" x1="{_f(plot_x1 - 3.0)}" y1="{_f(ty)}" '
            f'x2="{_f(plot_x1)}" y2="{_f(ty)}" stroke="#334155" stroke-width="0.70"/>'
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
        f'x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>'
    )
    out.append(
        f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" '
        f'x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>'
    )
    if y_min < 0.0 < y_max:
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

    # Data marks
    n_rows = len(table.rows)
    if chart == "bar" and n_rows > 0:
        n_series = max(1, len(y_cols))
        slot_w = plot_w / n_rows
        group_w = slot_w * 0.62
        bar_w = min(42.0, group_w / n_series)
        zero_y = y_to_pt(min(max(y_min, 0.0), y_max))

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
                if fv is None:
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
                err_attr = f' data-err="{_f_exact(ev)}"' if ev is not None else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark bar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_exact(fv)}"{err_attr} '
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
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_exact(ev)}" '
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
            pad_in = plot_w * 0.06
            use_log_x = (x_min_v > 0.0 and (x_max_v / x_min_v) >= 100.0)
            if use_log_x:
                lx_min = math.log10(x_min_v)
                lx_span = (math.log10(x_max_v) - lx_min) or 1.0

                def x_to_pt(idx_r: int) -> float:
                    xv = x_nums[idx_r]
                    assert xv is not None
                    return plot_x1 + pad_in + ((math.log10(xv) - lx_min) / lx_span) * (plot_w - 2.0 * pad_in)
            else:
                x_span = (x_max_v - x_min_v) or 1.0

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
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_exact(ev)}" '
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
                    f'data-value="{_f_exact(fv)}" cx="{_f(px)}" cy="{_f(py)}" r="2.20" '
                    f'fill="{_esc(stroke_hex)}" stroke="none"/>'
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
        extra_svgs[pp.spec.id] = bp.svg_fragment
        bound.append(bp)

    return extra_svgs, bound, errors


def build_data_content_map_entries(
    bound_panels: list[BoundPanel],
    *,
    version: str = "v1",
    export_checks: Optional[dict[str, dict[str, Optional[bool]]]] = None,
) -> list[dict[str, Any]]:
    """Build lossless per-mark data_mark and error_bar provenance entries for content_map.json."""
    entries: list[dict[str, Any]] = []
    ec_map = export_checks or {}
    for bp in bound_panels:
        letter = bp.panel.letter
        chart = (bp.panel.spec.chart or "bar").lower()
        x_col = _resolve_col_selector(
            bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""),
            bp.table,
        )
        y_cols = [
            _resolve_col_selector(c.strip(), bp.table)
            for c in (bp.panel.spec.y or bp.data_spec.value).split(",")
            if c.strip()
        ]
        err_spec = bp.panel.spec.err or bp.data_spec.err
        err_cols = [
            _resolve_col_selector(c.strip(), bp.table)
            for c in err_spec.split(",")
            if c.strip()
        ] if err_spec else []
        src_file = bp.data_spec.file or (bp.table.path.name if bp.table.path else "")
        sheet = bp.table.sheet_name or bp.data_spec.sheet or ""
        data_id = bp.data_spec.id or bp.table.data_id or "D"

        for r_i, row in enumerate(bp.table.rows):
            row_idx = str(row.get("_row_idx", str(r_i + 1)))
            k_val = row.get(x_col, "")
            for s_idx, yc in enumerate(y_cols):
                fv = _parse_float(row.get(yc, ""))
                if fv is None:
                    continue
                if chart == "bar" and len(y_cols) == 1:
                    mark_id = f"mark-{letter}-r{row_idx}"
                    cat_lbl = k_val
                else:
                    mark_id = f"mark-{letter}-s{s_idx}-r{row_idx}"
                    cat_lbl = yc
                loc = f"{src_file}" + (f"#{sheet}" if sheet else "") + f" r{row_idx} ({x_col}={k_val}, {yc}={row.get(yc, '')})"
                src_id = f"{data_id}:r{row_idx}"
                entries.append({
                    "id": mark_id,
                    "kind": "data_mark",
                    "panel": letter,
                    "label": f"{cat_lbl}: {k_val} = {_format_num(fv)}",
                    "source_id": src_id,
                    "source_file": src_file,
                    "sheet": sheet,
                    "key_col": x_col,
                    "key_value": k_val,
                    "value_col": yc,
                    "value": fv,
                    "locator": loc,
                    "version": version,
                    "export_check": ec_map.get(mark_id, ec_map.get(f"panel-{letter}", {})),
                })
                if s_idx < len(err_cols) and err_cols[s_idx]:
                    ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                    ev_f = abs(ev_raw) if ev_raw is not None else None
                    if ev_f is not None and ev_f > 0:
                        err_id = f"err-{mark_id}"
                        err_loc = f"{src_file}" + (f"#{sheet}" if sheet else "") + f" r{row_idx} ({x_col}={k_val}, {err_cols[s_idx]}={row.get(err_cols[s_idx], '')})"
                        entries.append({
                            "id": err_id,
                            "kind": "error_bar",
                            "panel": letter,
                            "label": f"{cat_lbl}: {k_val} +/- {_format_num(ev_f)}",
                            "source_id": src_id,
                            "source_file": src_file,
                            "sheet": sheet,
                            "key_col": x_col,
                            "key_value": k_val,
                            "err_col": err_cols[s_idx],
                            "value": ev_f,
                            "locator": err_loc,
                            "version": version,
                            "export_check": ec_map.get(err_id, ec_map.get(f"panel-{letter}", {})),
                        })
    return entries


# ---------------------------------------------------------------------------
# Derived-number arithmetic verification DT6 (non-statistical: diff/ratio/fold/pct_change)
# ---------------------------------------------------------------------------

def _extract_visible_svg_text_corpus(svg_text: str) -> str:
    """Extract concatenated visible text from all SVG <text> elements (skipping <defs>/<title>/<desc>)."""
    try:
        root = ET.fromstring(svg_text)
    except Exception:
        return ""
    from .svgin import extract_svg_element_text
    chunks: list[str] = []

    def _walk(el: ET.Element) -> None:
        tag = _local_tag(el.tag).lower()
        if tag in ("defs", "title", "desc", "metadata", "style", "script"):
            return
        if tag == "text":
            txt = extract_svg_element_text(el)
            if txt:
                chunks.append(txt)
            return
        for ch in el:
            _walk(ch)

    _walk(root)
    return " ".join(chunks)


def _strip_thousands_commas(text: str) -> str:
    prev = text
    while True:
        nxt = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", prev)
        if nxt == prev:
            return nxt
        prev = nxt


def _resolve_calc_operand_dec(ref: str, tables: dict[str, TableData], cited_text: str) -> tuple[Optional[Any], str]:
    from decimal import Decimal, InvalidOperation
    from .evidence import has_exact_numeric_token
    s = ref.strip(); mc = re.match(r"^([A-Za-z0-9]+):r(\d+)\.(.+)$", s)
    if mc:
        did, rno, cr = mc.group(1), mc.group(2), mc.group(3); tbl = tables.get(did)
        if tbl is None: return None, f"table {did!r} not loaded"
        row = next((r for r in tbl.rows if r.get("_row_idx") == rno), None)
        if row is None: return None, f"row r{rno} missing in {did}"
        cn, mci = cr, re.match(r"^c(\d+)$", cr)
        if cr not in row and mci and 0 <= int(mci.group(1)) - 1 < len(tbl.columns): cn = tbl.columns[int(mci.group(1)) - 1]
        rc = str(row.get(cn, "")).strip().replace(",", "").replace("−", "-").rstrip("%")
        try: return Decimal(rc), ""
        except (InvalidOperation, ValueError):
            fv = _parse_float(rc)
            return (Decimal(str(fv)), "") if fv is not None else (None, f"non-numeric cell {s}")
    ns = s.replace(",", "").replace("−", "-").rstrip("%")
    try: dv = Decimal(ns)
    except (InvalidOperation, ValueError): return None, f"cannot parse operand {s!r}"
    if has_exact_numeric_token(ns, cited_text) or (ns in ("0", "1", "100") and bool(re.search(rf"(?<!\d){re.escape(ns)}(?!\d)", _strip_thousands_commas(cited_text)))):
        return dv, ""
    return None, f"operand literal {s!r} not found in cited source text"


def _extract_svg_target_text(svg_text: str, target_id: str) -> Optional[str]:
    try: root = ET.fromstring(svg_text)
    except Exception: return None
    from .svgin import extract_svg_element_text
    cands = {target_id, f"node-{target_id}", f"rel-{target_id}", f"group-{target_id}"}
    return next((extract_svg_element_text(el) for el in root.iter() if el.attrib.get("id") in cands), None)


def verify_derived_values(ledger: Ledger, unit_map: dict[str, Any], tables: dict[str, TableData], *, svg_text: Optional[str] = None) -> tuple[dict[str, Any], set[str]]:
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
    from .evidence import has_exact_numeric_token
    vnums: set[str] = set()
    if not ledger.calcs:
        return ({"id": "DT6", "target": "derived numbers match source arithmetic", "method": "decimal_round_half_up_audit", "expected": "n/a", "observed": "no derived calc entries", "verdict": "not_run", "reason": "no derived values declared"}, vnums)
    iss, mvis, okc = [], [], 0
    vis = _strip_thousands_commas(_extract_visible_svg_text_corpus(svg_text)) if svg_text is not None else ""
    for c in ledger.calcs:
        ct = " ".join(getattr(unit_map[sid], "text", "") for sid in c.sources if sid in unit_map)
        ad, ae = _resolve_calc_operand_dec(c.a, tables, ct); bd, be = _resolve_calc_operand_dec(c.b, tables, ct)
        if ad is None or bd is None or not (ad.is_finite() and bd.is_finite()): iss.append(f"{c.id}: {ae or be or 'non-finite operand'}"); continue
        if c.op == "diff" and c.unit.strip() in ("%", "pct") and c.a.strip().endswith("%") and c.b.strip().endswith("%"):
            iss.append(f"{c.id}: diff on '%' is ambiguous; use op=pp or op=pct_change"); continue
        if c.op in ("diff", "pp"): comp = ad - bd
        elif c.op in ("ratio", "fold", "pct_change", "pct_decrease"):
            if abs(bd) < Decimal("1e-12"): iss.append(f"{c.id}: division by zero ({c.op})"); continue
            comp = (ad / bd) if c.op in ("ratio", "fold") else ((((ad - bd) if c.op == "pct_change" else (bd - ad)) / bd) * Decimal("100"))
        else: iss.append(f"{c.id}: unsupported op {c.op}"); continue
        rvs = (getattr(c, "raw_value", "") or str(c.value)).strip().replace(",", "").replace("−", "-")
        try: cd = Decimal(rvs)
        except (InvalidOperation, ValueError): cd = Decimal(str(c.value))
        if not cd.is_finite(): iss.append(f"{c.id}: non-finite claimed value"); continue
        pl = getattr(c, "places", None)
        if pl is None: pl = max(0, -cd.as_tuple().exponent) if isinstance(cd.as_tuple().exponent, int) else 0
        qu = Decimal("1") if pl <= 0 else Decimal("10") ** (-pl)
        try: qc = comp.quantize(qu, rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError):
            iss.append(f"{c.id}: quantize overflow for {comp} at places={pl}"); continue
        dd = abs(qc - cd)
        if not ((dd == 0) or (pl >= 1 and dd <= qu and (c.op not in ("diff", "pp") or comp != qc))):
            iss.append(f"{c.id}: claimed={cd} != computed={qc} ({c.op} {ad}, {bd})"); continue
        okc += 1
        cands = {rvs, str(cd), str(qc), _format_num(float(cd)), f"{float(cd):g}"}
        cands.update(re.sub(r"([eE][+-])0+(\d)", r"\1\2", cv) for cv in list(cands))
        if pl == 0 and cd == int(cd): cands.add(str(int(cd)))
        vnums.update(s for s in cands if s)
        if svg_text is not None:
            tid = (getattr(c, "target", "") or "").strip()
            if tid:
                tt = _extract_svg_target_text(svg_text, tid)
                if tt is None or not any(has_exact_numeric_token(sv, tt) for sv in cands): iss.append(f"{c.id}: target #{tid} missing exact value {cd}")
            elif not any(has_exact_numeric_token(sv, vis) for sv in cands): mvis.append(f"{c.id}={cd}")
    vd = "fail" if iss else ("warn" if mvis else "pass")
    ob = "; ".join(iss[:4]) if iss else (f"{okc}/{len(ledger.calcs)} Decimal verified; not visible in SVG <text>: {', '.join(mvis[:4])}" if mvis else f"{okc}/{len(ledger.calcs)} Decimal ROUND_HALF_UP verified" + (" & visible in SVG" if svg_text is not None else ""))
    return ({"id": "DT6", "target": "derived numbers match exact Decimal arithmetic & visible SVG tokens", "method": "decimal_round_half_up_svg_audit" if svg_text is not None else "decimal_round_half_up_audit", "expected": f"{len(ledger.calcs)}/{len(ledger.calcs)} verified" + (" & visible in SVG" if svg_text is not None else ""), "observed": ob, "verdict": vd}, vnums)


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
            zv = min(max(y_min, 0.0), y_max)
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


_UNIT_PAREN_RE = re.compile(
    r"\(\s*(?:%|pct|mv|ma|nm|um|µm|μm|mm|cm|ev|mev|kev|k|c|°c|s|ms|min|h|hr|mg|ug|µg|ng|g|kg|mol|mmol|m|mm|um|nm|l|ml|pa|kpa|mpa|bar|atm|w|mw|v|a|hz|khz|mhz|rpm|wt|wt%|vol|vol%|at%|au|a\.u\.|deg|kda|da)\s*\)\s*$",
    re.IGNORECASE,
)


def _col_qualifiers(col_name: str) -> set[str]:
    """Extract lowercase discriminating qualifiers from a column header (generic across English/Chinese/camelCase)."""
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", col_name or "")
    s_stripped = _UNIT_PAREN_RE.sub("", s).strip()
    if s_stripped != s:
        # Only drop a trailing unit (...) when non-generic qualifiers still remain outside parentheses
        rem_toks = [
            t for t in re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]{1,4}", s_stripped.lower())
            if t not in _COL_GENERIC_TOKS and not t.isdigit() and (len(t) >= 2 or ("\u4e00" <= t[0] <= "\u9fff"))
        ]
        if rem_toks:
            s = s_stripped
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

    # 1. Check if another error column in the table shares strictly stronger qualifiers with y_col (exact > Jaccard > overlap)
    def _qual_score(ct: set[str]) -> tuple[int, float, int]:
        ov = len(y_toks & ct)
        union = len(y_toks | ct)
        exact = 1 if (y_toks and ct == y_toks) else 0
        jacc = (ov / union) if union else 0.0
        return (exact, jacc, ov)

    ov_self = len(y_toks & e_toks)
    sc_self = _qual_score(e_toks)
    best_alt_err = ""
    best_alt_sc = sc_self
    for cand in err_like_cols:
        if cand == err_col:
            continue
        sc_c = _qual_score(_col_qualifiers(cand))
        if sc_c > best_alt_sc and sc_c[2] > 0:
            best_alt_sc = sc_c
            best_alt_err = cand
    if best_alt_err and best_alt_sc > sc_self:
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


_ERR_KW_RE = re.compile(r"\b(?:sd|s\.d\.|se|sem|s\.e\.(?:m\.)?|err(?:or)?|std(?:\s*dev)?|uncertainty)\b|标准差|误差", re.IGNORECASE)
_NUM_SCI_PAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_NUM_MAG_PAT = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_ERR_PAR_PRE = (
    r"[(（]\s*(?:(?:err(?:or)?|sd|s\.d\.|se|sem|s\.e\.(?:m\.)?|std(?:\s*dev)?|uncertainty|标准差|误差)"
    r"(?:\s*(?:[=:：]\s*(?:(?:±|\+/-|\+-)\s*)?|(?:±|\+/-|\+-)\s*)|\s+)|(?:±|\+/-|\+-)\s*)"
)
_PM_OPT_PAT = rf"(?:\s*%)?(?:\s*(?:(?:±|\+/-|\+-)\s*({_NUM_MAG_PAT})(?:\s*%)?|{_ERR_PAR_PRE}({_NUM_MAG_PAT})(?:\s*%)?\s*[)）]))?"
_EQ_SEL_EXCL_RE = re.compile(
    r"\b(?:x|y|t|n|p|k|m|r|v|e|i|c|ph|temp(?:erature)?|time|potential|voltage|current|freq(?:uency)?|conc(?:entration)?|dose|dosage|day|hour|cycle|wavelength|age|series|sheet|sample|id|col|row|panel|fig)\b(?:\s*[(（][^()（）]{1,18}[)）])?\s*$",
    re.IGNORECASE,
)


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
            g1, g2a, g2b, g3, g4a, g4b = m_p.groups()
            o_v = _parse_float(g1)
            o_e = _parse_float(g2a or g2b) if (g2a or g2b) else None
            n_v = _parse_float(g3)
            n_e = _parse_float(g4a or g4b) if (g4a or g4b) else None
        else:
            m_a = re.search(rf"({_NUM_SCI_PAT}){_PM_OPT_PAT}\s*(?:->|→|=>)\s*({_NUM_SCI_PAT}){_PM_OPT_PAT}", seg, flags=re.IGNORECASE)
            if m_a:
                op_start = m_a.start()
                g1, g2a, g2b, g3, g4a, g4b = m_a.groups()
                o_v = _parse_float(g1)
                o_e = _parse_float(g2a or g2b) if (g2a or g2b) else None
                n_v = _parse_float(g3)
                n_e = _parse_float(g4a or g4b) if (g4a or g4b) else None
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
                    and not _EQ_SEL_EXCL_RE.search(seg[: m.start()])
                ]
            if v_ms:
                op_start = v_ms[-1].start()
                n_v = _parse_float(v_ms[-1].group(1))
                ge = v_ms[-1].group(2) or v_ms[-1].group(3)
                n_e = _parse_float(ge) if ge else None
        # Only classify as SD-only when the error keyword sits in the edit subject before the operator (outside nested parens/brackets)
        subj_clean = seg[:op_start] if op_start is not None else seg
        while True:
            nxt_s = re.sub(r"\([^()]*\)|（[^（）]*）|\[[^\[\]]*\]", " ", subj_clean)
            if nxt_s == subj_clean:
                break
            subj_clean = nxt_s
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

    def _in_brackets(s: str) -> bool:
        d1 = d2 = d3 = 0
        for ch in s:
            if ch == "(": d1 += 1
            elif ch == ")": d1 = max(0, d1 - 1)
            elif ch == "（": d2 += 1
            elif ch == "）": d2 = max(0, d2 - 1)
            elif ch == "[": d3 += 1
            elif ch == "]": d3 = max(0, d3 - 1)
        return (d1 | d2 | d3) > 0

    def _split_top(seg: str, pat: re.Pattern[str], need_num_cue: bool = False) -> list[str]:
        out_segs: list[str] = []
        cur = seg
        while True:
            hit = None
            for m in pat.finditer(cur):
                lhs, rhs = cur[: m.start()], cur[m.end() :]
                if _in_brackets(lhs):
                    continue
                if need_num_cue and not (re.search(r"\d", lhs) and change_cue_re.search(rhs)):
                    continue
                hit = m
                break
            if hit is None:
                if cur.strip():
                    out_segs.append(cur.strip())
                break
            if cur[: hit.start()].strip():
                out_segs.append(cur[: hit.start()].strip())
            cur = cur[hit.end() :]
        return out_segs

    _comma_re = re.compile(r"[,，]\s*")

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
        for a_seg in _split_top(part, and_split_re):
            if a_seg and a_seg.strip():
                sub_segs.extend(_split_top(a_seg.strip(), _comma_re, need_num_cue=True))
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

    er_nk = er_str
    for ks, ke in keep_spans:
        er_nk = er_nk[:ks] + " " * (ke - ks) + er_nk[ke:]
    er_col = (_match_col_in_text(edit_specs[0]["text"]) if edit_specs else None) or _match_col_in_text(er_nk) or _match_col_in_text(er_str) or (y_cols0[0] if y_cols0 else None)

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
            val_matches = [
                m for m in re.finditer(rf"(?<![=<>!])=\s*{_NUM_VAL}", er_str, flags=re.IGNORECASE)
                if not any(ks <= m.start() and m.end() <= ke for ks, ke in keep_spans)
                and not _EQ_SEL_EXCL_RE.search(er_str[: m.start()])
                and not re.search(rf"(?:{_ERR_KW_RE.pattern})\s*$", er_str[: m.start()], flags=re.IGNORECASE)
            ]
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

    geo_vals = extract_geometry_values(svg_text)
    err_endpoints = extract_error_bar_endpoints(svg_text)

    n_panels = len(bound_panels)
    n_marks_total = 0
    n_err_checked_total = 0
    n_cats_total = 0
    n_colors_total = 0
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
        n_marks_total += len(mark_els)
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
        n_cats_total += len(used_cats)

        # DT3: Distinct colors across categories
        color_list = [used_colors_by_cat[c] for c in used_cats if c in used_colors_by_cat]
        n_colors_total += len(set(color_list))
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
                    ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                    ev_f = abs(ev_raw) if ev_raw is not None else None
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
            n_err_checked_total += expected_err_n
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
        "observed": f"{n_panels} panel(s) legend matches used marks" if not dt1_issues else "; ".join(dt1_issues),
        "verdict": "pass" if not dt1_issues else "fail",
    })
    checks.append({
        "id": "DT2",
        "target": "categories equal data",
        "method": "svg_marks_vs_table",
        "expected": "exact match",
        "observed": f"{n_cats_total} categories match source table across {n_panels} panel(s)" if not dt2_issues else "; ".join(dt2_issues),
        "verdict": "pass" if not dt2_issues else "fail",
    })
    checks.append({
        "id": "DT3",
        "target": "distinct category colors",
        "method": "svg_fill_uniqueness",
        "expected": "all unique",
        "observed": f"{n_colors_total} distinct category colors across {n_panels} panel(s)" if not dt3_issues else "; ".join(dt3_issues),
        "verdict": "pass" if not dt3_issues else "fail",
    })
    checks.append({
        "id": "DT4",
        "target": "plotted marks, paired error columns & error-bar endpoints equal table cells",
        "method": "svg_geometry_readback",
        "expected": "all marks, paired error columns, and error-bar endpoints match table",
        "observed": f"{n_marks_total} marks, {n_err_checked_total} error bars match source table" if not dt4_issues else "; ".join(dt4_issues),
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

        y_min = _parse_float(pel.attrib.get("data-y-min", ""))
        y_max = _parse_float(pel.attrib.get("data-y-max", ""))
        tol = max(0.025, 0.015 * (((y_max - y_min) if (y_min is not None and y_max is not None) else 1.0) or 1.0))

        # Verify rendered mark geometry & error-bar endpoints against mark attributes
        for me in marks:
            k = me.attrib.get("data-key", "")
            c = me.attrib.get("data-col", "")
            dv = _parse_float(me.attrib.get("data-value", ""))
            de_raw = _parse_float(me.attrib.get("data-err", ""))
            de = abs(de_raw) if de_raw is not None else None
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
                        te_raw = _parse_float(rw.get(err_cols[si], ""))
                        te = abs(te_raw) if te_raw is not None else None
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
    panel_letter: Optional[str] = None,
    row_key: Optional[str] = None,
    col_name: Optional[str] = None,
    new_value: Optional[float] = None,
    new_error: Optional[float] = None,
    edits: Optional[list[dict[str, Any]]] = None,
    error_reason: str = "",
    include_layout: bool = False,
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
        old_err = _parse_float(target_bp.table.rows[target_row_idx].get(use_err_col, "")) if use_err_col else None
        use_new_err = abs(float(e_ne)) if (e_ne is not None and use_err_col) else None
        cell_k = (target_row_idx, use_col)
        prev_rt = targets_by_cell.get(cell_k)
        if prev_rt is not None:
            if e_nv is not None:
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
        elif e_ne is not None and use_err_col:
            use_new = old_val
        else:
            use_new = round(old_val * 1.15 + 0.25, 2)

        mut_table.rows[target_row_idx][use_col] = str(use_new)
        if use_new_err is not None and use_err_col:
            mut_table.rows[target_row_idx][use_err_col] = str(use_new_err)
        rt_entry = {
            "row_idx": target_row_idx,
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
    geo_before = extract_geometry_values(svg_before, panel_letter=None)
    err_before = extract_error_bar_endpoints(svg_before, panel_letter=None)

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
    geo_after = extract_geometry_values(svg_after, panel_letter=None)
    err_after = extract_error_bar_endpoints(svg_after, panel_letter=None)

    mut_bp = next((b for b in mut_bound if b.panel.letter == target_bp.panel.letter), mut_bound[0])
    panel_tols: dict[str, float] = {}
    for b_p in base_bound:
        m_p = next((mb for mb in mut_bound if mb.panel.letter == b_p.panel.letter), b_p)
        sp_p = max(abs(b_p.y_max - b_p.y_min), abs(m_p.y_max - m_p.y_min), 1.0)
        panel_tols[b_p.panel.letter] = max(0.03, 0.005 * sp_p)
    drift_tol = panel_tols.get(target_bp.panel.letter, max(0.03, 0.005 * max(abs(target_bp.y_max - target_bp.y_min), abs(mut_bp.y_max - mut_bp.y_min), 1.0)))
    problems: list[str] = []
    target_keys: set[tuple[str, str, str]] = set()

    for rt in resolved_targets:
        use_key = rt["row_key"]
        use_col = rt["column"]
        use_err_col = rt["error_column"]
        old_val = rt["before_value"]
        use_new = rt["after_value"]
        target_k = (target_bp.panel.letter, use_key, use_col)
        target_keys.add(target_k)
        v_before = geo_before.get(target_k)
        v_after = geo_after.get(target_k)
        rt["v_before"] = v_before
        rt["v_after"] = v_after
        tol = max(drift_tol, 0.015 * abs(use_new - old_val))
        if v_after is None or abs(v_after - use_new) > tol:
            problems.append(f"target {target_k} geom={v_after} != expected {use_new}")
        val_delta = abs(use_new - old_val)
        if val_delta > 1e-9:
            move_eps = min(1e-3, 0.1 * val_delta)
            if v_before is not None and v_after is not None and abs(v_after - v_before) < move_eps:
                problems.append(f"target {target_k} did not move ({v_before} -> {v_after})")
        elif rt["err_mutated"]:
            ep_b = err_before.get(target_k)
            ep_a = err_after.get(target_k)
            b_err = rt.get("before_error")
            a_err = rt.get("after_error")
            err_delta = abs(float(a_err) - float(b_err)) if (b_err is not None and a_err is not None) else 0.0
            err_eps = min(1e-3, 0.1 * err_delta) if err_delta > 1e-12 else 1e-3
            if ep_b is not None and ep_a is not None and err_delta > 1e-12 and abs(ep_a[0] - ep_b[0]) < err_eps and abs(ep_a[1] - ep_b[1]) < err_eps:
                problems.append(f"target error bar {target_k} did not move ({ep_b} -> {ep_a})")

        if use_err_col:
            ev_raw = _parse_float(mut_table.rows[rt["row_idx"]].get(use_err_col, ""))
            ev_target = abs(ev_raw) if ev_raw is not None else None
            if ev_target is not None and ev_target > 0:
                ep_after = err_after.get(target_k)
                exp_hi = min(mut_bp.y_max, use_new + ev_target)
                exp_lo = max(mut_bp.y_min, use_new - ev_target)
                if ep_after is None or abs(ep_after[0] - exp_hi) > tol or abs(ep_after[1] - exp_lo) > tol:
                    problems.append(f"target error-bar endpoints={ep_after} != expected=({exp_lo:.3f},{exp_hi:.3f})")

    unchanged_count = 0
    for k, orig_v in geo_before.items():
        if k in target_keys:
            continue
        k_tol = panel_tols.get(k[0], drift_tol)
        new_v = geo_after.get(k)
        if new_v is None or abs(new_v - orig_v) > k_tol:
            problems.append(f"non-target {k} drifted ({orig_v:.3f} -> {new_v})")
        else:
            unchanged_count += 1
        if k in err_before:
            ep0 = err_before[k]
            ep1 = err_after.get(k)
            if ep1 is None or abs(ep1[0] - ep0[0]) > k_tol or abs(ep1[1] - ep0[1]) > k_tol:
                problems.append(f"non-target error-bar {k} drifted ({ep0} -> {ep1})")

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
        f"{rt['row_key']}.{rt['column']} geom {rt['v_before']:.2f}->{rt['v_after']:.2f}"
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
    res_dt5: dict[str, Any] = {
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
    if include_layout:
        res_dt5["_layout_after"] = layout_base
        res_dt5["_bound_panels_after"] = mut_bound
    return res_dt5

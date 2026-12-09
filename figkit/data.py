"""Data-bound color mapping, chart panels, DT1-DT6 geometry/arithmetic checks."""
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
from .layout import FigureLayout, PlacedPanel, Rect, attach_fill_legend, layout_figure, measure_text_pt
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
    col_letters: dict[str, str] = field(default_factory=dict)
    cell_refs: list[dict[str, str]] = field(default_factory=list)


@dataclass
class XlsxBlock:
    sheet: str
    block_id: str
    title: str
    col_start: int
    col_end: int
    header_row: int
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
    x_min: Optional[float] = None
    x_max: Optional[float] = None
    y_scale: str = "linear"
    x_scale: str = "linear"
    x_ticks: list[float] = field(default_factory=list)
    hlines_meta: list[tuple[float, str]] = field(default_factory=list)
    vlines_meta: list[tuple[float, str]] = field(default_factory=list)
    ols_meta: Optional[dict[str, float]] = None
    sig_meta: list[tuple[str, str, str]] = field(default_factory=list)
    hide_legend: bool = False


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
            # Clean IEEE jitter in decimals AND scientific notation (e.g. 1.0000000000000001E-5 -> 1e-05)
            if (("e" not in cleaned.lower()) or ("e" in s.lower())) and len(cleaned) < len(s):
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
        if isinstance(obj, dict):
            for k_arr in ("rows", "data", "records", "items"):
                if isinstance(obj.get(k_arr), list):
                    obj = obj[k_arr]
                    break
            else:
                if isinstance(obj.get("columns"), list) and isinstance(obj.get("values"), list):
                    cnames = [str(c).strip() for c in obj["columns"]]
                    obj = [{cnames[i]: (r[i] if i < len(r) else "") for i in range(len(cnames))} for r in obj["values"] if isinstance(r, list)]
                elif obj and all(isinstance(v, list) for v in obj.values()):
                    ks_d = list(obj.keys())
                    n_d = max((len(obj[k]) for k in ks_d), default=0)
                    obj = [{k: (obj[k][i] if i < len(obj[k]) else "") for k in ks_d} for i in range(n_d)]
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


def _nice_axis_bounds(lo_val: float, hi_val: float, include_zero: bool = True, pad_hi: float = 0.16) -> tuple[float, float, list[float]]:
    if include_zero:
        lo_val = min(0.0, lo_val)
        hi_val = max(0.0, hi_val)
    span = hi_val - lo_val
    if span <= 1e-9:
        span = abs(hi_val) if abs(hi_val) > 1e-9 else 1.0
        hi_val = lo_val + span
    hi_padded = hi_val + span * pad_hi if hi_val >= 0 else hi_val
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
    if abs(v) < 1.0:
        return f"{v:.3g}"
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


def _nice_log_axis_bounds(lo_val: float, hi_val: float) -> tuple[float, float, list[float]]:
    lo = max(lo_val, 1e-12); hi = max(hi_val, lo * 1.5)
    e0, e1 = math.floor(math.log10(lo)), math.ceil(math.log10(hi))
    if e1 <= e0: e1 = e0 + 1
    exps = list(range(e0, e1 + 1))
    if len(exps) > 7:
        step = max(2, math.ceil((e1 - e0) / 6.0))
        while (e1 - e0) % step != 0:
            e1 += 1
        exps = list(range(e0, e1 + 1, step))
    return 10.0 ** e0, 10.0 ** e1, [10.0 ** e for e in exps]

def _series_bar_dp(vals: list[float]) -> Optional[int]:
    nz = [v for v in vals if abs(v) >= 1e-12]
    if not nz or any(abs(v) < 0.1 or abs(v) >= 100.0 for v in nz):
        return None
    dps = [0 if abs(v - round(v)) < 1e-6 else (1 if abs(v * 10 - round(v * 10)) < 1e-5 else 2) for v in nz]
    mx = max(dps, default=0)
    return mx if mx > 0 else None

def _format_bar_val(v: float, dp: Optional[int] = None) -> str:
    if dp is not None and abs(v) >= 1e-12:
        s = f"{v:.{dp}f}"
        return ("−" + s[1:]) if s.startswith("-") else s
    return _format_tick_val(v, False)


def _format_tick_val(v: float, is_log: bool = False) -> str:
    if is_log and v > 0:
        lg = math.log10(v); ex = int(round(lg))
        if abs(lg - ex) < 1e-5: return f"10^{{{ex}}}"
    s = _format_num(v)
    return ("−" + s[1:]) if s.startswith("-") else s


def _parse_ref_lines(spec: str) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    for raw in re.split(r"[;,]", spec or ""):
        p = raw.strip()
        if not p: continue
        vs, lbl = p.split(":", 1) if ":" in p else (p, "")
        fv = _parse_float(vs.strip())
        if fv is not None: out.append((fv, lbl.strip()))
    return out


def _parse_sig_specs(spec: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for raw in re.split(r"[;,]", spec or ""):
        ps = [p.strip() for p in raw.strip().split(":")]
        if len(ps) >= 3 and ps[0] and ps[1] and ps[2]: out.append((ps[0], ps[1], ":".join(ps[2:])))
    return out


def _linear_ols(xs: list[float], ys: list[float]) -> Optional[dict[str, float]]:
    n = min(len(xs), len(ys))
    if n < 2: return None
    mx, my = sum(xs[:n]) / n, sum(ys[:n]) / n
    sxx = sum((x - mx) ** 2 for x in xs[:n])
    if sxx <= 1e-15: return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs[:n], ys[:n]))
    syy = sum((y - my) ** 2 for y in ys[:n])
    m = sxy / sxx
    return {"slope": m, "intercept": my - m * mx, "r2": max(0.0, min(1.0, ((sxy * sxy) / (sxx * syy)) if syy > 1e-15 else 1.0))}


def _clip_line_to_box(m: float, b: float, x0: float, x1: float, y0: float, y1: float) -> Optional[tuple[float, float, float, float]]:
    if x1 <= x0 or y1 <= y0: return None
    pts = [(xv, min(y1, max(y0, m * xv + b))) for xv in (x0, x1) if y0 - 1e-9 <= m * xv + b <= y1 + 1e-9]
    if abs(m) > 1e-12:
        pts += [(min(x1, max(x0, (yv - b) / m)), yv) for yv in (y0, y1) if x0 - 1e-9 <= (yv - b) / m <= x1 + 1e-9]
    u: list[tuple[float, float]] = []
    for p in pts:
        if not any(abs(p[0] - q[0]) < 1e-7 and abs(p[1] - q[1]) < 1e-7 for q in u): u.append(p)
    if len(u) < 2: return None
    u.sort()
    return u[0][0], u[0][1], u[-1][0], u[-1][1]


def _quantile(vals: list[float], q: float) -> float:
    sv = sorted(vals)
    if not sv: return 0.0
    pos = max(0.0, min(1.0, q)) * (len(sv) - 1)
    lo = int(math.floor(pos)); hi = min(len(sv) - 1, lo + 1)
    return sv[lo] + (sv[hi] - sv[lo]) * (pos - lo)


def _marker_svg(eid: str, cls: str, attrs: str, px: float, py: float, sh: int, fill: str, sz: float = 2.35, ind: str = "      ") -> str:
    sh %= 4
    ca = f' class="{_esc(cls)}"' if cls else ""
    ea = f" {attrs}" if attrs else ""
    if sh == 1:
        d = sz * 1.80
        return f'{ind}<rect id="{_esc(eid)}"{ca}{ea} x="{_f(px - d * 0.5)}" y="{_f(py - d * 0.5)}" width="{_f(d)}" height="{_f(d)}" fill="{_esc(fill)}" stroke="none"/>'
    if sh == 2:
        r = sz * 1.18
        return f'{ind}<polygon id="{_esc(eid)}"{ca}{ea} points="{_f(px)},{_f(py - r)} {_f(px + r)},{_f(py)} {_f(px)},{_f(py + r)} {_f(px - r)},{_f(py)}" fill="{_esc(fill)}" stroke="none"/>'
    if sh == 3:
        r = sz * 1.05
        return f'{ind}<polygon id="{_esc(eid)}"{ca}{ea} points="{_f(px)},{_f(py - r)} {_f(px + r * 1.08)},{_f(py + r)} {_f(px - r * 1.08)},{_f(py + r)}" fill="{_esc(fill)}" stroke="none"/>'
    return f'{ind}<circle id="{_esc(eid)}"{ca}{ea} cx="{_f(px)}" cy="{_f(py)}" r="{_f(sz)}" fill="{_esc(fill)}" stroke="none"/>'


def _mark_meta(lt: str, ridx: str, tid: str, kv: str, cat: str, yc: str, fv: float, ev: Optional[float] = None) -> str:
    ea = f' data-err="{_f_exact(ev)}"' if (ev is not None and ev > 0) else ""
    return f'data-panel="{_esc(lt)}" data-row="r{ridx}" data-source="{_esc(tid)}:r{ridx}" data-key="{_esc(kv)}" data-category="{_esc(cat)}" data-col="{_esc(yc)}" data-value="{_f_exact(fv)}"{ea}'


def _svg_cat_xtick(out: list[str], lt: str, idx: int, cx: float, py2: float, lbl: str, rot: bool, fs: str) -> None:
    out.append(f'      <line id="tick-x-{_esc(lt)}-{idx}" x1="{_f(cx)}" y1="{_f(py2)}" x2="{_f(cx)}" y2="{_f(py2 + 3.0)}" stroke="#334155" stroke-width="0.80"/>')
    if rot:
        rx, ry = cx + 1.5, py2 + 6.0
        out.append(f'      <g transform="rotate(-28 {_f(rx)} {_f(ry)})">' + _render_multiline_text(f"xtick-lbl-{lt}-{idx}", [lbl], rx, ry + 2.0, 7.0, fs, 5.6, "#1E293B", anchor="end", all_bold=True) + "</g>")
    else:
        out.append("      " + _render_multiline_text(f"xtick-lbl-{lt}-{idx}", [lbl], cx, py2 + 10.5, 8.0, fs, 6.4, "#1E293B", anchor="middle", all_bold=True))


def _svg_errbar(out: list[str], mid: str, lt: str, key: str, yc: str, ec: str, ev: float, c_pt: float, p1: float, p2: float, cap: float, stroke: str, horiz: bool = False, ridx: str = "") -> None:
    ra = f' data-row="r{ridx}"' if ridx else ""
    meta = f'class="error-bar" data-panel="{_esc(lt)}"{ra} data-key="{_esc(key)}" data-col="{_esc(yc)}" data-err-col="{_esc(ec)}" data-err="{_f_exact(ev)}"'
    if horiz:
        out.append(f'      <line id="err-{_esc(mid)}" {meta} x1="{_f(p1)}" y1="{_f(c_pt)}" x2="{_f(p2)}" y2="{_f(c_pt)}" stroke="{_esc(stroke)}" stroke-width="0.90"/>')
        out.append(f'      <line id="errcap-l-{_esc(mid)}" x1="{_f(p1)}" y1="{_f(c_pt - cap)}" x2="{_f(p1)}" y2="{_f(c_pt + cap)}" stroke="{_esc(stroke)}" stroke-width="0.90"/>')
        out.append(f'      <line id="errcap-r-{_esc(mid)}" x1="{_f(p2)}" y1="{_f(c_pt - cap)}" x2="{_f(p2)}" y2="{_f(c_pt + cap)}" stroke="{_esc(stroke)}" stroke-width="0.90"/>')
    else:
        out.append(f'      <line id="err-{_esc(mid)}" {meta} x1="{_f(c_pt)}" y1="{_f(p1)}" x2="{_f(c_pt)}" y2="{_f(p2)}" stroke="{_esc(stroke)}" stroke-width="0.90"/>')
        out.append(f'      <line id="errcap-t-{_esc(mid)}" x1="{_f(c_pt - cap)}" y1="{_f(p1)}" x2="{_f(c_pt + cap)}" y2="{_f(p1)}" stroke="{_esc(stroke)}" stroke-width="0.90"/>')
        out.append(f'      <line id="errcap-b-{_esc(mid)}" x1="{_f(c_pt - cap)}" y1="{_f(p2)}" x2="{_f(c_pt + cap)}" y2="{_f(p2)}" stroke="{_esc(stroke)}" stroke-width="0.90"/>')


def _svg_minor_log_ticks(out: list[str], lt: str, axis: str, vmin: float, vmax: float, fixed_p: float, to_pt: Any) -> None:
    e0, e1 = int(round(math.log10(max(vmin, 1e-12)))), int(round(math.log10(max(vmax, 1e-11))))
    mi = 0
    for dec in range(e0, e1):
        for mult in range(2, 10):
            mv = mult * (10.0 ** dec)
            if vmin < mv < vmax:
                p = to_pt(mv)
                if axis == "y":
                    out.append(f'      <line id="mtick-y-{_esc(lt)}-{mi}" x1="{_f(fixed_p - 1.6)}" y1="{_f(p)}" x2="{_f(fixed_p)}" y2="{_f(p)}" stroke="#64748B" stroke-width="0.45"/>')
                else:
                    out.append(f'      <line id="mtick-x-{_esc(lt)}-{mi}" x1="{_f(p)}" y1="{_f(fixed_p)}" x2="{_f(p)}" y2="{_f(fixed_p + 1.6)}" stroke="#64748B" stroke-width="0.45"/>')
                mi += 1


def _render_ref_lines_svg(lt: str, hl: list[tuple[float, str]], vl: list[tuple[float, str]], x1: float, x2: float, y1: float, y2: float, yfn: Any, xfn: Any, yb: Any, xb: Any, fs: str) -> tuple[list[str], list[str]]:
    lns: list[str] = []; lbs: list[str] = []; uy: list[float] = []; ux: list[tuple[float, float, float]] = []
    for i, (v, lbl) in enumerate(hl):
        if not yfn or not yb or not (yb[0] - 1e-9 <= v <= yb[1] + 1e-9): continue
        py = yfn(v)
        lns.append(f'      <line id="hline-{_esc(lt)}-{i}" class="ref-line" data-value="{_f_exact(v)}" x1="{_f(x1)}" y1="{_f(py)}" x2="{_f(x2)}" y2="{_f(py)}" stroke="#64748B" stroke-width="0.80" stroke-dasharray="3.5,2.5"/>')
        if lbl:
            tw = measure_text_pt(lbl, 5.8) * 1.14 + 2.0; ly = py - 4.0 if py - 4.0 >= y1 + 6.0 else py + 8.5
            for prev in uy:
                if abs(ly - prev) < 9.0: ly = prev + (9.5 if py >= prev else -9.5)
            ly = max(y1 + 6.0, min(y2 - 3.0, ly)); uy.append(ly); bx = max(x1 + 2.0, x2 - tw - 4.5)
            lbs.append(f'      <rect id="hline-bg-{_esc(lt)}-{i}" x="{_f(bx - 2.2)}" y="{_f(ly - 6.8)}" width="{_f(tw + 4.4)}" height="9.00" rx="1.50" fill="#FFFFFF" fill-opacity="0.92" stroke="none"/>')
            lbs.append("      " + _render_multiline_text(f"hline-lbl-{lt}-{i}", [lbl], bx, ly, 7.0, fs, 5.8, "#334155", anchor="start"))
    for i, (v, lbl) in enumerate(vl):
        if not xfn or not xb or not (xb[0] - 1e-9 <= v <= xb[1] + 1e-9): continue
        px = xfn(v)
        lns.append(f'      <line id="vline-{_esc(lt)}-{i}" class="ref-line" data-value="{_f_exact(v)}" x1="{_f(px)}" y1="{_f(y1)}" x2="{_f(px)}" y2="{_f(y2)}" stroke="#64748B" stroke-width="0.80" stroke-dasharray="3.5,2.5"/>')
        if lbl:
            tw = measure_text_pt(lbl, 5.8) * 1.12 + 1.5; lx = min(x2 - tw - 3.0, max(x1 + 3.0, px + 3.0)); ly = y1 + 8.0
            while any(lx < ox2 + 2.0 and lx + tw > ox1 - 2.0 and abs(ly - oy) < 8.5 for ox1, ox2, oy in ux):
                ly += 9.5
            ux.append((lx, lx + tw, ly))
            lbs.append(f'      <rect id="vline-bg-{_esc(lt)}-{i}" x="{_f(lx - 2.0)}" y="{_f(ly - 6.8)}" width="{_f(tw + 4.0)}" height="9.00" rx="1.50" fill="#FFFFFF" fill-opacity="0.92" stroke="none"/>')
            lbs.append("      " + _render_multiline_text(f"vline-lbl-{lt}-{i}", [lbl], lx, ly, 7.0, fs, 5.8, "#334155", anchor="start"))
    return lns, lbs


def render_data_panel_svg(placed_panel: PlacedPanel, data_spec: DataSpec, table: TableData, font_family: str = "Arial", color_map: Optional[dict[str, str]] = None) -> BoundPanel:
    pspec, r, letter, fs = placed_panel.spec, placed_panel.rect, placed_panel.letter, _font_stack(font_family)
    chart = (pspec.chart or "bar").lower()
    if chart not in ("bar", "hbar", "line", "scatter", "box", "stacked_bar"): chart = "bar"
    x_col = _resolve_col_selector(pspec.x or data_spec.key or (table.columns[0] if table.columns else ""), table)
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    y_cols = [_resolve_col_selector(c.strip(), table) for c in y_spec.split(",") if c.strip()]
    err_spec = pspec.err or data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), table) for c in err_spec.split(",") if c.strip()] if err_spec else []
    cb_raw = (getattr(pspec, "color_by", "") or pspec.extra.get("color_by") or "").strip()
    cb_col = _resolve_col_selector(cb_raw, table) if cb_raw else ""
    sc_raw = (getattr(pspec, "scale", "") or pspec.extra.get("scale") or "").strip().lower()
    y_scale = "log" if (sc_raw in ("log", "logy", "log10", "loglog") and chart not in ("hbar", "stacked_bar")) else "linear"
    x_scale = "log" if (sc_raw in ("logx", "loglog") or (sc_raw in ("log", "log10") and chart == "hbar")) else "linear"
    fit_mode = (getattr(pspec, "fit", "") or pspec.extra.get("fit") or "").strip().lower()
    hlines = _parse_ref_lines(getattr(pspec, "hline", "") or pspec.extra.get("hline") or "")
    vlines = _parse_ref_lines(getattr(pspec, "vline", "") or pspec.extra.get("vline") or "")
    sig_specs = _parse_sig_specs(getattr(pspec, "sig", "") or pspec.extra.get("sig") or "")
    exp_yl = (getattr(pspec, "ylabel", "") or pspec.extra.get("ylabel") or pspec.extra.get("y_label") or "").strip()
    exp_xl = (getattr(pspec, "xlabel", "") or pspec.extra.get("xlabel") or pspec.extra.get("x_label") or "").strip()
    title_raw = pspec.title or (f"{_format_sci_label(exp_yl or pspec.unit or y_spec)} by {_format_sci_label(exp_xl or x_col)}" if (exp_yl or pspec.unit or y_spec) else placed_panel.title)
    if chart == "hbar":
        x_axis_label = _format_sci_label(exp_xl or pspec.unit or data_spec.unit or (y_cols[0] if y_cols else ""))
        y_axis_label = _format_sci_label(exp_yl) if exp_yl else (_format_sci_label(x_col).capitalize() if x_col.islower() else _format_sci_label(x_col))
    else:
        y_axis_label = _format_sci_label(exp_yl or pspec.unit or data_spec.unit or (y_cols[0] if y_cols else ""))
        x_axis_label = _format_sci_label(exp_xl) if exp_xl else (_format_sci_label(x_col).capitalize() if x_col.islower() else _format_sci_label(x_col))

    box_long = bool(chart == "box" and len(y_cols) == 1)
    hide_legend = False
    _ry = lambda rw: any(_parse_float(rw.get(yc, "")) is not None for yc in y_cols)
    if chart in ("bar", "hbar") and len(y_cols) == 1: categories = list(dict.fromkeys(rw.get(x_col, "") for rw in table.rows if rw.get(x_col, "") and _ry(rw)))
    elif box_long: categories = list(dict.fromkeys(rw.get(x_col, "") for rw in table.rows if rw.get(x_col, "") and _ry(rw)))
    elif chart == "scatter" and cb_col: categories = list(dict.fromkeys(rw.get(cb_col, "") for rw in table.rows if rw.get(cb_col, "") and _ry(rw)))
    else:
        categories = list(y_cols)
        if chart in ("line", "scatter") and len(categories) == 1 and not data_spec.legend.strip(): hide_legend = True
    cmap = color_map if color_map is not None else build_color_map(categories)
    legend_cats = [] if hide_legend else list(categories)

    all_vals: list[float] = []; all_hi: list[float] = []; all_lo: list[float] = []; exp_marks = 0; exp_errs = 0
    for rw in table.rows:
        ps_a = ns_a = 0.0
        for si, yc in enumerate(y_cols):
            fv = _parse_float(rw.get(yc, ""))
            if fv is None: continue
            exp_marks += 1; ev = 0.0
            if chart in ("bar", "hbar", "line") and si < len(err_cols):
                er = _parse_float(rw.get(err_cols[si], ""))
                if er is not None and abs(er) > 0: ev = abs(er); exp_errs += 1
            if chart == "stacked_bar":
                if fv >= 0: ps_a += fv
                else: ns_a += fv
            else:
                all_vals.append(fv); all_hi.append(fv + ev); all_lo.append(fv - ev)
        if chart == "stacked_bar" and (ps_a != 0.0 or ns_a != 0.0 or y_cols):
            all_vals += [ps_a, ns_a]; all_hi.append(ps_a); all_lo.append(ns_a)
    for rv, _ in (vlines if chart == "hbar" else hlines):
        if (x_scale if chart == "hbar" else y_scale) != "log" or rv > 0: all_hi.append(rv); all_lo.append(rv)
    if not all_vals: all_lo, all_hi = [0.0], [1.0]
    lo_b, hi_b = min(all_lo), max(all_hi)
    if not sc_raw and chart in ("line", "scatter") and all_vals and min(all_vals) > 0.0 and (max(all_vals) / min(all_vals)) >= 1000.0:
        y_scale = "log"
    if y_scale == "log" and min(all_vals, default=1.0) <= 0.0: y_scale = "linear"
    if chart == "hbar" and x_scale == "log" and min(all_vals, default=1.0) <= 0.0: x_scale = "linear"
    if chart in ("bar", "hbar", "stacked_bar") and lo_b < 0 and (x_scale if chart == "hbar" else y_scale) == "linear": lo_b -= max((0.28 if chart == "hbar" else 0.16) * max(abs(lo_b), hi_b - lo_b), 0.25)
    if sig_specs and chart in ("bar", "box", "stacked_bar") and y_scale == "linear":
        sp_s = max(hi_b - (min(lo_b, 0.0) if chart in ("bar", "stacked_bar") else lo_b), abs(hi_b), 1e-6)
        hi_b += (0.16 * min(len(sig_specs), 4) + 0.12) * sp_s

    val_log = (x_scale == "log") if chart == "hbar" else (y_scale == "log")
    if val_log:
        ref_vs = [rv for rv, _ in (vlines if chart == "hbar" else hlines) if rv > 0]
        lhi = max((v for v in all_hi if v > 0), default=10.0)
        if sig_specs and chart in ("bar", "box") and y_scale == "log": lhi *= 10.0 ** min(len(sig_specs), 4)
        y_min, y_max, ticks = _nice_log_axis_bounds(min((v for v in (all_vals + ref_vs) if v > 0), default=1e-3), lhi)
    else:
        y_min, y_max, ticks = _nice_axis_bounds(lo_b, hi_b, include_zero=(chart in ("bar", "hbar", "stacked_bar")))
        lp = x_axis_label if chart == "hbar" else y_axis_label
        if chart in ("bar", "hbar", "stacked_bar", "line", "scatter") and 0.0 <= lo_b < 100.0 and 82.0 <= hi_b <= (96.0 if chart in ("bar", "stacked_bar") else 100.0) and y_max > 100.0 and not sig_specs and ("%" in lp or "percent" in lp.lower() or pspec.unit.strip() == "%"):
            y_min, y_max, ticks = (0.0, 100.0, [0.0, 20.0, 40.0, 60.0, 80.0, 100.0]) if y_min <= 0.0 else _nice_axis_bounds(min(y_min, lo_b), 100.0, include_zero=False, pad_hi=0.0)
    y_span = (y_max - y_min) or 1.0
    ly_min = math.log10(max(y_min, 1e-12)) if val_log else 0.0
    ly_span = (math.log10(max(y_max, 1e-11)) - ly_min) or 1.0 if val_log else 1.0

    tick_font, ax_tf = 6.2, 7.2
    if chart == "hbar":
        pad_left = min(r.w * 0.36, max(42.0, 18.0 + max((measure_text_pt(str(rw.get(x_col, "")), 6.2, bold=True) for rw in table.rows), default=24.0) + 10.0))
        pad_right = 24.0; max_ytw = 12.0
    else:
        max_ytw = max((measure_text_pt(_format_tick_val(tv, val_log), tick_font) for tv in ticks), default=12.0)
        pad_left = max(36.0, 24.0 + max_ytw + 9.0); pad_right = 18.0
    plot_x1, plot_x2 = r.x + pad_left, r.x2 - pad_right
    xt_cats = categories if box_long else ([str(rw.get(x_col, "")) for rw in table.rows] if chart != "box" else y_cols)
    rotate_xt = bool(chart in ("bar", "stacked_bar", "box") and len(xt_cats) > 1 and max((measure_text_pt(c, 6.4, bold=True) for c in xt_cats), default=0.0) > max(40.0, plot_x2 - plot_x1) / max(1, len(xt_cats)) - 2.5)

    leg_font, leg_title, sw_w = 6.2, data_spec.legend.strip(), (13.0 if chart == "line" else 10.0)
    leg_pl: list[tuple[int, str, str, str, float, float]] = []
    n_lr = 0
    if legend_cats:
        cx0, mx_l, rc = plot_x1 + (measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0 if leg_title else 0.0), r.x2 - 8.0, 0
        for cat in legend_cats:
            d0 = _format_sci_label(cat) if (chart not in ("bar", "hbar") or len(y_cols) > 1) else cat
            iw = sw_w + measure_text_pt(d0, leg_font) + 11.0
            if cx0 > plot_x1 + 1.0 and cx0 + iw > mx_l: cx0, rc = plot_x1, rc + 1
            cx0 += iw
        n_lr = rc + 1
    leg_ty, leg_rh = (r.y + (20.0 if n_lr > 1 else 22.0)), (8.5 if n_lr > 1 else 9.5)
    if legend_cats:
        cx, mx_l, ri = plot_x1 + (measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0 if leg_title else 0.0), r.x2 - 8.0, 0
        for ci, cat in enumerate(legend_cats):
            ch = cmap.get(cat, DATA_PALETTE[ci % len(DATA_PALETTE)])
            dc = _format_sci_label(cat) if (chart not in ("bar", "hbar") or len(y_cols) > 1) else cat
            iw = sw_w + measure_text_pt(dc, leg_font) + 11.0
            if cx > plot_x1 + 1.0 and cx + iw > mx_l: cx, ri = plot_x1, ri + 1
            leg_pl.append((ci, cat, dc, ch, cx, leg_ty + ri * leg_rh)); cx += iw
    pad_top = 24.0 if not legend_cats else (40.0 if n_lr == 1 else 33.0 + (n_lr - 1) * leg_rh)
    pad_bottom = min(42.0, max(32.0, 16.0 + max((measure_text_pt(c, 5.6, bold=True) for c in xt_cats), default=0.0) * math.sin(math.radians(28.0)))) if rotate_xt else 30.0
    plot_y1, plot_y2 = r.y + pad_top, r.y2 - pad_bottom
    plot_w, plot_h = max(40.0, plot_x2 - plot_x1), max(36.0, plot_y2 - plot_y1)
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    y_to_pt = (lambda v: plot_y2 - ((math.log10(max(v, y_min)) - ly_min) / ly_span) * plot_h) if y_scale == "log" else (lambda v: plot_y2 - ((v - y_min) / y_span) * plot_h)
    hx_to_pt = (lambda v: plot_x1 + ((math.log10(max(v, y_min)) - ly_min) / ly_span) * plot_w) if x_scale == "log" else (lambda v: plot_x1 + ((v - y_min) / y_span) * plot_w)

    x_min_o: Optional[float] = y_min if chart == "hbar" else None
    x_max_o: Optional[float] = y_max if chart == "hbar" else None
    x_tks_o: list[float] = list(ticks) if chart == "hbar" else []
    num_x = False; x_nums: list[Optional[float]] = []; lx_min, lx_sp, x_pad = 0.0, 1.0, 0.0
    if chart in ("line", "scatter") and table.rows:
        x_nums = [_parse_float(rw.get(x_col, "")) for rw in table.rows]
        num_x = all(v is not None for v in x_nums) and len(set(x_nums)) > 1
        if num_x:
            xrv = [v for v in x_nums if v is not None]; x0v, x1v = min(xrv), max(xrv)
            for vv, _ in vlines:
                if x_scale != "log" or vv > 0: x0v, x1v = min(x0v, vv), max(x1v, vv)
            if x_scale == "log" and x0v <= 0.0: x_scale = "linear"
            if x_scale == "linear" and chart == "line" and x0v > 0.0 and (x1v / x0v) >= 100.0 and not sc_raw: x_scale = "log"
            if x_scale == "log":
                x_min_o, x_max_o, x_tks_o = _nice_log_axis_bounds(x0v, x1v)
                lx_min = math.log10(max(x_min_o, 1e-12)); lx_sp = (math.log10(max(x_max_o, 1e-11)) - lx_min) or 1.0; x_pad = plot_w * 0.04
            else:
                x_pad = plot_w * 0.05; uxs = sorted(set(xrv)); sp0 = (x1v - x0v) or 1.0
                col_x = len(uxs) > 7; pr = -1e9
                if not col_x:
                    for ux in uxs:
                        pxu = plot_x1 + x_pad + ((ux - x0v) / sp0) * (plot_w - 2.0 * x_pad); wu = measure_text_pt(_format_tick_val(ux, False), 6.2)
                        if pxu - wu * 0.5 < pr + 5.0: col_x = True; break
                        pr = pxu + wu * 0.5
                x_min_o, x_max_o, x_tks_o = _nice_axis_bounds(x0v, x1v, include_zero=(x0v == 0.0), pad_hi=0.0) if (col_x or chart == "scatter") else (x0v, x1v, uxs)

    def nx_pt(xv: float) -> float:
        assert x_min_o is not None and x_max_o is not None
        us = max(10.0, plot_w - 2.0 * x_pad)
        return (plot_x1 + x_pad + ((math.log10(max(xv, x_min_o)) - lx_min) / lx_sp) * us) if x_scale == "log" else (plot_x1 + x_pad + ((xv - x_min_o) / ((x_max_o - x_min_o) or 1.0)) * us)

    z_val = y_min if val_log else min(max(y_min, 0.0), y_max)
    zy_pt, zx_pt = y_to_pt(z_val), (hx_to_pt(z_val) if chart == "hbar" else plot_x1)
    xm_at = (
        f' data-x-min="{_f_exact(y_min)}" data-x-max="{_f_exact(y_max)}" data-plot-x1="{_f_exact(plot_x1)}" data-plot-x2="{_f_exact(plot_x2)}" data-zero-x="{_f_exact(zx_pt)}" data-x-scale="{_esc(x_scale)}"'
        if chart == "hbar" else (
            f' data-x-min="{_f_exact(x_min_o)}" data-x-max="{_f_exact(x_max_o)}" data-plot-x1="{_f_exact(plot_x1 + x_pad)}" data-plot-x2="{_f_exact(plot_x2 - x_pad)}" data-x-scale="{_esc(x_scale)}"'
            if (x_min_o is not None and x_max_o is not None) else ""
        )
    )
    hd_at = ' data-hide-legend="1"' if hide_legend else ""
    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" data-panel-id="{_esc(pspec.id)}" data-chart="{_esc(chart)}" data-table="{_esc(table.data_id)}" data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="{_esc(",".join(err_cols))}" data-y-min="{_f_exact(y_min)}" data-y-max="{_f_exact(y_max)}" data-y-scale="{_esc(y_scale)}" data-plot-y1="{_f_exact(plot_y1)}" data-plot-y2="{_f_exact(plot_y2)}" data-zero-y="{_f_exact(zy_pt)}"{xm_at}{hd_at} data-expected-marks="{exp_marks}" data-expected-err-bars="{exp_errs}" data-expected-legend="{len(legend_cats)}">',
        f'      <rect id="box-panel-{_esc(letter)}" x="{_f(r.x)}" y="{_f(r.y)}" width="{_f(r.w)}" height="{_f(r.h)}" rx="4.00" ry="4.00" fill="#FFFFFF" stroke="none"/>',
        "      " + _render_multiline_text(f"letter-panel-{letter}", [letter], r.x + 8.0, r.y + 13.0, 12.0, fs, 10.5, "#0F172A", anchor="start", all_bold=True, css_class="panel-letter"),
        "      " + _render_multiline_text(f"title-panel-{letter}", [title_raw], r.x + 22.0, r.y + 12.5, 10.0, fs, 7.8, "#1E293B", anchor="start", all_bold=True, css_class="panel-title"),
    ]
    if legend_cats:
        out.append(f'      <g id="legend-panel-{_esc(letter)}" class="data-legend" data-panel="{_esc(letter)}">')
        if leg_title:
            out.append("        " + _render_multiline_text(f"legend-title-{letter}", [f"{leg_title}:"], plot_x1, leg_ty + 5.5, 8.0, fs, leg_font, "#475569", anchor="start", all_bold=True))
        for ci, cat, dc, ch, lx, ly in leg_pl:
            out.append(f'        <g id="legend-item-{_esc(letter)}-{ci}" class="data-legend-item" data-panel="{_esc(letter)}" data-category="{_esc(cat)}" data-color="{_esc(ch)}">')
            sid = f"legend-swatch-{letter}-{ci}"
            if chart == "line":
                out.append(f'          <line id="{_esc(sid)}-line" x1="{_f(lx)}" y1="{_f(ly + 3.5)}" x2="{_f(lx + 11.0)}" y2="{_f(ly + 3.5)}" stroke="{_esc(ch)}" stroke-width="1.35"/>')
                out.append(_marker_svg(sid, "", "", lx + 5.5, ly + 3.5, ci, ch, 2.0, "          "))
            elif chart == "scatter":
                out.append(_marker_svg(sid, "", "", lx + 4.0, ly + 3.5, ci, ch, 2.2, "          "))
            else:
                out.append(f'          <rect id="{_esc(sid)}" x="{_f(lx)}" y="{_f(ly + 0.5)}" width="7.50" height="6.00" fill="{_esc(ch)}" stroke="#334155" stroke-width="0.45"/>')
            out.append("          " + _render_multiline_text(f"legend-cat-{letter}-{ci}", [dc], lx + sw_w, ly + 5.5, 8.0, fs, leg_font, "#1E293B", anchor="start"))
            out.append("        </g>")
        out.append("      </g>")

    if chart != "hbar":
        for ti, tv in enumerate(ticks):
            ty = y_to_pt(tv)
            if plot_y1 - 0.5 <= ty <= plot_y2 + 0.5:
                if abs(ty - plot_y2) > 1.5:
                    out.append(f'      <line id="grid-y-{_esc(letter)}-{ti}" x1="{_f(plot_x1)}" y1="{_f(ty)}" x2="{_f(plot_x2)}" y2="{_f(ty)}" stroke="#EEF2F6" stroke-width="0.45"/>')
                out.append(f'      <line id="tick-y-{_esc(letter)}-{ti}" x1="{_f(plot_x1 - 3.0)}" y1="{_f(ty)}" x2="{_f(plot_x1)}" y2="{_f(ty)}" stroke="#334155" stroke-width="0.70"/>')
                out.append("      " + _render_multiline_text(f"ytick-lbl-{letter}-{ti}", [_format_tick_val(tv, y_scale == "log")], plot_x1 - 5.5, ty + tick_font * 0.34, 8.0, fs, tick_font, "#334155", anchor="end"))
        if y_scale == "log": _svg_minor_log_ticks(out, letter, "y", y_min, y_max, plot_x1, y_to_pt)
    else:
        for ti, tv in enumerate(ticks):
            tx = hx_to_pt(tv)
            if plot_x1 - 0.5 <= tx <= plot_x2 + 0.5:
                if abs(tx - plot_x1) > 1.5:
                    out.append(f'      <line id="grid-x-{_esc(letter)}-{ti}" x1="{_f(tx)}" y1="{_f(plot_y1)}" x2="{_f(tx)}" y2="{_f(plot_y2)}" stroke="#EEF2F6" stroke-width="0.45"/>')
                out.append(f'      <line id="tick-x-{_esc(letter)}-{ti}" x1="{_f(tx)}" y1="{_f(plot_y2)}" x2="{_f(tx)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.70"/>')
                out.append("      " + _render_multiline_text(f"xtick-lbl-{letter}-{ti}", [_format_tick_val(tv, x_scale == "log")], tx, plot_y2 + 10.5, 8.0, fs, tick_font, "#334155", anchor="middle"))
        if x_scale == "log": _svg_minor_log_ticks(out, letter, "x", y_min, y_max, plot_y2, hx_to_pt)

    rl_lns, rl_lbs = _render_ref_lines_svg(letter, hlines, vlines, plot_x1, plot_x2, plot_y1, plot_y2, None if chart == "hbar" else y_to_pt, hx_to_pt if chart == "hbar" else (nx_pt if (num_x and x_min_o is not None) else None), None if chart == "hbar" else (y_min, y_max), (y_min, y_max) if chart == "hbar" else ((x_min_o, x_max_o) if (x_min_o is not None and x_max_o is not None) else None), fs)
    out.extend(rl_lns)

    out.append(f'      <line id="axis-y-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y1)}" x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>')
    out.append(f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#334155" stroke-width="0.75"/>')
    if chart != "hbar" and y_scale == "linear" and y_min < 0.0 < y_max and not any(abs(v) < 1e-9 for v, _ in hlines):
        out.append(f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(zy_pt)}" x2="{_f(plot_x2)}" y2="{_f(zy_pt)}" stroke="#475569" stroke-width="0.70"/>')
    if chart == "hbar" and x_scale == "linear" and y_min < 0.0 < y_max and not any(abs(v) < 1e-9 for v, _ in vlines):
        out.append(f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(zx_pt)}" y1="{_f(plot_y1)}" x2="{_f(zx_pt)}" y2="{_f(plot_y2)}" stroke="#475569" stroke-width="0.70"/>')
    if y_axis_label and chart != "hbar":
        ylx, yly = max(r.x + 11.0, plot_x1 - 5.5 - max_ytw - 9.0), 0.5 * (plot_y1 + plot_y2)
        out.append(f'      <g transform="rotate(-90 {_f(ylx)} {_f(yly)})">' + _render_multiline_text(f"ylabel-{letter}", [y_axis_label], ylx, yly, 8.5, fs, ax_tf, "#1E293B", anchor="middle", all_bold=True, min_sub_pt=5.0) + "</g>")
    if x_axis_label:
        out.append("      " + _render_multiline_text(f"xlabel-{letter}", [x_axis_label], 0.5 * (plot_x1 + plot_x2), r.y2 - 5.0, 8.5, fs, ax_tf, "#1E293B", anchor="middle", all_bold=True, min_sub_pt=5.0))

    n_rows = len(table.rows); cat_cx: dict[str, float] = {}; cat_top: dict[str, float] = {}; ols_out: Optional[dict[str, float]] = None
    has_ref = bool(hlines or vlines); val_out: list[str] = []
    def _emit_val(vid: str, txt: str, vx: float, vy: float, vfs: float, anc: str, cls: str = "") -> None:
        el = "      " + _render_multiline_text(vid, [txt], vx, vy, 7.5, fs, vfs, "#0F172A", anchor=anc, all_bold=True, css_class=cls)
        if not has_ref: out.append(el); return
        vw = measure_text_pt(txt, vfs, bold=True) * 1.15 + 3.0
        hx = (vx - vw * 0.5) if anc == "middle" else ((vx - 1.5) if anc == "start" else (vx - vw + 1.5))
        val_out.append(f'      <rect id="bg-{_esc(vid)}" x="{_f(hx)}" y="{_f(vy - 6.6)}" width="{_f(vw)}" height="8.40" rx="1.20" fill="#FFFFFF" fill-opacity="0.96" stroke="none"/>')
        val_out.append(el)
    if chart == "bar" and n_rows > 0:
        ns = max(1, len(y_cols)); sw = plot_w / n_rows; bw = min(42.0, (sw * 0.62) / ns); zy = y_to_pt(z_val)
        bar_dp = [_series_bar_dp([fv for rw in table.rows for fv in [_parse_float(rw.get(yc, ""))] if fv is not None]) for yc in y_cols]
        for ri, rw in enumerate(table.rows):
            ridx, kv, scx = rw.get("_row_idx", str(ri + 1)), rw.get(x_col, f"r{ri + 1}"), plot_x1 + (ri + 0.5) * sw
            cat_cx[kv], cat_top[kv] = scx, plot_y2
            _svg_cat_xtick(out, letter, ri, scx, plot_y2, kv, rotate_xt, fs)
            for si, yc in enumerate(y_cols):
                fv = _parse_float(rw.get(yc, ""))
                if fv is None: continue
                er = _parse_float(rw.get(err_cols[si], "")) if si < len(err_cols) else None
                ev = abs(er) if er is not None else None
                ck = kv if ns == 1 else yc; fh = cmap.get(ck, DATA_PALETTE[0])
                bx, vy = scx - (bw * ns) * 0.5 + si * bw, y_to_pt(fv); by, bh = min(vy, zy), max(0.5, abs(zy - vy))
                mid = f"mark-{letter}-r{ridx}" if ns == 1 else f"mark-{letter}-s{si}-r{ridx}"
                mm = _mark_meta(letter, ridx, table.data_id, kv, ck, yc, fv, ev)
                out.append(f'      <rect id="{_esc(mid)}" class="data-mark bar-mark" {mm} x="{_f(bx)}" y="{_f(by)}" width="{_f(bw)}" height="{_f(bh)}" fill="{_esc(fh)}" fill-opacity="0.88" stroke="#1E293B" stroke-width="0.65"/>')
                tly, bly = by, by + bh
                if ev is not None and ev > 0:
                    e1, e2 = y_to_pt(min(y_max, fv + ev)), y_to_pt(max((y_min * 1.001) if y_scale == "log" else y_min, fv - ev))
                    _svg_errbar(out, mid, letter, kv, yc, err_cols[si] if si < len(err_cols) else "", ev, bx + bw * 0.5, e1, e2, min(4.0, bw * 0.25), "#1E293B", ridx=ridx)
                    tly, bly = min(tly, e1), max(bly, e2)
                cat_top[kv] = min(cat_top[kv], tly)
                if n_rows * ns <= 14:
                    vly = min(plot_y2 - 2.0, bly + 7.5) if fv < 0 else max(plot_y1 + 6.0, tly - 3.5)
                    cat_top[kv] = min(cat_top[kv], vly - 6.0)
                    _emit_val(f"val-{mid}", _format_bar_val(fv, bar_dp[si]), bx + bw * 0.5, vly, 6.1, "middle", "bar-value-label")

    elif chart == "hbar" and n_rows > 0:
        ns = max(1, len(y_cols)); n_vl = sum(1 for _, l in vlines if l)
        hbt = min(plot_h * 0.30, 13.0 if n_vl == 1 else 21.5) if n_vl else 0.0
        sh = (plot_h - hbt) / n_rows; bh = min(22.0, (sh * 0.64) / ns)
        hbar_dp = [_series_bar_dp([fv for rw in table.rows for fv in [_parse_float(rw.get(yc, ""))] if fv is not None]) for yc in y_cols]
        for ri, rw in enumerate(table.rows):
            ridx, kv, scy = rw.get("_row_idx", str(ri + 1)), rw.get(x_col, f"r{ri + 1}"), plot_y1 + hbt + (ri + 0.5) * sh
            out.append(f'      <line id="tick-y-{_esc(letter)}-{ri}" x1="{_f(plot_x1 - 3.0)}" y1="{_f(scy)}" x2="{_f(plot_x1)}" y2="{_f(scy)}" stroke="#334155" stroke-width="0.80"/>')
            out.append("      " + _render_multiline_text(f"ytick-lbl-{letter}-{ri}", [kv], plot_x1 - 5.5, scy + 2.2, 7.5, fs, 6.2, "#1E293B", anchor="end", all_bold=True))
            for si, yc in enumerate(y_cols):
                fv = _parse_float(rw.get(yc, ""))
                if fv is None: continue
                er = _parse_float(rw.get(err_cols[si], "")) if si < len(err_cols) else None
                ev = abs(er) if er is not None else None
                ck = kv if ns == 1 else yc; fh = cmap.get(ck, DATA_PALETTE[0])
                by, vx = scy - (bh * ns) * 0.5 + si * bh, hx_to_pt(fv); bx, bw = min(vx, zx_pt), (0.0 if abs(vx - zx_pt) < 1e-6 else max(0.5, abs(vx - zx_pt)))
                mid = f"mark-{letter}-r{ridx}" if ns == 1 else f"mark-{letter}-s{si}-r{ridx}"
                mm = _mark_meta(letter, ridx, table.data_id, kv, ck, yc, fv, ev)
                out.append(f'      <rect id="{_esc(mid)}" class="data-mark hbar-mark" {mm} x="{_f(bx)}" y="{_f(by)}" width="{_f(bw)}" height="{_f(bh)}" fill="{_esc(fh)}" fill-opacity="0.88" stroke="#1E293B" stroke-width="0.65"/>')
                ex, ex_lo = bx + bw, bx
                if ev is not None and ev > 0:
                    e1, e2 = hx_to_pt(max((y_min * 1.001) if x_scale == "log" else y_min, fv - ev)), hx_to_pt(min(y_max, fv + ev))
                    _svg_errbar(out, mid, letter, kv, yc, err_cols[si] if si < len(err_cols) else "", ev, by + bh * 0.5, e1, e2, min(3.5, bh * 0.28), "#1E293B", horiz=True, ridx=ridx)
                    ex, ex_lo = max(ex, e2), min(ex_lo, e1)
                if n_rows * ns <= 14:
                    _emit_val(f"val-{mid}", _format_bar_val(fv, hbar_dp[si]), min(r.x2 - 4.0, ex + 3.5) if fv >= 0 else max(plot_x1 + 3.0, ex_lo - 3.5), by + bh * 0.5 + 2.0, 5.9, "start" if fv >= 0 else "end")

    elif chart == "stacked_bar" and n_rows > 0:
        sw = plot_w / n_rows; bw = min(40.0, sw * 0.58)
        has_ps = any(sum(1 for yc in y_cols if (_parse_float(rw.get(yc, "")) or 0.0) > 1e-12) >= 2 for rw in table.rows)
        has_ns = any(sum(1 for yc in y_cols if (_parse_float(rw.get(yc, "")) or 0.0) < -1e-12) >= 2 for rw in table.rows)
        for ri, rw in enumerate(table.rows):
            ridx, kv, scx = rw.get("_row_idx", str(ri + 1)), rw.get(x_col, f"r{ri + 1}"), plot_x1 + (ri + 0.5) * sw
            cat_cx[kv], cat_top[kv] = scx, plot_y2
            _svg_cat_xtick(out, letter, ri, scx, plot_y2, kv, rotate_xt, fs)
            bx, pa, na, np_c, nn_c = scx - bw * 0.5, 0.0, 0.0, 0, 0
            for si, yc in enumerate(y_cols):
                fv = _parse_float(rw.get(yc, ""))
                if fv is None: continue
                fh = cmap.get(yc, DATA_PALETTE[si % len(DATA_PALETTE)]); mid = f"mark-{letter}-s{si}-r{ridx}"
                if fv >= 0:
                    yt, yb = y_to_pt(pa + fv), y_to_pt(pa); bh = 0.0 if abs(fv) < 1e-12 else max(0.25, yb - yt)
                    sg, bv = "pos", pa; pa += fv; np_c += (1 if abs(fv) > 1e-12 else 0); cat_top[kv] = min(cat_top[kv], yt)
                else:
                    yt, yb = y_to_pt(na), y_to_pt(na + fv); bh = max(0.25, yb - yt); sg, bv = "neg", na; na += fv; nn_c += 1
                out.append(f'      <rect id="{_esc(mid)}" class="data-mark stacked-mark" {_mark_meta(letter, ridx, table.data_id, kv, yc, yc, fv)} data-base="{_f_exact(bv)}" data-sign="{sg}" x="{_f(bx)}" y="{_f(yt)}" width="{_f(bw)}" height="{_f(bh)}" fill="{_esc(fh)}" fill-opacity="0.88" stroke="#1E293B" stroke-width="0.60"/>')
            if has_ps and np_c >= 1:
                tp = max(plot_y1 + 6.0, y_to_pt(pa) - 3.5); cat_top[kv] = min(cat_top[kv], tp - 6.0)
                _emit_val(f"tot-pos-{letter}-r{ridx}", _format_tick_val(pa, False), scx, tp, 5.9, "middle")
            if has_ns and nn_c >= 1:
                _emit_val(f"tot-neg-{letter}-r{ridx}", _format_tick_val(na, False), scx, min(plot_y2 - 2.0, y_to_pt(na) + 7.5), 5.9, "middle")

    elif chart == "box" and n_rows > 0:
        gd = [(c, y_cols[0], [(rw.get("_row_idx", str(ri + 1)), c, fv) for ri, rw in enumerate(table.rows) if rw.get(x_col, "") == c for fv in [_parse_float(rw.get(y_cols[0], ""))] if fv is not None]) for c in categories] if box_long else [(yc, yc, [(rw.get("_row_idx", str(ri + 1)), rw.get(x_col, str(ri + 1)), fv) for ri, rw in enumerate(table.rows) for fv in [_parse_float(rw.get(yc, ""))] if fv is not None]) for yc in y_cols]
        sw = plot_w / max(1, len(gd)); bw = min(34.0, sw * 0.46)
        for gi, (gl, yc, pg) in enumerate(gd):
            scx = plot_x1 + (gi + 0.5) * sw; cat_cx[gl], cat_top[gl] = scx, plot_y2; ch = cmap.get(gl, DATA_PALETTE[gi % len(DATA_PALETTE)])
            _svg_cat_xtick(out, letter, gi, scx, plot_y2, gl, rotate_xt, fs)
            vs = [v for _, _, v in pg]
            if vs:
                q1, med, q3 = _quantile(vs, 0.25), _quantile(vs, 0.5), _quantile(vs, 0.75); iqr = q3 - q1
                wl, wh = min((v for v in vs if v >= q1 - 1.5 * iqr), default=min(vs)), max((v for v in vs if v <= q3 + 1.5 * iqr), default=max(vs))
                yq1, ym, yq3, ywl, ywh = y_to_pt(q1), y_to_pt(med), y_to_pt(q3), y_to_pt(wl), y_to_pt(wh); cap = bw * 0.30
                cat_top[gl] = min(ywh, y_to_pt(max(vs)) - 3.0)
                out.append(f'      <line id="whisk-hi-{_esc(letter)}-{gi}" x1="{_f(scx)}" y1="{_f(ywh)}" x2="{_f(scx)}" y2="{_f(yq3)}" stroke="#334155" stroke-width="0.85"/>')
                out.append(f'      <line id="whisk-lo-{_esc(letter)}-{gi}" x1="{_f(scx)}" y1="{_f(yq1)}" x2="{_f(scx)}" y2="{_f(ywl)}" stroke="#334155" stroke-width="0.85"/>')
                out.append(f'      <line id="wcap-hi-{_esc(letter)}-{gi}" x1="{_f(scx - cap)}" y1="{_f(ywh)}" x2="{_f(scx + cap)}" y2="{_f(ywh)}" stroke="#334155" stroke-width="0.85"/>')
                out.append(f'      <line id="wcap-lo-{_esc(letter)}-{gi}" x1="{_f(scx - cap)}" y1="{_f(ywl)}" x2="{_f(scx + cap)}" y2="{_f(ywl)}" stroke="#334155" stroke-width="0.85"/>')
                out.append(f'      <rect id="box-{_esc(letter)}-{gi}" x="{_f(scx - bw * 0.5)}" y="{_f(yq3)}" width="{_f(bw)}" height="{_f(max(0.8, yq1 - yq3))}" fill="{_esc(ch)}" fill-opacity="0.24" stroke="{_esc(ch)}" stroke-width="1.05"/>')
                out.append(f'      <line id="med-{_esc(letter)}-{gi}" x1="{_f(scx - bw * 0.5)}" y1="{_f(ym)}" x2="{_f(scx + bw * 0.5)}" y2="{_f(ym)}" stroke="#0F172A" stroke-width="1.35"/>')
                for pi, (ridx, rk, fv) in enumerate(pg):
                    jit = 0.0 if len(pg) <= 1 else (((pi % 5) - 2.0) / 2.0) * (bw * 0.24)
                    out.append(f'      <circle id="mark-{_esc(letter)}-s{0 if box_long else gi}-r{ridx}" class="data-mark box-dot point-mark" {_mark_meta(letter, ridx, table.data_id, rk, gl, yc, fv)} cx="{_f(scx + jit)}" cy="{_f(y_to_pt(fv))}" r="2.10" fill="{_esc(ch)}" fill-opacity="0.88" stroke="none"/>')

    elif chart in ("line", "scatter") and n_rows > 0:
        x_idx = (lambda ir: nx_pt(x_nums[ir])) if num_x else (lambda ir: plot_x1 + ((ir + 0.5) / max(1, n_rows)) * plot_w)  # type: ignore[arg-type]
        if num_x and x_tks_o:
            for ti, tv in enumerate(x_tks_o):
                px = nx_pt(tv)
                if plot_x1 - 0.5 <= px <= plot_x2 + 0.5:
                    out.append(f'      <line id="tick-x-{_esc(letter)}-{ti}" x1="{_f(px)}" y1="{_f(plot_y2)}" x2="{_f(px)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.80"/>')
                    out.append("      " + _render_multiline_text(f"xtick-lbl-{letter}-{ti}", [_format_tick_val(tv, x_scale == "log")], px, plot_y2 + 10.5, 8.0, fs, 6.2, "#1E293B", anchor="middle"))
            if x_scale == "log" and x_min_o is not None and x_max_o is not None: _svg_minor_log_ticks(out, letter, "x", x_min_o, x_max_o, plot_y2, nx_pt)
        else:
            for ri, rw in enumerate(table.rows):
                px = x_idx(ri)
                out.append(f'      <line id="tick-x-{_esc(letter)}-{ri}" x1="{_f(px)}" y1="{_f(plot_y2)}" x2="{_f(px)}" y2="{_f(plot_y2 + 3.0)}" stroke="#334155" stroke-width="0.80"/>')
                out.append("      " + _render_multiline_text(f"xtick-lbl-{letter}-{ri}", [rw.get(x_col, str(ri + 1))], px, plot_y2 + 10.5, 8.0, fs, 6.2, "#1E293B", anchor="middle"))
        ols_x: list[float] = []; ols_y: list[float] = []
        for si, yc in enumerate(y_cols):
            shx = cmap.get(yc, DATA_PALETTE[si % len(DATA_PALETTE)]); pts = []
            for ri, rw in enumerate(table.rows):
                fv = _parse_float(rw.get(yc, ""))
                if fv is None: continue
                er = _parse_float(rw.get(err_cols[si], "")) if (chart == "line" and si < len(err_cols)) else None
                ev = abs(er) if er is not None else None
                cs = (rw.get(cb_col, "") or yc) if (chart == "scatter" and cb_col) else yc
                ch = cmap.get(cs, shx) if (chart == "scatter" and cb_col) else shx
                shi = (categories.index(cs) if cs in categories else si) if (chart == "scatter" and cb_col) else si
                pts.append((x_idx(ri), y_to_pt(fv), rw.get("_row_idx", str(ri + 1)), rw.get(x_col, ""), cs, fv, ev, shi, ch))
                if num_x and x_nums[ri] is not None: ols_x.append(float(x_nums[ri])); ols_y.append(fv)  # type: ignore[arg-type]
            if chart == "line" and len(pts) >= 2:
                out.append(f'      <polyline id="series-{_esc(letter)}-{si}" class="data-line" points="{" ".join(f"{_f(p[0])},{_f(p[1])}" for p in pts)}" fill="none" stroke="{_esc(shx)}" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/>')
            for px, py, ridx, kv, cs, fv, ev, shi, ch in pts:
                mid = f"mark-{letter}-s{si}-r{ridx}"
                if ev is not None and ev > 0:
                    _svg_errbar(out, mid, letter, kv, yc, err_cols[si] if si < len(err_cols) else "", ev, px, y_to_pt(min(y_max, fv + ev)), y_to_pt(max((y_min * 1.001) if y_scale == "log" else y_min, fv - ev)), 3.2, ch, ridx=ridx)
                cls = f"data-mark {chart}-mark" + (" point-mark" if shi % 4 == 1 else "")
                out.append(_marker_svg(mid, cls, _mark_meta(letter, ridx, table.data_id, kv, cs, yc, fv, ev), px, py, shi, ch, 2.35))
        if chart == "scatter" and fit_mode in ("ols", "linear") and num_x and x_min_o is not None and x_max_o is not None:
            ols = _linear_ols(ols_x, ols_y)
            if ols is not None:
                ols_out = ols
                if x_scale == "linear" and y_scale == "linear":
                    cl = _clip_line_to_box(ols["slope"], ols["intercept"], x_min_o, x_max_o, y_min, y_max)
                    if cl: out.append(f'      <line id="fit-ols-{_esc(letter)}" class="fit-ols" x1="{_f(nx_pt(cl[0]))}" y1="{_f(y_to_pt(cl[1]))}" x2="{_f(nx_pt(cl[2]))}" y2="{_f(y_to_pt(cl[3]))}" stroke="#334155" stroke-width="1.05" stroke-dasharray="4,2.5"/>')
                else:
                    fp = [f"{_f(nx_pt(xf))},{_f(y_to_pt(yf))}" for k in range(25) for xf in [(10.0 ** (lx_min + k / 24.0 * lx_sp)) if x_scale == "log" else (x_min_o + k / 24.0 * (x_max_o - x_min_o))] for yf in [ols["slope"] * xf + ols["intercept"]] if y_min <= yf <= y_max]
                    if len(fp) >= 2: out.append(f'      <polyline id="fit-ols-{_esc(letter)}" class="fit-ols" points="{" ".join(fp)}" fill="none" stroke="#334155" stroke-width="1.05" stroke-dasharray="4,2.5"/>')
                bxr, byr = (plot_x1 + 5.0 if ols["slope"] >= 0 else max(plot_x1 + 5.0, plot_x2 - 46.0)), plot_y1 + 10.0
                out.append(f'      <rect id="fit-bg-{_esc(letter)}" x="{_f(bxr - 2.0)}" y="{_f(byr - 6.5)}" width="44.0" height="9.0" rx="1.80" fill="#FFFFFF" fill-opacity="0.88" stroke="#CBD5E1" stroke-width="0.50"/>')
                out.append("      " + _render_multiline_text(f"fit-lbl-{letter}", [f"R^2 = {ols['r2']:.3f}"], bxr, byr, 7.5, fs, 6.0, "#1E293B", anchor="start", all_bold=True))

    if sig_specs and cat_cx:
        for si, (ca, cb, sl) in enumerate(sig_specs):
            xa, xb = cat_cx.get(ca), cat_cx.get(cb)
            if xa is None or xb is None or abs(xb - xa) < 1.0: continue
            lx, hx = min(xa, xb), max(xa, xb)
            bys = max(plot_y1 + 8.0, min((v for k, v in cat_top.items() if lx - 1 <= cat_cx.get(k, -1e9) <= hx + 1), default=plot_y1 + 20.0) - 4.0)
            out.append(f'      <polyline id="sig-line-{_esc(letter)}-{si}" class="sig-bracket" points="{_f(lx)},{_f(bys + 3.0)} {_f(lx)},{_f(bys)} {_f(hx)},{_f(bys)} {_f(hx)},{_f(bys + 3.0)}" fill="none" stroke="#1E293B" stroke-width="0.75"/>')
            out.append("      " + _render_multiline_text(f"sig-lbl-{letter}-{si}", [sl], 0.5 * (lx + hx), bys - 2.0, 7.0, fs, 6.2, "#0F172A", anchor="middle", all_bold=True))
            for ck in list(cat_top):
                if lx - 1 <= cat_cx.get(ck, -1e9) <= hx + 1: cat_top[ck] = min(cat_top[ck], bys - 8.5)

    out.extend(val_out); out.extend(rl_lbs)
    out.append("    </g>")
    return BoundPanel(placed_panel, data_spec, table, cmap, "\n".join(out), y_min, y_max, plot_rect, list(ticks), x_min_o, x_max_o, y_scale, x_scale, x_tks_o, hlines, vlines, ols_out, sig_specs, hide_legend)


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


def _load_cached_table(dspec: DataSpec, cache: dict[str, TableData], errors: list[str], input_dir: Optional[Path], work_dir: Optional[Path]) -> Optional[TableData]:
    if dspec.id in cache: return cache[dspec.id]
    if any(e.startswith(f"Data {dspec.id}:") for e in errors): return None
    tp = resolve_data_path(dspec.file, input_dir=input_dir, work_dir=work_dir)
    if tp is None: errors.append(f"Data {dspec.id}: table file {dspec.file!r} not found"); return None
    try:
        cache[dspec.id] = load_table(tp, data_id=dspec.id, sheet=_extract_sheet_arg(dspec), cols=dspec.cols, block=dspec.block, key_hint=dspec.key, value_hint=dspec.value)
        return cache[dspec.id]
    except Exception as exc:
        errors.append(f"Data {dspec.id}: failed to load {dspec.file!r}: {exc}"); return None


def apply_data_node_fills(layout: FigureLayout, input_dir: Optional[Path] = None, work_dir: Optional[Path] = None, table_overrides: Optional[dict[str, TableData]] = None) -> tuple[dict[str, TableData], dict[str, str], list[str]]:
    cache: dict[str, TableData] = dict(table_overrides or {}); matched: dict[str, str] = {}; errors: list[str] = []; fgs: list[tuple[str, list[tuple[str, str, str]]]] = []
    for ds in layout.ledger.data:
        tbl = _load_cached_table(ds, cache, errors, input_dir, work_dir)
        if tbl is None or ds.map_target.lower() != "fill": continue
        xc = _resolve_col_selector(ds.key or (tbl.columns[0] if tbl.columns else ""), tbl)
        if not xc: continue
        cats = [r.get(xc, "") for r in tbl.rows if r.get(xc, "")]; cm = build_color_map(cats)
        lk = {c.strip().lower(): (c, cm[c]) for c in cats}; mc: list[tuple[str, str, str]] = []; sc: set[str] = set()
        for pn in layout.nodes:
            if pn.spec.color: continue
            nl, ll = pn.spec.id.strip().lower(), pn.spec.label.strip().lower()
            hit = lk.get(nl) or lk.get(ll) or next((v for ck, v in lk.items() if len(ck) >= 3 and (ck in ll or ll.startswith(ck))), None)
            if hit is not None:
                cn, sh = hit; pn.stroke, pn.fill = sh, _tint_hex(sh, 0.84); matched[pn.spec.id] = sh
                if cn not in sc: sc.add(cn); mc.append((cn, sh, pn.fill))
        panel_dids = {ps.data_id for ps in layout.ledger.panels}
        if mc and (getattr(ds, "explicit_map", False) or (len(mc) >= 2 and ds.id not in panel_dids)):
            fgs.append(((ds.legend or _format_sci_label(xc) or "Data fill").strip(), mc))
    if fgs: attach_fill_legend(layout, fgs)
    return cache, matched, errors


def build_data_panels(layout: FigureLayout, input_dir: Optional[Path] = None, work_dir: Optional[Path] = None, table_overrides: Optional[dict[str, TableData]] = None) -> tuple[dict[str, str], list[BoundPanel], list[str]]:
    dmap, extra, bound = layout.ledger.data_map(), {}, []
    cache, _, errors = apply_data_node_fills(layout, input_dir=input_dir, work_dir=work_dir, table_overrides=table_overrides)
    for pp in layout.panels:
        ds = dmap.get(pp.spec.data_id)
        if ds is None: errors.append(f"Panel {pp.spec.id}: missing data directive {pp.spec.data_id!r}"); continue
        tbl = _load_cached_table(ds, cache, errors, input_dir, work_dir)
        if tbl is None: continue
        bp = render_data_panel_svg(pp, ds, tbl, font_family=layout.font_family)
        extra[pp.spec.id] = bp.svg_fragment; bound.append(bp)
    return extra, bound, errors


def build_data_content_map_entries(bound_panels: list[BoundPanel], *, version: str = "v1", export_checks: Optional[dict[str, dict[str, Optional[bool]]]] = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []; ec_map = export_checks or {}
    for bp in bound_panels:
        lt, ch = bp.panel.letter, (bp.panel.spec.chart or "bar").lower()
        xc = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        ycs = [_resolve_col_selector(c.strip(), bp.table) for c in (bp.panel.spec.y or bp.data_spec.value).split(",") if c.strip()]
        es = bp.panel.spec.err or bp.data_spec.err
        ecs = [_resolve_col_selector(c.strip(), bp.table) for c in es.split(",") if c.strip()] if es else []
        sf, sh, did = bp.data_spec.file or (bp.table.path.name if bp.table.path else ""), bp.table.sheet_name or bp.data_spec.sheet or "", bp.data_spec.id or bp.table.data_id or "D"
        sp = f"{sf}#{sh}" if sh else sf
        for ri, rw in enumerate(bp.table.rows):
            ridx, kv = str(rw.get("_row_idx", str(ri + 1))), rw.get(xc, ""); sid = f"{did}:r{ridx}"
            for si, yc in enumerate(ycs):
                fv = _parse_float(rw.get(yc, ""))
                if fv is None: continue
                if ch in ("bar", "hbar") and len(ycs) == 1: mid, cl = f"mark-{lt}-r{ridx}", kv
                elif ch == "box" and len(ycs) == 1: mid, cl = f"mark-{lt}-s0-r{ridx}", kv
                else: mid, cl = f"mark-{lt}-s{si}-r{ridx}", yc
                entries.append({"id": mid, "kind": "data_mark", "panel": lt, "label": f"{cl}: {kv} = {_format_num(fv)}", "source_id": sid, "source_file": sf, "sheet": sh, "key_col": xc, "key_value": kv, "value_col": yc, "value": fv, "locator": f"{sp} r{ridx} ({xc}={kv}, {yc}={rw.get(yc, '')})", "version": version, "export_check": ec_map.get(mid, ec_map.get(f"panel-{lt}", {}))})
                if ch in ("bar", "hbar", "line") and si < len(ecs) and ecs[si]:
                    er = _parse_float(rw.get(ecs[si], "")); ev = abs(er) if er is not None else None
                    if ev is not None and ev > 0:
                        eid = f"err-{mid}"
                        entries.append({"id": eid, "kind": "error_bar", "panel": lt, "label": f"{cl}: {kv} +/- {_format_num(ev)}", "source_id": sid, "source_file": sf, "sheet": sh, "key_col": xc, "key_value": kv, "err_col": ecs[si], "value": ev, "locator": f"{sp} r{ridx} ({xc}={kv}, {ecs[si]}={rw.get(ecs[si], '')})", "version": version, "export_check": ec_map.get(eid, ec_map.get(f"panel-{lt}", {}))})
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


def _pt_to_data_val(pt: float, p0: float, p1: float, vmin: float, vmax: float, is_log: bool, invert: bool) -> float:
    span = p1 - p0
    if abs(span) <= 1e-9: return vmin
    frac = ((p1 - pt) / span) if invert else ((pt - p0) / span)
    if is_log:
        l0, l1 = math.log10(max(vmin, 1e-12)), math.log10(max(vmax, 1e-11))
        return 10.0 ** (l0 + frac * (l1 - l0))
    return vmin + frac * (vmax - vmin)


def _val_matches(obs: Optional[float], exp: float, lo: float, hi: float, is_log: bool, *, rel_lin: float = 0.015, extra_tol: float = 0.0) -> bool:
    if obs is None: return False
    if is_log:
        return (abs(math.log10(obs) - math.log10(exp)) if (obs > 0.0 and exp > 0.0) else abs(obs - exp)) <= max(0.025, extra_tol)
    return abs(obs - exp) <= max(0.025, rel_lin * ((hi - lo) or 1.0), extra_tol)


def _ep_matches(ep: Optional[tuple[float, float]], exp_v: float, ev: float, vmin: float, vmax: float, is_log: bool, *, rel_lin: float = 0.015, extra_tol: float = 0.0) -> tuple[bool, float, float]:
    eh, el = min(vmax, exp_v + ev), max((vmin * 1.001) if is_log else vmin, exp_v - ev)
    ok = ep is not None and _val_matches(ep[0], eh, vmin, vmax, is_log, rel_lin=rel_lin, extra_tol=extra_tol) and _val_matches(ep[1], el, vmin, vmax, is_log, rel_lin=rel_lin, extra_tol=extra_tol)
    return ok, el, eh


def _extract_geometry_impl(svg_text: str, panel_letter: Optional[str] = None) -> tuple[dict[tuple[str, str, str], float], dict[tuple[str, str, str], float]]:
    root = ET.fromstring(svg_text)
    by_key: dict[tuple[str, str, str], float] = {}; by_row: dict[tuple[str, str, str], float] = {}
    for el in root.iter():
        if el.attrib.get("data-kind") != "panel": continue
        pid = el.attrib.get("id", "")
        lt = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if (panel_letter and lt != panel_letter) or "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib: continue
        ch = el.attrib.get("data-chart", "bar").lower()
        y0, y1 = float(el.attrib["data-y-min"]), float(el.attrib["data-y-max"])
        ylg = el.attrib.get("data-y-scale", "linear").lower() == "log"
        py1, py2 = float(el.attrib["data-plot-y1"]), float(el.attrib["data-plot-y2"]); ph = py2 - py1
        if ph <= 1e-6: continue
        zy = float(el.attrib["data-zero-y"]) if "data-zero-y" in el.attrib else py2 - ((min(max(y0, 0.0), y1) - y0) / ((y1 - y0) or 1.0)) * ph
        xlg = el.attrib.get("data-x-scale", "linear").lower() == "log"
        x0, x1 = float(el.attrib.get("data-x-min", y0)), float(el.attrib.get("data-x-max", y1))
        px1, px2 = float(el.attrib.get("data-plot-x1", 0.0)), float(el.attrib.get("data-plot-x2", 1.0))
        zx = float(el.attrib.get("data-zero-x", px1))
        for c in el.iter():
            cls = c.attrib.get("class", "")
            if "data-mark" not in cls: continue
            tag, k, col, rid = _local_tag(c.tag), c.attrib.get("data-key", ""), c.attrib.get("data-col", ""), c.attrib.get("data-row", "")
            val: Optional[float] = None
            if ("point-mark" in cls) or tag in ("circle", "polygon"):
                py = (float(c.attrib["cy"]) if (tag == "circle" and "cy" in c.attrib) else (float(c.attrib["y"]) + 0.5 * float(c.attrib.get("height", "0")) if (tag == "rect" and "y" in c.attrib) else None))
                if py is None and tag == "polygon" and "points" in c.attrib:
                    ys = [float(p.split(",")[1]) for p in c.attrib["points"].split() if "," in p]
                    py = 0.5 * (min(ys) + max(ys)) if ys else None
                if py is not None: val = _pt_to_data_val(py, py1, py2, y0, y1, ylg, True)
            elif tag == "rect" and (ch == "hbar" or "hbar-mark" in cls) and "x" in c.attrib:
                bx, bw = float(c.attrib["x"]), float(c.attrib.get("width", "0"))
                rx = bx if (not xlg and x0 < 0.0 and abs((bx + bw) - zx) <= 0.85 and bx < zx - 0.85) else (bx + bw)
                val = _pt_to_data_val(rx, px1, px2, x0, x1, xlg, False)
            elif tag == "rect" and (ch == "stacked_bar" or "stacked-mark" in cls) and "height" in c.attrib:
                bh = float(c.attrib.get("height", "0")); mag = (bh / ph) * (y1 - y0)
                val = -mag if ((c.attrib.get("data-sign") == "neg") or (y0 < 0.0 and float(c.attrib.get("y", "0")) >= zy - 0.5 and bh > 0.5)) else mag
            elif tag == "rect" and "y" in c.attrib:
                ty, bh = float(c.attrib["y"]), float(c.attrib.get("height", "0"))
                ry = (ty + bh) if (not ylg and y0 < 0.0 and abs(ty - zy) <= 0.85 and (ty + bh) > zy + 0.85) else ty
                val = _pt_to_data_val(ry, py1, py2, y0, y1, ylg, True)
            if val is not None:
                by_key[(lt, k, col)] = val
                if rid: by_row[(lt, rid, col)] = val
    return by_key, by_row


def extract_geometry_values(svg_text: str, panel_letter: Optional[str] = None) -> dict[tuple[str, str, str], float]:
    return _extract_geometry_impl(svg_text, panel_letter=panel_letter)[0]


def extract_geometry_values_by_row(svg_text: str, panel_letter: Optional[str] = None) -> dict[tuple[str, str, str], float]:
    return _extract_geometry_impl(svg_text, panel_letter=panel_letter)[1]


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


def _extract_error_bar_impl(svg_text: str, panel_letter: Optional[str] = None) -> tuple[dict[tuple[str, str, str], tuple[float, float]], dict[tuple[str, str, str], tuple[float, float]]]:
    root = ET.fromstring(svg_text)
    out: dict[tuple[str, str, str], tuple[float, float]] = {}; by_row: dict[tuple[str, str, str], tuple[float, float]] = {}
    for el in root.iter():
        if el.attrib.get("data-kind") != "panel": continue
        pid = el.attrib.get("id", "")
        lt = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if (panel_letter and lt != panel_letter) or "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib: continue
        ch = el.attrib.get("data-chart", "bar").lower()
        y0, y1 = float(el.attrib["data-y-min"]), float(el.attrib["data-y-max"])
        ylg = el.attrib.get("data-y-scale", "linear").lower() == "log"
        py1, py2 = float(el.attrib["data-plot-y1"]), float(el.attrib["data-plot-y2"])
        if py2 - py1 <= 1e-6: continue
        xlg = el.attrib.get("data-x-scale", "linear").lower() == "log"
        x0, x1 = float(el.attrib.get("data-x-min", y0)), float(el.attrib.get("data-x-max", y1))
        px1, px2 = float(el.attrib.get("data-plot-x1", 0.0)), float(el.attrib.get("data-plot-x2", 1.0))
        mm = {c.attrib["id"]: (c.attrib.get("data-key", ""), c.attrib.get("data-col", ""), c.attrib.get("data-row", "")) for c in el.iter() if "data-mark" in c.attrib.get("class", "") and c.attrib.get("id")}
        for c in el.iter():
            eid = c.attrib.get("id", "")
            if ("error-bar" not in c.attrib.get("class", "") and not eid.startswith("err-mark-")) or _local_tag(c.tag) != "line": continue
            k, col, rid = c.attrib.get("data-key", ""), c.attrib.get("data-col", ""), c.attrib.get("data-row", "")
            if eid.startswith("err-") and eid[4:] in mm:
                mk, mc, mr = mm[eid[4:]]
                k, col, rid = k or mk, col or mc, rid or mr
            if ch == "hbar" and "x1" in c.attrib and "x2" in c.attrib:
                v1, v2 = _pt_to_data_val(float(c.attrib["x1"]), px1, px2, x0, x1, xlg, False), _pt_to_data_val(float(c.attrib["x2"]), px1, px2, x0, x1, xlg, False)
            elif "y1" in c.attrib and "y2" in c.attrib:
                v1, v2 = _pt_to_data_val(float(c.attrib["y1"]), py1, py2, y0, y1, ylg, True), _pt_to_data_val(float(c.attrib["y2"]), py1, py2, y0, y1, ylg, True)
            else: continue
            pr = (v1, v2) if v1 >= v2 else (v2, v1)
            out[(lt, k, col)] = pr
            if rid: by_row[(lt, rid, col)] = pr
    return out, by_row


def extract_error_bar_endpoints(svg_text: str, panel_letter: Optional[str] = None) -> dict[tuple[str, str, str], tuple[float, float]]:
    return _extract_error_bar_impl(svg_text, panel_letter=panel_letter)[0]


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
        dt_meta = (("DT1", "legend equals used set"), ("DT2", "categories equal data"), ("DT3", "distinct category colors"), ("DT4", "plotted marks & error bars equal table cells"))
        if declared_panel_count > 0 or d_errs:
            rs = "; ".join(d_errs[:3]) if d_errs else f"{declared_panel_count} declared panel(s) produced 0 plotted marks"
            return [{"id": c, "target": t, "method": "svg_geometry_audit", "expected": "all declared panels bound with plotted marks", "observed": f"0 bound panels ({rs})", "verdict": "fail"} for c, t in dt_meta]
        return [{"id": c, "target": t, "method": "svg_geometry_audit", "expected": "n/a", "observed": "no data panels", "verdict": "not_run", "reason": "figure has no bound data panels"} for c, t in dt_meta]

    dt1_issues: list[str] = []; dt2_issues: list[str] = []; dt3_issues: list[str] = []; dt4_issues: list[str] = []
    if declared_panel_count > len(bound_panels):
        msg = f"only {len(bound_panels)}/{declared_panel_count} declared panel(s) bound" + (f" ({d_errs[0]})" if d_errs else "")
        dt2_issues.append(msg); dt4_issues.append(msg)

    geo_vals, geo_by_row = _extract_geometry_impl(svg_text)
    err_endpoints, err_by_row = _extract_error_bar_impl(svg_text)
    n_panels = len(bound_panels); n_marks_total = n_err_checked_total = n_cats_total = n_colors_total = 0
    for bp in bound_panels:
        letter, chart = bp.panel.letter, (bp.panel.spec.chart or "bar").lower()
        panel_el = next((e for e in root.iter() if e.attrib.get("id") == f"panel-{letter}"), None)
        if panel_el is None:
            for arr in (dt1_issues, dt2_issues, dt3_issues, dt4_issues): arr.append(f"panel-{letter} missing from SVG")
            continue
        leg_els = [e for e in panel_el.iter() if "data-legend-item" in e.attrib.get("class", "")]
        leg_cats, leg_cols = [e.attrib.get("data-category", "") for e in leg_els], [e.attrib.get("data-color", "").lower() for e in leg_els]
        mark_els = [e for e in panel_el.iter() if "data-mark" in e.attrib.get("class", "")]
        n_marks_total += len(mark_els)
        if not mark_els: dt2_issues.append(f"panel {letter}: 0 plotted marks in SVG"); dt4_issues.append(f"panel {letter}: 0 plotted marks in SVG")
        used_cats: list[str] = []; used_col: dict[str, str] = {}
        for me in mark_els:
            cat = me.attrib.get("data-category", "")
            if cat and cat not in used_cats: used_cats.append(cat); used_col[cat] = me.attrib.get("fill", "").lower()
        if not getattr(bp, "hide_legend", False) and (set(leg_cats) != set(used_cats) or len(leg_cats) != len(set(leg_cats))):
            dt1_issues.append(f"panel {letter}: legend={leg_cats} != used={used_cats}")
        if expected_legend_override is not None and set(expected_legend_override) != set(used_cats):
            dt1_issues.append(f"panel {letter}: workorder legend {expected_legend_override} disagrees with data {used_cats}")
        x_col = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        y_cols = [_resolve_col_selector(c.strip(), bp.table) for c in (bp.panel.spec.y or bp.data_spec.value).split(",") if c.strip()]
        es = bp.panel.spec.err or bp.data_spec.err
        err_cols = [_resolve_col_selector(c.strip(), bp.table) for c in es.split(",") if c.strip()] if es else []
        cb_r = (getattr(bp.panel.spec, "color_by", "") or bp.panel.spec.extra.get("color_by") or "").strip()
        cb_c = _resolve_col_selector(cb_r, bp.table) if cb_r else ""
        _ry = lambda rw: any(_parse_float(rw.get(yc, "")) is not None for yc in y_cols)
        if chart in ("bar", "hbar", "box") and len(y_cols) == 1: exp_cats = [r.get(x_col, "") for r in bp.table.rows if r.get(x_col, "") and _ry(r)]
        elif chart == "scatter" and cb_c: exp_cats = [r.get(cb_c, "") for r in bp.table.rows if r.get(cb_c, "") and _ry(r)]
        else: exp_cats = list(y_cols)
        if set(used_cats) != set(exp_cats): dt2_issues.append(f"panel {letter}: drawn={used_cats} != table={exp_cats}")
        n_cats_total += len(used_cats)
        clist = [used_col[c] for c in used_cats if c in used_col]; n_colors_total += len(set(clist))
        if len(clist) != len(set(clist)) or len(leg_cols) != len(set(leg_cols)): dt3_issues.append(f"panel {letter}: duplicate color across categories ({clist})")
        if chart in ("bar", "hbar", "line"):
            for si, yc in enumerate(y_cols):
                if si < len(err_cols) and err_cols[si]:
                    pe = check_paired_error_column(yc, err_cols[si], bp.table)
                    if pe: dt4_issues.append(f"panel {letter}: {pe}")
        val_log = (bp.x_scale == "log") if chart == "hbar" else (bp.y_scale == "log")
        expected_err_n = 0
        for ri, row in enumerate(bp.table.rows):
            k, rid = row.get(x_col, ""), f"r{row.get('_row_idx', str(ri + 1))}"
            for si, yc in enumerate(y_cols):
                exp_v = _parse_float(row.get(yc, ""))
                if exp_v is None: continue
                er = _parse_float(row.get(err_cols[si], "")) if (chart in ("bar", "hbar", "line") and si < len(err_cols)) else None
                ev_f = abs(er) if er is not None else None
                if ev_f is not None and ev_f > 0: expected_err_n += 1
                obs_v = geo_by_row.get((letter, rid, yc), geo_vals.get((letter, k, yc)))
                if obs_v is None: dt4_issues.append(f"panel {letter}: missing mark for ({k}, {yc})")
                elif not _val_matches(obs_v, exp_v, bp.y_min, bp.y_max, val_log): dt4_issues.append(f"panel {letter}: ({k}, {yc}) geom={obs_v:.4g} != cell={exp_v:.4g}")
                if ev_f is not None and ev_f > 0:
                    ep = err_by_row.get((letter, rid, yc), err_endpoints.get((letter, k, yc)))
                    ok_e, el_e, eh_e = _ep_matches(ep, exp_v, ev_f, bp.y_min, bp.y_max, val_log)
                    if ep is None: dt4_issues.append(f"panel {letter}: missing error bar for ({k}, {yc})")
                    elif not ok_e: dt4_issues.append(f"panel {letter}: ({k}, {yc}) error-bar endpoints=({ep[1]:.4g},{ep[0]:.4g}) != expected=({el_e:.4g},{eh_e:.4g})")
        if expected_err_n > 0:
            n_err_checked_total += expected_err_n
            err_els = [e for e in panel_el.iter() if "error-bar" in e.attrib.get("class", "") or e.attrib.get("id", "").startswith("err-mark-")]
            if len(err_els) < expected_err_n: dt4_issues.append(f"panel {letter}: missing error bars (observed={len(err_els)}, expected={expected_err_n})")

    return [
        {"id": "DT1", "target": "legend equals used set", "method": "svg_legend_vs_marks", "expected": "exact match", "observed": f"{n_panels} panel(s) legend matches used marks" if not dt1_issues else "; ".join(dt1_issues), "verdict": "pass" if not dt1_issues else "fail"},
        {"id": "DT2", "target": "categories equal data", "method": "svg_marks_vs_table", "expected": "exact match", "observed": f"{n_cats_total} categories match source table across {n_panels} panel(s)" if not dt2_issues else "; ".join(dt2_issues), "verdict": "pass" if not dt2_issues else "fail"},
        {"id": "DT3", "target": "distinct category colors", "method": "svg_fill_uniqueness", "expected": "all unique", "observed": f"{n_colors_total} distinct category colors across {n_panels} panel(s)" if not dt3_issues else "; ".join(dt3_issues), "verdict": "pass" if not dt3_issues else "fail"},
        {"id": "DT4", "target": "plotted marks, paired error columns & error-bar endpoints equal table cells", "method": "svg_geometry_readback", "expected": "all marks, paired error columns, and error-bar endpoints match table", "observed": f"{n_marks_total} marks, {n_err_checked_total} error bars match source table" if not dt4_issues else "; ".join(dt4_issues), "verdict": "pass" if not dt4_issues else "fail"},
    ]


def audit_svg_panels_on_disk(svg_path: Path, expected_panels: int = 0, *, ledger: Optional[Ledger] = None, input_dir: Optional[Path] = None, work_dir: Optional[Path] = None) -> list[dict[str, Any]]:
    _df = lambda exp, obs: [{"id": "DT4", "target": "plotted marks & error bars in saved SVG", "method": "live_disk_svg_panel_audit", "expected": exp, "observed": obs, "verdict": "fail"}]
    if not svg_path.is_file() or svg_path.stat().st_size == 0: return _df(f"{expected_panels} panel(s)", "figure.svg missing or empty") if expected_panels > 0 else []
    svg_text = svg_path.read_text(encoding="utf-8", errors="replace")
    try: root = ET.fromstring(svg_text)
    except Exception as exc: return _df("valid SVG XML", f"SVG parse failed: {exc}")
    panel_els = [el for el in root.iter() if el.attrib.get("data-kind") == "panel"]
    if not panel_els and expected_panels == 0: return []
    dt1_err: list[str] = []; dt2_err: list[str] = []; dt4_err: list[str] = []
    if len(panel_els) < expected_panels:
        msg = f"only {len(panel_els)}/{expected_panels} data panel(s) present in SVG"; dt2_err.append(msg); dt4_err.append(msg)
    geo_vals, geo_by_row = _extract_geometry_impl(svg_text); err_eps, err_by_row = _extract_error_bar_impl(svg_text)
    tables_by_id: dict[str, tuple[TableData, DataSpec]] = {}
    if ledger is not None:
        for ds in ledger.data:
            tp = resolve_data_path(ds.file, input_dir=input_dir, work_dir=work_dir)
            if tp is not None:
                try: tables_by_id[ds.id] = (load_table(tp, data_id=ds.id, sheet=_extract_sheet_arg(ds), cols=ds.cols, block=ds.block, key_hint=ds.key, value_hint=ds.value), ds)
                except Exception: pass
    for pel in panel_els:
        pid = pel.attrib.get("id", "panel"); letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else pel.attrib.get("data-panel-id", "")
        chart = pel.attrib.get("data-chart", "bar").lower()
        marks = [e for e in pel.iter() if "data-mark" in e.attrib.get("class", "")]
        legends = [e for e in pel.iter() if "data-legend-item" in e.attrib.get("class", "")]
        err_bars = [e for e in pel.iter() if "error-bar" in e.attrib.get("class", "") or e.attrib.get("id", "").startswith("err-mark-")]
        exp_m, exp_e, exp_l = int(pel.attrib.get("data-expected-marks", "0") or 0), int(pel.attrib.get("data-expected-err-bars", "0") or 0), int(pel.attrib.get("data-expected-legend", "0") or 0)
        if exp_e == 0: exp_e = sum(1 for m in marks if abs(_parse_float(m.attrib.get("data-err", "")) or 0.0) > 0.0)
        if not marks: dt2_err.append(f"{pid}: 0 plotted marks in saved SVG"); dt4_err.append(f"{pid}: 0 plotted marks in saved SVG")
        elif exp_m > 0 and len(marks) < exp_m: dt4_err.append(f"{pid}: missing plotted marks (observed={len(marks)}, expected={exp_m})")
        if exp_e > 0 and len(err_bars) < exp_e: dt4_err.append(f"{pid}: missing error bars in saved SVG (observed={len(err_bars)}, expected={exp_e})")
        if exp_l > 0 and len(legends) < exp_l and pel.attrib.get("data-hide-legend") != "1": dt1_err.append(f"{pid}: missing legend items in saved SVG (observed={len(legends)}, expected={exp_l})")
        y_min, y_max = _parse_float(pel.attrib.get("data-y-min", "")), _parse_float(pel.attrib.get("data-y-max", ""))
        vlg = (pel.attrib.get("data-x-scale", "linear").lower() == "log") if chart == "hbar" else (pel.attrib.get("data-y-scale", "linear").lower() == "log")
        v_lo, v_hi = (y_min if y_min is not None else 0.0), (y_max if y_max is not None else 1.0)
        for me in marks:
            k, c, rid = me.attrib.get("data-key", ""), me.attrib.get("data-col", ""), me.attrib.get("data-row", "")
            dv, de_r = _parse_float(me.attrib.get("data-value", "")), _parse_float(me.attrib.get("data-err", ""))
            de = abs(de_r) if de_r is not None else None
            gv = geo_by_row.get((letter, rid, c)) if rid else None
            if gv is None: gv = geo_vals.get((letter, k, c))
            if dv is not None and gv is not None and not _val_matches(gv, dv, v_lo, v_hi, vlg): dt4_err.append(f"{pid}: mark ({k}, {c}) geom={gv:.4g} != data-value={dv:.4g}")
            if de is not None and de > 0 and dv is not None and y_min is not None and y_max is not None:
                ep = err_by_row.get((letter, rid, c), err_eps.get((letter, k, c))) if rid else err_eps.get((letter, k, c))
                ok_e, el_e, eh_e = _ep_matches(ep, dv, de, v_lo, v_hi, vlg)
                if ep is None: dt4_err.append(f"{pid}: missing error-bar line for ({k}, {c})")
                elif not ok_e: dt4_err.append(f"{pid}: error-bar ({k}, {c}) endpoints=({ep[1]:.4g},{ep[0]:.4g}) != expected=({el_e:.4g},{eh_e:.4g})")
        tid = pel.attrib.get("data-table", "")
        if tid in tables_by_id:
            tbl, ds = tables_by_id[tid]
            y_cols = [_resolve_col_selector(c.strip(), tbl) for c in (pel.attrib.get("data-y-cols", "") or ds.value).split(",") if c.strip()]
            err_cols = [_resolve_col_selector(c.strip(), tbl) for c in (pel.attrib.get("data-err-cols", "") or ds.err).split(",") if c.strip()]
            x_col = _resolve_col_selector(pel.attrib.get("data-x-col", "") or ds.key or (tbl.columns[0] if tbl.columns else ""), tbl)
            if chart in ("bar", "hbar", "line"):
                for si, yc in enumerate(y_cols):
                    if si < len(err_cols) and err_cols[si]:
                        pe = check_paired_error_column(yc, err_cols[si], tbl)
                        if pe: dt4_err.append(f"{pid}: {pe}")
            for r_i, rw in enumerate(tbl.rows):
                k, rid = rw.get(x_col, ""), f"r{rw.get('_row_idx', str(r_i + 1))}"
                for si, yc in enumerate(y_cols):
                    tv = _parse_float(rw.get(yc, ""))
                    if tv is None: continue
                    gv = geo_by_row.get((letter, rid, yc), geo_vals.get((letter, k, yc)))
                    if gv is None or not _val_matches(gv, tv, v_lo, v_hi, vlg): dt4_err.append(f"{pid}: saved mark ({k}, {yc}) geom={gv} != table cell {tv}")
                    if chart in ("bar", "hbar", "line") and si < len(err_cols) and err_cols[si] and y_min is not None and y_max is not None:
                        te_r = _parse_float(rw.get(err_cols[si], ""))
                        if te_r is not None and abs(te_r) > 0:
                            ep = err_by_row.get((letter, rid, yc), err_eps.get((letter, k, yc))); ok_e, el_e, eh_e = _ep_matches(ep, tv, abs(te_r), v_lo, v_hi, vlg)
                            if not ok_e: dt4_err.append(f"{pid}: saved error-bar ({k}, {yc}) endpoints={ep} != table ({el_e:.4g},{eh_e:.4g})")
    out_c: list[dict[str, Any]] = []
    if dt1_err: out_c.append({"id": "DT1", "target": "legend equals used set (disk audit)", "method": "live_disk_svg_panel_audit", "expected": "all legend items present", "observed": "; ".join(dt1_err), "verdict": "fail"})
    if dt2_err: out_c.append({"id": "DT2", "target": "categories equal data (disk audit)", "method": "live_disk_svg_panel_audit", "expected": "non-empty plotted marks", "observed": "; ".join(dt2_err), "verdict": "fail"})
    if dt4_err: out_c.append({"id": "DT4", "target": "plotted marks, paired error columns & error-bar endpoints (disk audit)", "method": "live_disk_svg_panel_audit", "expected": "all marks, paired error columns & error-bar endpoints match table", "observed": "; ".join(dt4_err), "verdict": "fail"})
    return out_c


def run_propagation_proof(
    ledger: Ledger, input_dir: Optional[Path] = None, work_dir: Optional[Path] = None, *,
    data_id: Optional[str] = None, panel_letter: Optional[str] = None, row_key: Optional[str] = None,
    col_name: Optional[str] = None, new_value: Optional[float] = None, new_error: Optional[float] = None,
    edits: Optional[list[dict[str, Any]]] = None, error_reason: str = "",
    include_layout: bool = False, base_layout: Optional[FigureLayout] = None,
) -> dict[str, Any]:
    _fail = lambda exp, obs, vd="fail": {"id": "DT5", "target": "single-cell data change propagation", "method": "copy_mutate_rebuild_geom_diff", "expected": exp, "observed": obs, "verdict": vd}
    if error_reason: return _fail("unambiguous target row, column, and value", error_reason)
    layout_base = copy.deepcopy(base_layout) if base_layout is not None else layout_figure(ledger)
    base_svgs, base_bound, errs = build_data_panels(layout_base, input_dir=input_dir, work_dir=work_dir)
    if errs or not base_bound: return _fail("only target mark changes to new_value", "; ".join(errs) if errs else "no data panels", "not_run" if not base_bound else "fail")
    req_edits = [dict(e) for e in (edits or []) if isinstance(e, dict)] or [{"data_id": data_id, "row_key": row_key, "col_name": col_name, "new_value": new_value, "new_error": new_error}]
    target_bp = next((b for b in base_bound if panel_letter and (b.panel.letter or "").strip().lower() == panel_letter.strip().lower()), None) or next((b for b in base_bound if data_id is not None and b.data_spec.id == data_id), None) or base_bound[0]
    x_col = _resolve_col_selector(target_bp.panel.spec.x or target_bp.data_spec.key or target_bp.table.columns[0], target_bp.table)
    y_cols = [_resolve_col_selector(c.strip(), target_bp.table) for c in (target_bp.panel.spec.y or target_bp.data_spec.value).split(",") if c.strip()]
    es = target_bp.panel.spec.err or target_bp.data_spec.err
    err_cols = [_resolve_col_selector(c.strip(), target_bp.table) for c in es.split(",") if c.strip()] if es else []
    mut_table = copy.deepcopy(target_bp.table); resolved_targets: list[dict[str, Any]] = []; targets_by_cell: dict[tuple[int, str], dict[str, Any]] = {}
    for re_i in req_edits:
        erk, ecn, env, ene, eec = re_i.get("row_key"), re_i.get("col_name"), re_i.get("new_value"), re_i.get("new_error"), re_i.get("err_col")
        uc = _resolve_col_selector(str(ecn), target_bp.table) if ecn else y_cols[0]
        uec = _resolve_col_selector(str(eec), target_bp.table) if eec else (err_cols[y_cols.index(uc)] if (uc in y_cols and y_cols.index(uc) < len(err_cols)) else "")
        tri = 0
        if erk is not None:
            tri = next((i for i, rw in enumerate(target_bp.table.rows) if rw.get(x_col, "").strip() == str(erk).strip()), None)
            if tri is None: tri = next((i for i, rw in enumerate(target_bp.table.rows) if _num_keys_equal(rw.get(x_col, ""), str(erk))), None)
            if tri is None and re.fullmatch(r"r\d+", str(erk).strip(), re.I): tri = next((i for i, rw in enumerate(target_bp.table.rows) if f"r{rw.get('_row_idx', str(i + 1))}" == str(erk).strip().lower()), None)
            if tri is None: return _fail(f"exact row {erk!r} present in table", f"requested row_key {erk!r} not found in table keys {[r.get(x_col, '') for r in target_bp.table.rows]}")
        uk, ov = target_bp.table.rows[tri].get(x_col, ""), _parse_float(target_bp.table.rows[tri].get(uc, ""))
        if ov is None: return _fail("numeric target cell", f"cell ({uk}, {uc}) is non-numeric")
        oe = _parse_float(target_bp.table.rows[tri].get(uec, "")) if uec else None
        une = abs(float(ene)) if (ene is not None and uec) else None
        prev = targets_by_cell.get((tri, uc))
        if prev is not None:
            if env is not None: prev["after_value"] = float(env); prev["explicit_val"] = True; mut_table.rows[tri][uc] = str(float(env))
            if une is not None and uec:
                poe = oe if prev["before_error"] is None else prev["before_error"]
                prev.update({"error_column": uec, "before_error": poe, "after_error": une, "err_mutated": bool(poe is None or abs(une - poe) > 1e-12), "explicit_err": True})
                mut_table.rows[tri][uec] = str(une)
            continue
        un = float(env) if env is not None else (ov if (ene is not None and uec) else round(ov * 1.15 + 0.25, 2))
        mut_table.rows[tri][uc] = str(un)
        if une is not None and uec: mut_table.rows[tri][uec] = str(une)
        err_ch = bool(une is not None and (oe is None or abs(une - oe) > 1e-12))
        rt = {"row_idx": tri, "row_key": uk, "column": uc, "error_column": uec, "before_value": ov, "after_value": un, "before_error": oe, "after_error": une if une is not None else oe, "err_mutated": err_ch, "explicit_val": env is not None, "explicit_err": une is not None}
        resolved_targets.append(rt); targets_by_cell[(tri, uc)] = rt

    svg_b = render_svg(layout_base, extra_panel_svgs=base_svgs)
    gb, gbr = _extract_geometry_impl(svg_b); eb, ebr = _extract_error_bar_impl(svg_b)
    mut_svgs, mut_bound, mut_errs = build_data_panels(layout_base, input_dir=input_dir, work_dir=work_dir, table_overrides={target_bp.data_spec.id: mut_table})
    if mut_errs: return _fail("clean rebuild on mutated table", "; ".join(mut_errs))
    svg_a = render_svg(layout_base, extra_panel_svgs=mut_svgs)
    ga, gar = _extract_geometry_impl(svg_a); ea, ear = _extract_error_bar_impl(svg_a)

    mbp = next((b for b in mut_bound if b.panel.letter == target_bp.panel.letter), mut_bound[0])
    bp_map = {b.panel.letter: b for b in mut_bound}
    ptols = {bp0.panel.letter: max(0.03, 0.005 * max(abs(bp0.y_max - bp0.y_min), abs(bp_map.get(bp0.panel.letter, bp0).y_max - bp_map.get(bp0.panel.letter, bp0).y_min), 1.0)) for bp0 in base_bound}
    dtol = ptols.get(target_bp.panel.letter, 0.03)
    tch = (mbp.panel.spec.chart or "bar").lower(); tlg = (mbp.x_scale == "log") if tch == "hbar" else (mbp.y_scale == "log")
    probs: list[str] = []; tkeys: set[tuple[str, str, str]] = set(); trkeys: set[tuple[str, str, str]] = set()
    for rt in resolved_targets:
        uk, uc, uec, ov, un = rt["row_key"], rt["column"], rt["error_column"], rt["before_value"], rt["after_value"]
        rtag = f"r{mut_table.rows[rt['row_idx']].get('_row_idx', str(rt['row_idx'] + 1))}"
        tk, trk = (target_bp.panel.letter, uk, uc), (target_bp.panel.letter, rtag, uc)
        tkeys.add(tk); trkeys.add(trk)
        vb, va = gbr.get(trk, gb.get(tk)), gar.get(trk, ga.get(tk)); rt["v_before"], rt["v_after"] = vb, va
        tol = max(dtol, 0.015 * abs(un - ov)); etol = 0.025 if tlg else tol
        if not _val_matches(va, un, mbp.y_min, mbp.y_max, tlg, extra_tol=etol): probs.append(f"target {tk} geom={va} != expected {un}")
        if abs(un - ov) > 1e-9:
            if vb is not None and va is not None and abs(va - vb) < min(1e-3, 0.1 * abs(un - ov)): probs.append(f"target {tk} did not move ({vb} -> {va})")
        elif rt["err_mutated"]:
            epb, epa = ebr.get(trk, eb.get(tk)), ear.get(trk, ea.get(tk)); ed = abs(float(rt["after_error"]) - float(rt["before_error"])) if (rt.get("before_error") is not None and rt.get("after_error") is not None) else 0.0
            if epb and epa and ed > 1e-12 and abs(epa[0] - epb[0]) < min(1e-3, 0.1 * ed) and abs(epa[1] - epb[1]) < min(1e-3, 0.1 * ed): probs.append(f"target error bar {tk} did not move ({epb} -> {epa})")
        elif rt.get("explicit_val") or rt.get("explicit_err"):
            probs.append(f"target {tk} no-op: base table already has val={ov}/err={rt.get('before_error')} == requested val={un}/err={rt.get('after_error')} (bind untouched /input table, never pre-edit)")
        if uec and tch in ("bar", "hbar", "line"):
            evr = _parse_float(mut_table.rows[rt["row_idx"]].get(uec, ""))
            if evr is not None and abs(evr) > 0:
                epa = ear.get(trk, ea.get(tk)); oke, ele, ehe = _ep_matches(epa, un, abs(evr), mbp.y_min, mbp.y_max, tlg, extra_tol=etol)
                if not oke: probs.append(f"target error-bar endpoints={epa} != expected=({ele:.4g},{ehe:.4g})")
    unch = 0
    cb, ca, sks = (gbr, gar, trkeys) if len(gbr) >= len(gb) else (gb, ga, tkeys)
    for k, ov in cb.items():
        if k in sks: continue
        pb = bp_map.get(k[0], mbp); plg = (pb.x_scale == "log") if (pb.panel.spec.chart or "bar").lower() == "hbar" else (pb.y_scale == "log")
        nv = ca.get(k)
        if not _val_matches(nv, ov, pb.y_min, pb.y_max, plg, rel_lin=0.005, extra_tol=(0.025 if plg else ptols.get(k[0], dtol))): probs.append(f"non-target {k} drifted ({ov:.4g} -> {nv})")
        else: unch += 1
    ceb, cea, esks = (ebr, ear, trkeys) if len(ebr) >= len(eb) else (eb, ea, tkeys)
    for ek, ep0 in ceb.items():
        if ek in esks: continue
        pb = bp_map.get(ek[0], mbp); plg = (pb.x_scale == "log") if (pb.panel.spec.chart or "bar").lower() == "hbar" else (pb.y_scale == "log")
        ep1 = cea.get(ek); xt = 0.025 if plg else ptols.get(ek[0], dtol)
        if ep1 is None or not _val_matches(ep1[0], ep0[0], pb.y_min, pb.y_max, plg, rel_lin=0.005, extra_tol=xt) or not _val_matches(ep1[1], ep0[1], pb.y_min, pb.y_max, plg, rel_lin=0.005, extra_tol=xt):
            probs.append(f"non-target error-bar {ek} drifted ({ep0} -> {ep1})")
    for c in verify_data_svg(svg_a, mut_bound):
        if c["verdict"] == "fail": probs.append(f"post-edit {c['id']} failed: {c['observed']}")
    rt0 = resolved_targets[0]
    ep_s = [f"{r['row_key']}.{r['column']}: {r['before_value']} -> {r['after_value']}" + (f" (err {r['before_error']}->{r['after_error']})" if r["err_mutated"] else "") for r in resolved_targets]
    ob_s = [f"{r['row_key']}.{r['column']} geom {r['v_before']:.2f}->{r['v_after']:.2f}" + (f" err={r['after_error']}" if r["err_mutated"] else "") for r in resolved_targets if r.get("v_before") is not None and r.get("v_after") is not None]
    res: dict[str, Any] = {
        "id": "DT5", "target": "single-cell data change propagation", "method": "copy_mutate_rebuild_geom_diff",
        "expected": "; ".join(ep_s) + f"; {unch} others unchanged",
        "observed": ("; ".join(ob_s) + f"; {unch} other marks & error bars unchanged") if (not probs and len(ob_s) == len(resolved_targets)) else "; ".join(probs),
        "verdict": "pass" if not probs else "fail",
        "row_key": rt0["row_key"], "column": rt0["column"], "error_column": rt0["error_column"],
        "before_value": rt0["before_value"], "after_value": rt0["after_value"], "before_error": rt0["before_error"], "after_error": rt0["after_error"],
        "edits": [{k: r[k] for k in ("row_key", "column", "error_column", "before_value", "after_value", "before_error", "after_error")} for r in resolved_targets],
        "svg_after": svg_a,
    }
    if include_layout: res["_layout_after"] = layout_base; res["_bound_panels_after"] = mut_bound
    return res

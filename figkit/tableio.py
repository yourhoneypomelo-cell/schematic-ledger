"""Pure data-table I/O: multi-block XLSX/CSV/TSV/JSON loader, paired error-column validator, and edit_request resolver."""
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
from typing import Any, Mapping, Optional, Sequence, Union

from . import DATA_PALETTE


def _local_tag(tag: Any) -> str:
    s = str(tag or "")
    return s.split("}", 1)[-1] if "}" in s else s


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
        # Preserve multi-row parent headers per column (e.g. Row 5 'Vapp = 0.9 VRHE' + Row 6 'DVQFLS' above Row 7 'V')
        def _row_super_map(grno: int, grow: dict[int, str]) -> dict[int, str]:
            rmap: dict[int, str] = {}
            rm = [
                (mc1, mc2)
                for mr1, mr2, mc1, mc2 in (merges or [])
                if mr1 <= grno <= mr2 and mc1 <= c_end and mc2 >= c_start and mc2 > mc1
            ]
            if rm:
                for c in cols_in_block:
                    rmap[c] = ""
                for mc1, mc2 in rm:
                    lm = sparse.get(grno, {}).get(mc1, "").strip() or grow.get(mc1, "").strip()
                    if lm:
                        for c in range(max(c_start, mc1), min(c_end, mc2) + 1):
                            if c in cols_in_block:
                                rmap[c] = lm
                for c, gv in grow.items():
                    if c in cols_in_block and not rmap.get(c) and gv.strip():
                        rmap[c] = gv.strip()
            else:
                min_gcol = min(grow.keys())
                cur_s = ""
                for c in cols_in_block:
                    raw_h_c = hdr_cells.get(c, "").strip()
                    if c < min_gcol:
                        rmap[c] = ""
                    elif c in grow and grow[c].strip():
                        cur_s = grow[c].strip()
                        rmap[c] = cur_s
                    elif _TRAIL_UNGROUPED_COL_RE.match(raw_h_c):
                        cur_s = ""
                        rmap[c] = ""
                    else:
                        rmap[c] = cur_s
            return rmap

        per_row_maps = [_row_super_map(gr, grw) for gr, grw in group_header_rows]
        for c in cols_in_block:
            parts_c: list[str] = []
            for rm_i in per_row_maps:
                v_i = (rm_i.get(c) or "").strip()
                if v_i and v_i not in parts_c:
                    parts_c.append(v_i)
            col_super[c] = " - ".join(parts_c)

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


def _parse_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if math.isnan(f) or math.isinf(f) else f
    s = str(val).strip().replace(",", "").replace("−", "-")
    if not s:
        return None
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
    if not out:
        for t in toks:
            if t in ("fe", "ratio") and not t.isdigit():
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

    # 3. Positional adjacency fallback when selected error col has 0 overlap with y_col
    if ov_self == 0 and y_col in cols and len(err_like_cols) >= 2:
        yi = cols.index(y_col)
        ei = cols.index(err_col)
        if yi + 1 < len(cols) and cols[yi + 1] in err_like_cols and ei != yi + 1:
            adj_toks = _col_qualifiers(cols[yi + 1])
            if (not adj_toks) or (y_toks and (adj_toks & y_toks)):
                return (
                    f"mismatched error column position: {y_col!r} is adjacent to {cols[yi + 1]!r}, not {err_col!r}"
                )
    return None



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




def _extract_sheet_arg(file_ref: str) -> tuple[str, str]:
    if "#" in (file_ref or ""):
        a, b = file_ref.split("#", 1)
        return a.strip(), b.strip()
    return (file_ref or "").strip(), ""


def match_row_index(table: TableData, key_col: str, target_key: str) -> Optional[int]:
    """Exact normalized row-key lookup (never substring-matches 'Sample-A' against 'Sample-A/30B')."""
    tk = str(target_key or "").strip()
    if not tk:
        return None
    tk_l = tk.lower()
    t_num = _parse_float(tk)
    for i, row in enumerate(table.rows):
        rk = str(row.get(key_col, "")).strip()
        if rk.lower() == tk_l:
            return i
        if t_num is not None and _num_keys_equal(rk, tk):
            return i
    return None


def resolve_table_edit_request(
    raw_er: Any,
    table: TableData,
    key_col: str,
    val_cols: list[str],
    err_col: str = "",
    err_cols: Optional[Union[Mapping[str, str], Sequence[str]]] = None,
) -> list[dict[str, Any]]:
    """Resolve a natural-language or structured workorder edit_request onto exact (row_idx, col, old_val, new_val) edits."""
    if not raw_er or not table.rows:
        return []
    err_map: dict[str, str] = {}
    all_err_cols: set[str] = set()
    if isinstance(err_cols, Mapping):
        for k_s, v_e in err_cols.items():
            ks, ve = str(k_s or "").strip(), str(v_e or "").strip()
            if ve:
                all_err_cols.add(ve)
                if ks:
                    err_map[ks] = ve
    elif err_cols:
        for v_e in err_cols:
            ve = str(v_e or "").strip()
            if ve:
                all_err_cols.add(ve)
    if err_col:
        all_err_cols.add(err_col)
        if val_cols and val_cols[0] not in err_map:
            err_map[val_cols[0]] = err_col

    def _err_for_series(vc: str) -> str:
        if vc and vc in err_map and err_map[vc] in table.columns:
            return err_map[vc]
        if err_col and err_col in table.columns and (not err_map or (val_cols and vc == val_cols[0])):
            return err_col
        return ""

    # Direct structured dict / list-of-dicts handling (avoids colon-JSON failing regex clause parser)
    _STRUCT_KEYS = {"row", "row_key", "key", "target", "sample", "col", "column", "new_val", "new_value", "new", "value", "new_err", "err", "sd"}
    struct_items: list[dict[str, Any]] = []
    if isinstance(raw_er, dict):
        if isinstance(raw_er.get("edits"), list):
            struct_items = [x for x in raw_er["edits"] if isinstance(x, dict)]
        elif isinstance(raw_er.get("changes"), list):
            struct_items = [x for x in raw_er["changes"] if isinstance(x, dict)]
        elif set(raw_er.keys()) & _STRUCT_KEYS:
            struct_items = [raw_er]
    elif isinstance(raw_er, list) and all(isinstance(x, dict) for x in raw_er) and any(set(x.keys()) & _STRUCT_KEYS for x in raw_er):
        struct_items = list(raw_er)

    if struct_items:
        s_resolved: list[dict[str, Any]] = []
        for it in struct_items:
            rkey = str(it.get("row") or it.get("row_key") or it.get("key") or it.get("target") or it.get("sample") or "").strip()
            ridx = match_row_index(table, key_col, rkey) if rkey else None
            if ridx is None:
                continue
            row = table.rows[ridx]
            nv = _parse_float(it.get("new_val", it.get("new_value", it.get("new", it.get("value")))))
            ne = _parse_float(it.get("new_err", it.get("err", it.get("sd"))))
            col_req = str(it.get("col") or it.get("column") or "").strip()
            if col_req:
                tcol = _resolve_col_selector(col_req, table)
                if tcol not in table.columns:
                    continue
            else:
                tcol = val_cols[0] if (val_cols and val_cols[0] in table.columns) else ""
            if nv is not None and tcol:
                s_resolved.append({
                    "row_idx": ridx,
                    "row_num": int(row.get("_row_idx", ridx + 1)),
                    "row_key": str(row.get(key_col, rkey)).strip(),
                    "col": tcol,
                    "old_val": _parse_float(row.get(tcol, "")),
                    "new_val": float(nv),
                    "is_err": bool(tcol in all_err_cols),
                })
            ec_tgt = _err_for_series(tcol)
            if ne is not None and ec_tgt and ec_tgt in table.columns:
                s_resolved.append({
                    "row_idx": ridx,
                    "row_num": int(row.get("_row_idx", ridx + 1)),
                    "row_key": str(row.get(key_col, rkey)).strip(),
                    "col": ec_tgt,
                    "old_val": _parse_float(row.get(ec_tgt, "")),
                    "new_val": float(ne),
                    "is_err": True,
                })
        # Never fall through to prose regex when caller supplied structured edit dicts (prevents cross-panel col bypass!)
        return s_resolved

    er_str = json.dumps(raw_er, ensure_ascii=False) if isinstance(raw_er, (dict, list)) else str(raw_er)
    keep_spans, specs = _parse_data_edit_clauses(er_str)
    if not specs:
        return []
    key_vals = [(i, str(r.get(key_col, "")).strip()) for i, r in enumerate(table.rows)]
    key_vals_sorted = sorted([kv for kv in key_vals if kv[1]], key=lambda x: (-len(x[1]), x[0]))
    resolved: list[dict[str, Any]] = []
    for sp in specs:
        seg = sp["text"]
        matched_idx: Optional[int] = None
        matched_key = ""
        for ridx, rk in key_vals_sorted:
            pat = r"(?<![A-Za-z0-9_/.-])" + re.escape(rk) + r"(?![A-Za-z0-9_/.-])"
            if re.search(pat, seg, flags=re.IGNORECASE):
                matched_idx = ridx
                matched_key = rk
                break
        if matched_idx is None:
            for ridx, rk in key_vals_sorted:
                pat = r"(?<![A-Za-z0-9_/.-])" + re.escape(rk) + r"(?![A-Za-z0-9_/.-])"
                for m in re.finditer(pat, er_str, flags=re.IGNORECASE):
                    if not any(ks <= m.start() and m.end() <= ke for ks, ke in keep_spans):
                        matched_idx = ridx
                        matched_key = rk
                        break
                if matched_idx is not None:
                    break
        if matched_idx is None:
            continue
        row = table.rows[matched_idx]
        seg_low = seg.lower()
        explicit_vc = ""
        for vc in sorted(val_cols, key=len, reverse=True):
            if vc and re.search(r"(?<![A-Za-z0-9_])" + re.escape(vc.lower()) + r"(?![A-Za-z0-9_])", seg_low):
                explicit_vc = vc
                break
        if sp.get("is_err_only"):
            target_col = ""
            # 1. Explicit error column name mentioned in segment
            for ec in sorted(all_err_cols, key=len, reverse=True):
                if ec in table.columns and re.search(r"(?<![A-Za-z0-9_])" + re.escape(ec.lower()) + r"(?![A-Za-z0-9_])", seg_low):
                    target_col = ec
                    break
            # 2. Error column paired with explicitly named series (e.g. "S2 SD" -> S2_sd)
            if not target_col and explicit_vc:
                target_col = _err_for_series(explicit_vc)
            # 3. Fallback to primary err_col or sole known error column (NEVER corrupt a value column!)
            if not target_col:
                if err_col and err_col in table.columns:
                    target_col = err_col
                elif len(all_err_cols) == 1:
                    sole = next(iter(all_err_cols))
                    if sole in table.columns:
                        target_col = sole
            if not target_col or target_col not in table.columns:
                continue
        else:
            target_col = explicit_vc or (val_cols[0] if val_cols else "")
            if not explicit_vc and sp.get("old_val") is not None and len(val_cols) > 1:
                for vc in val_cols:
                    rv = _parse_float(row.get(vc, ""))
                    if rv is not None and abs(rv - float(sp["old_val"])) <= max(1e-6, abs(rv) * 1e-4):
                        target_col = vc
                        break
        if not target_col or target_col not in table.columns:
            continue
        old_v = _parse_float(row.get(target_col, ""))
        resolved.append({
            "row_idx": matched_idx,
            "row_num": int(row.get("_row_idx", matched_idx + 1)),
            "row_key": matched_key,
            "col": target_col,
            "old_val": old_v,
            "new_val": float(sp["new_val"]),
            "is_err": bool(sp.get("is_err_only") or target_col in all_err_cols),
        })
        ec_pair = _err_for_series(target_col)
        if sp.get("new_err") is not None and ec_pair and ec_pair in table.columns:
            old_e = _parse_float(row.get(ec_pair, ""))
            resolved.append({
                "row_idx": matched_idx,
                "row_num": int(row.get("_row_idx", matched_idx + 1)),
                "row_key": matched_key,
                "col": ec_pair,
                "old_val": old_e,
                "new_val": float(sp["new_err"]),
                "is_err": True,
            })
    return resolved


def apply_table_overrides(table: TableData, key_col: str, overrides: list[dict[str, Any]]) -> tuple[TableData, list[dict[str, Any]]]:
    """Return a deep-copied TableData with exact cell overrides applied plus an audit log."""
    t2 = copy.deepcopy(table)
    applied: list[dict[str, Any]] = []
    for ov in overrides or []:
        rkey = str(ov.get("row") or ov.get("row_key") or ov.get("key") or "").strip()
        ridx = ov.get("row_idx")
        # Never blindly trust row_idx if row_key is given and disagrees (protects multi-block sheets!)
        if rkey:
            matched_k = match_row_index(t2, key_col, rkey)
            if matched_k is not None:
                ridx = matched_k
            elif ridx is not None and 0 <= int(ridx) < len(t2.rows):
                cur_rk = str(t2.rows[int(ridx)].get(key_col, "")).strip()
                if cur_rk.lower() != rkey.lower():
                    continue
        if ridx is None or not (0 <= int(ridx) < len(t2.rows)):
            continue
        ridx = int(ridx)
        row = t2.rows[ridx]
        col = ov.get("col") or ov.get("column") or ""
        if col and col in t2.columns and ("new_val" in ov or "value" in ov):
            nv = ov.get("new_val", ov.get("value"))
            old_s = row.get(col, "")
            row[col] = str(nv)
            applied.append({"row_idx": ridx, "row_key": row.get(key_col, ""), "col": col, "old": old_s, "new": str(nv)})
        ecol = ov.get("err_col") or ""
        if ecol and ecol in t2.columns and ("err" in ov or "new_err" in ov):
            ne = ov.get("new_err", ov.get("err"))
            old_es = row.get(ecol, "")
            row[ecol] = str(ne)
            applied.append({"row_idx": ridx, "row_key": row.get(key_col, ""), "col": ecol, "old": old_es, "new": str(ne)})
    return t2, applied

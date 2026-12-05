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
from .layout import FigureLayout, PlacedPanel, Rect, attach_fill_legend, layout_figure, measure_text_pt
from .ledger import CalcSpec, DataSpec, Ledger, PanelSpec
from .svgout import _esc, _f, _font_stack, _render_multiline_text, render_svg


def _f_num(v: float) -> str:
    """Lossless scientific/decimal axis-bound formatter so 1e-9 never truncates to '0.00' on log10 panels."""
    fv = float(v)
    if abs(fv) < 1e-30:
        return "0"
    return f"{fv:.10g}"


def _log_or_lin_tol(expected: float, is_log: bool, base_tol: float) -> float:
    """Scale-aware tolerance: strict relative accuracy on multi-decade log10 panels (down to 1e-12), linear base_tol otherwise."""
    if is_log:
        return max(1e-15, 0.045 * abs(expected))
    return base_tol


def _fmt_val_msg(v: Optional[float]) -> str:
    if v is None:
        return "None"
    return f"{v:.3g}" if (0.0 < abs(v) < 0.01 or abs(v) >= 1e5) else f"{v:.3f}"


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
    blank_header_cols: set[str] = field(default_factory=set)  # columns synthesized from blank Excel header cells
    shared_y_label: str = ""  # repeated leaf Y-quantity label from multi-row grouped Excel headers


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
    blank_header_cols: set[str] = field(default_factory=set)
    shared_y_label: str = ""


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
    # Deep fallback: locate unique/first matching filename anywhere under input_dir or work_dir
    for base in (input_dir, work_dir):
        if base is None or not base.is_dir():
            continue
        try:
            for cand in sorted(base.rglob(p.name)):
                if cand.is_file():
                    return cand
        except OSError:
            continue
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
    """Normalize IEEE-754 float jitter in raw Excel XML values (e.g. 1.2300000000000002 -> 1.23, 1.0000000000000001E-5 -> 1e-5)."""
    s = raw_val.strip()
    if not s:
        return ""
    if re.match(r"^-?\d+\.0$", s):
        return s[:-2]
    try:
        fv = float(s)
        if math.isfinite(fv):
            if fv == 0.0:
                return "0"
            av = abs(fv)
            has_exp = ("e" in s.lower())
            if abs(fv - round(fv)) < 1e-11 and av < 1e12 and not has_exp:
                return str(int(round(fv)))
            cleaned = f"{fv:.12g}"
            if has_exp:
                # Render human-readable decimals for moderate scientific values (e.g. 1E-4 -> 0.0001)
                if 1e-4 <= av < 1e6:
                    dec = f"{fv:.10f}".rstrip("0").rstrip(".")
                    if dec and dec != "-0":
                        return dec
                # Compact scientific exponent without leading zeros (e.g. 1.0000000000000001E-5 -> 1e-5)
                if "e" in cleaned.lower():
                    mant, exp_p = cleaned.lower().split("e", 1)
                    return f"{mant}e{int(exp_p)}"
                return cleaned
            # Keep original string if exponent format would obscure a clean decimal
            if "e" not in cleaned.lower() and len(cleaned) < len(s):
                return cleaned
    except ValueError:
        pass
    return s


def _num_keys_equal(a: str, b: str) -> bool:
    """Compare two table row keys for exact string or IEEE-754 numeric equivalence (e.g. '1E-4' == '0.0001')."""
    sa = (a or "").strip()
    sb = (b or "").strip()
    if sa == sb:
        return True
    if not sa or not sb:
        return False
    fa = _parse_float(sa)
    fb = _parse_float(sb)
    if fa is None or fb is None or not (math.isfinite(fa) and math.isfinite(fb)):
        return False
    return math.isclose(fa, fb, rel_tol=1e-9, abs_tol=1e-15)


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
            for sname, tgt in sheet_targets:
                if sname.lower() == sl:
                    chosen_name, chosen_target = sname, tgt
                    break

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
        truncated = False
        for row_el in ws_root.iter():
            if _local_tag(row_el.tag) != "row":
                continue
            seq_row += 1
            if max_rows is not None and seq_row > max_rows:
                truncated = True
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
        # Attach parsed <mergeCells> and truncation metadata in side maps to keep return signature pure
        _LAST_XLSX_MERGES[(str(path), chosen_name)] = merge_ranges
        _LAST_XLSX_TRUNCATED[(str(path), chosen_name)] = truncated
    return chosen_name, sparse


_LAST_XLSX_MERGES: dict[tuple[str, str], list[tuple[int, int, int, int]]] = {}
_LAST_XLSX_TRUNCATED: dict[tuple[str, str], bool] = {}
_NA_CELL_RE = re.compile(r"^(?:n/?a|nd|n\.d\.|nan|null|none|-+|—+|–+|b\.?d\.?l\.?)$", re.IGNORECASE)
_TRAIL_UNGROUPED_COL_RE = re.compile(r"^(?:p[- ]?val(?:ue)?|p|notes?|remarks?|comments?|units?|source|ref(?:erence)?)$", re.IGNORECASE)


_AXIS_MARKER_RE = re.compile(
    r"^(?:x[- ]?axis|y[- ]?axis|z[- ]?axis|left[- ]?axis|right[- ]?axis|axis|error|sd|sem|std\.?\s*dev\.?)$",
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

    Supports single-row headers, leading banner rows, AND multi-row grouped publisher Excel headers
    (e.g. Row 1: catalyst super-headers, Row 2: X-axis/Y-axis markers, Row 3: repeated value + SD sub-headers).
    Honors `<mergeCells>` spans when present and avoids misclassifying `N/A` first data rows or 2-cell subtitles.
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

    # Locate the first data row containing a numeric cell (OR an N/A/ND placeholder row immediately followed by numeric rows)
    first_data_pos: Optional[int] = None
    for idx_b, (_, sub) in enumerate(block_rows[:8]):
        vals_b = list(sub.values())
        if any(_parse_float(v) is not None for v in vals_b):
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
        leaf_ncols = len(block_rows[hdr_pos][1])
        for rno_g, sub in block_rows[:hdr_pos]:
            vals = [v.strip() for v in sub.values() if v.strip()]
            if not vals:
                continue
            if len(vals) == 1:
                if vals[0] not in title_parts:
                    title_parts.append(vals[0])
            elif all(_AXIS_MARKER_RE.match(v) for v in vals):
                # Axis-role metadata row (e.g. "X-axis", "Y-axis") -> skip
                continue
            elif (
                len(vals) == 2
                and leaf_ncols >= 4
                and not any(mr1 <= rno_g <= mr2 and mc2 > mc1 for mr1, mr2, mc1, mc2 in (merges or []))
                and sorted(sub.keys())[1] - sorted(sub.keys())[0] == 1
                and any(len(v) > 26 or ":" in v or "figure" in v.lower() or "source" in v.lower() for v in vals)
            ):
                # Leading 2-cell banner/subtitle row (not a multi-column super-header)
                for v in vals:
                    if v not in title_parts:
                        title_parts.append(v)
            else:
                group_header_rows.append((rno_g, sub))
    else:
        # Single header row (or non-numeric table): preserve leading single-cell banner detection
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

    header_rno, hdr_cells = block_rows[hdr_pos]
    cols_in_block = sorted({c for _, sub in block_rows[hdr_pos:] for c in sub.keys()})
    if not cols_in_block:
        cols_in_block = list(range(c_start, c_end + 1))

    # Resolve multi-row grouped super-headers (honoring <mergeCells> when available; guarding trailing p-value/Notes!)
    col_super: dict[int, str] = {}
    shared_y_label = ""
    if group_header_rows:
        g_rno, g_row = group_header_rows[-1]
        for _, extra_g in group_header_rows[:-1]:
            for v in extra_g.values():
                if v.strip() and v.strip() not in title_parts:
                    title_parts.append(v.strip())
        row_merges = [
            (mc1, mc2) for mr1, mr2, mc1, mc2 in (merges or [])
            if mr1 <= g_rno <= mr2 and mc1 <= c_end and mc2 >= c_start and mc2 > mc1
        ]
        if row_merges:
            # Explicit <mergeCells> spans on super-header row: fill ONLY inside merged ranges + singleton labels!
            for c in cols_in_block:
                col_super[c] = ""
            for mc1, mc2 in row_merges:
                lbl_m = g_row.get(mc1, "").strip()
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
        # Detect a shared repeated leaf Y-quantity label across >= 2 super-header groups (e.g. "FE of NH3 (%)").
        # Only drop the leaf label from column names when every super-header group has at most 1 unique non-error
        # leaf header (so multi-condition groups like Current (A) -> [In 100% N2, 30 °C, 40 °C] never lose a condition!).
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
    blank_header_cols: set[str] = set()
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
        if not raw_hdr and not sup:
            blank_header_cols.add(cname)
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

    if row_min is not None and row_max is None:
        bid = f"{_idx_to_col_ref(c_start)}{row_min}:{_idx_to_col_ref(c_end)}"
    elif row_min is not None or row_max is not None:
        r_lo_eff = row_min if row_min is not None else block_rows[0][0]
        r_hi_eff = row_max if row_max is not None else block_rows[-1][0]
        bid = f"{_idx_to_col_ref(c_start)}{r_lo_eff}:{_idx_to_col_ref(c_end)}{r_hi_eff}"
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
        blank_header_cols=blank_header_cols,
        shared_y_label=shared_y_label,
    )


_NUMERIC_HDR_COL0_RE = re.compile(
    r"^(?:sample|group|condition|treatment|catalyst|material|gene|protein|species|strain|cell|patient|"
    r"time|temp|temperature|dose|conc|concentration|metric|parameter|variable|factor|category|class|"
    r"item|name|id|label|year|month|day|week|panel|fig(?:ure)?|enzyme|substrate|compound|ligand)\b",
    re.IGNORECASE,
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
            has_num = any(_parse_float(v) is not None for v in vals)
            if has_num:
                n_num += 1
                if idx_r == 0:
                    first_num = True
        # Numeric column headers (e.g. "Sample | 2023 | 2024" or "Temp (K) | 300 | 400" followed by numeric data)
        if first_num and len(r_list) >= 2:
            r0_items = sorted((c, v.strip()) for c, v in sparse.get(r_list[0], {}).items() if cs <= c <= ce and v.strip())
            r1_items = sorted((c, v.strip()) for c, v in sparse.get(r_list[1], {}).items() if cs <= c <= ce and v.strip())
            if len(r0_items) >= 2 and _parse_float(r0_items[0][1]) is None:
                pat0 = tuple((c, _parse_float(v) is not None) for c, v in r0_items)
                pat1 = tuple((c, _parse_float(v) is not None) for c, v in r1_items)
                r1_has_num = any(_parse_float(v) is not None for _, v in r1_items)
                if r1_has_num and (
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

        # Lookahead: [Table1, Banner2, Table2] -> attach Banner2 to Table2 instead of Table1
        if up_2p >= 2 and up_num >= 1 and lo_num == 0 and (i + 1) < len(raw_runs):
            nxt2_2p, nxt2_num, nxt2_first_num = _seg_stats(raw_runs[i + 1])
            if nxt2_2p >= 2 and nxt2_num >= 1 and not nxt2_first_num:
                merged.append(cur + list(raw_runs[i + 1]))
                i += 2
                continue

        # Merge headerless numeric continuations OR incomplete banner/header fragments into upper run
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
    is_trunc = _LAST_XLSX_TRUNCATED.get((str(path), actual_sheet), False)
    blocks: list[XlsxBlock] = []
    for cs, ce in runs:
        v_segs = _split_vertical_row_runs(sparse, cs, ce, merges_sheet)
        if len(v_segs) <= 1:
            blk = _build_block_from_sparse(actual_sheet, sparse, cs, ce, merges=merges_sheet)
            if blk is not None:
                blocks.append(blk)
        else:
            for seg_idx, (r_lo, r_hi) in enumerate(v_segs):
                is_last_trunc = is_trunc and (seg_idx == len(v_segs) - 1)
                sub_cols = sorted({
                    c for rno in range(r_lo, r_hi + 1)
                    for c, v in sparse.get(rno, {}).items()
                    if cs <= c <= ce and v.strip()
                })
                if not sub_cols:
                    continue
                sub_runs: list[tuple[int, int]] = []
                srs = sprev = sub_cols[0]
                for sc in sub_cols[1:]:
                    if sc > sprev + 1:
                        sub_runs.append((srs, sprev))
                        srs = sc
                    sprev = sc
                sub_runs.append((srs, sprev))
                # Only split horizontally within a vertical segment if EVERY sub-run is a full >=2-col numeric table
                # (prevents cleaving a 1-col row-key column A from values C:J across a spacer column B!)
                if len(sub_runs) > 1 and not all(
                    (sce - scs + 1) >= 2
                    and any(
                        _parse_float(v) is not None
                        for rno in range(r_lo, r_hi + 1)
                        for c, v in sparse.get(rno, {}).items()
                        if scs <= c <= sce
                    )
                    for scs, sce in sub_runs
                ):
                    sub_runs = [(sub_cols[0], sub_cols[-1])]
                if len(sub_runs) > 1:
                    seg_sparse = {rno: sparse[rno] for rno in range(r_lo, r_hi + 1) if rno in sparse}
                    for scs, sce in sub_runs:
                        inner_segs = _split_vertical_row_runs(seg_sparse, scs, sce, merges_sheet) or [(r_lo, r_hi)]
                        for i_idx, (ir_lo, ir_hi) in enumerate(inner_segs):
                            rm_eff = None if (is_last_trunc and i_idx == len(inner_segs) - 1) else ir_hi
                            blk = _build_block_from_sparse(
                                actual_sheet, sparse, scs, sce, row_min=ir_lo, row_max=rm_eff, merges=merges_sheet
                            )
                            if blk is not None:
                                blocks.append(blk)
                else:
                    scs, sce = sub_runs[0]
                    rm_eff = None if is_last_trunc else r_hi
                    blk = _build_block_from_sparse(
                        actual_sheet, sparse, scs, sce, row_min=r_lo, row_max=rm_eff, merges=merges_sheet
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


def _split_col_list(spec: str, table: TableData) -> list[str]:
    """Split comma-separated column selectors while preserving exact headers containing commas (e.g. 'Cu(1,1,1)')."""
    s = (spec or "").strip()
    if not s:
        return []
    # Exact or case-insensitive / column-letter match on the full unsplit string wins first!
    exact_res = _resolve_col_selector(s, table)
    if exact_res in table.columns:
        return [exact_res]
    # Also support splitting while keeping balanced parentheses intact (e.g. "Cu(1,1,1), Ag(1,0,0)")
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in s:
        if ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            tok = "".join(cur).strip()
            if tok:
                parts.append(_resolve_col_selector(tok, table))
            cur = []
        else:
            cur.append(ch)
    tok = "".join(cur).strip()
    if tok:
        parts.append(_resolve_col_selector(tok, table))
    return parts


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
                blank_header_cols=set(blk.blank_header_cols),
                shared_y_label=blk.shared_y_label,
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
            blank_header_cols=set(chosen.blank_header_cols),
            shared_y_label=chosen.shared_y_label,
        )

    raw_bytes = path.read_bytes()
    raw: Optional[str] = None
    for enc in ("utf-8-sig", "gb18030", "cp1252", "latin-1"):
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
    if suffix == ".csv":
        first_line = next((ln for ln in raw.splitlines() if ln.strip()), "")
        if "," not in first_line and ";" in first_line:
            delimiter = ";"
    reader = csv.reader(io.StringIO(raw, newline=""), delimiter=delimiter)
    raw_hdr = next(reader, None) or []
    hdr_stripped = [str(c or "").strip() for c in raw_hdr]
    hdr_counts: dict[str, int] = {}
    for hc in hdr_stripped:
        if hc:
            hdr_counts[hc] = hdr_counts.get(hc, 0) + 1
    cols = []
    col_letters: dict[str, str] = {}
    blank_hdr_cols: set[str] = set()
    for c_i, hc in enumerate(hdr_stripped):
        cref = _idx_to_col_ref(c_i)
        if not hc:
            cname = f"col_{cref}"
            blank_hdr_cols.add(cname)
        elif hdr_counts.get(hc, 0) > 1:
            cname = f"{hc} ({cref})"
        else:
            cname = hc
        cols.append(cname)
        col_letters[cname] = cref
    rows = []
    for r_idx, raw_vals in enumerate(reader, 1):
        row = {"_row_idx": str(r_idx)}
        for c_i, cname in enumerate(cols):
            row[cname] = str(raw_vals[c_i]).strip() if c_i < len(raw_vals) and raw_vals[c_i] is not None else ""
        if any(row.get(c, "") for c in cols):
            rows.append(row)
    return TableData(
        data_id=data_id,
        path=path,
        columns=cols,
        rows=rows,
        col_letters=col_letters,
        blank_header_cols=blank_hdr_cols,
    )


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
    s = str(val).strip().replace(",", "").replace("−", "-").replace("–", "-")
    if not s:
        return None
    # Strip trailing percentage sign ("91.6%" -> "91.6") and extract leading mean from "91.6 ± 1.2" / "-135 +/- -9.5"
    m_pm = re.match(r"^\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(?:±|\+/-)\s*[+-]?\d", s)
    if m_pm:
        s = m_pm.group(1)
    elif s.endswith("%"):
        s = s[:-1].strip()
    try:
        f = float(s)
        return None if math.isnan(f) or math.isinf(f) else f
    except ValueError:
        return None


def _nice_axis_bounds(
    lo_val: float,
    hi_val: float,
    include_zero: bool = True,
    *,
    cap_100_pct: bool = False,
) -> tuple[float, float, list[float]]:
    if include_zero:
        lo_val = min(0.0, lo_val)
        hi_val = max(0.0, hi_val)
    span = hi_val - lo_val
    if span <= 1e-30:
        span = abs(hi_val) if abs(hi_val) > 1e-30 else 1.0
        hi_val = lo_val + span
    # Add headroom & footroom so marks/whiskers never jam flush against the top or X-axis line
    if not include_zero:
        hi_padded = hi_val + span * 0.16
        if hi_val <= 0.0:
            hi_padded = min(0.0, hi_padded)
    else:
        hi_padded = hi_val + span * 0.16 if hi_val > 0 else hi_val
    if cap_100_pct and 50.0 <= hi_val <= 100.0:
        hi_padded = min(hi_padded, 100.0)
    if not include_zero:
        lo_padded = lo_val - span * 0.14
        if lo_val >= 0.0:
            lo_padded = max(0.0, lo_padded)
    else:
        lo_padded = lo_val - span * 0.16 if lo_val < 0 else lo_val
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
    if cap_100_pct and 50.0 <= hi_val <= 100.0 and y_max > 100.0 and (100.0 - y_min) % step < 1e-6:
        y_max = 100.0
    ticks: list[float] = []
    cur = y_min
    for _ in range(20):
        if cur > y_max + step * 1e-6:
            break
        ticks.append(0.0 if abs(cur) < step * 1e-9 else float(f"{cur:.10g}"))
        cur += step
    return y_min, y_max, ticks


def _uniform_decimal_places(vals: list[float]) -> Optional[int]:
    """Return consistent decimal places (1 or 2) when numeric X ticks have fractional steps like 0.05."""
    if len(vals) < 2:
        return None
    if any(0.0 < abs(v) < 1e-3 for v in vals):
        return None
    max_dec = 0
    for v in vals:
        s = f"{v:.4f}".rstrip("0").rstrip(".")
        if "." in s:
            max_dec = max(max_dec, len(s.split(".", 1)[1]))
    if 1 <= max_dec <= 2:
        return max_dec
    return None


def _format_pow10_x_ticks(keys: list[str]) -> Optional[list[str]]:
    """If >=3 strictly positive numeric keys span >=2.5 decades and are exact powers of 10, format as 10^{k}."""
    if len(keys) < 3:
        return None
    exps: list[int] = []
    pos_vs: list[float] = []
    for k in keys:
        fv = _parse_float(k)
        if fv is None or not math.isfinite(fv) or fv <= 0.0:
            return None
        lv = math.log10(fv)
        ex = round(lv)
        if abs(lv - ex) > 1e-4:
            return None
        exps.append(ex)
        pos_vs.append(fv)
    if max(pos_vs) / min(pos_vs) < 300.0:
        return None
    return [f"10^{{{f'−{abs(e)}' if e < 0 else str(e)}}}" for e in exps]


def _nice_log_axis_bounds(lo_val: float, hi_val: float) -> tuple[float, float, list[float]]:
    """Compute decade-aligned positive log10 axis bounds and major ticks (10^k) with clean bottom/top breathing room."""
    lo_pos = max(lo_val, 1e-12)
    hi_pos = max(hi_val, lo_pos * 1.1)
    e_lo = math.floor(math.log10(lo_pos * 0.72))
    e_hi = math.ceil(math.log10(hi_pos * 1.55))
    if e_hi <= e_lo:
        e_hi = e_lo + 1
    ticks = [10.0 ** e for e in range(e_lo, e_hi + 1)]
    return 10.0 ** e_lo, 10.0 ** e_hi, ticks


def _format_num(v: float) -> str:
    if not math.isfinite(v):
        return str(v)
    if v == 0.0 or abs(v) < 1e-15:
        return "0"
    av = abs(v)
    if av >= 1e5 or av < 1e-3:
        s = f"{v:.1e}"
        mant, exp_p = s.split("e")
        if mant.endswith(".0"):
            mant = mant[:-2]
        return f"{mant}e{int(exp_p)}"
    if abs(v - round(v)) < 1e-6 and av >= 1.0:
        return str(int(round(v)))
    if av >= 100.0:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    if av >= 0.1:
        return f"{v:.2f}".rstrip("0").rstrip(".")
    if av >= 0.01:
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _minus_typographic(s: str) -> str:
    """Replace leading ASCII hyphen on negative numeric strings with true Unicode minus (−)."""
    if s.startswith("-") and len(s) > 1 and (s[1].isdigit() or s[1] == "."):
        return "−" + s[1:]
    return s


def _format_tick_val(v: float, is_log: bool = False) -> str:
    if is_log and v > 0:
        exp = round(math.log10(v))
        if abs(math.log10(v) - exp) < 1e-4:
            exp_s = f"−{abs(exp)}" if exp < 0 else str(exp)
            return f"10^{{{exp_s}}}"
    return _minus_typographic(_format_num(v))


def _render_series_marker_svg(
    mark_id: str,
    cls: str,
    attrs_str: str,
    px: float,
    py: float,
    fill_hex: str,
    shape_idx: int,
    r_pt: float = 2.35,
    fill_opacity: float = 1.0,
) -> str:
    """Render a borderless (stroke='none') CNS solid geometric marker cycling ● ■ ◆ ▲ across series."""
    op_attr = f' fill-opacity="{fill_opacity:.2f}"' if fill_opacity < 0.995 else ""
    kind = shape_idx % 4
    if kind == 1:
        hs = r_pt * 0.88
        return (
            f'      <rect id="{_esc(mark_id)}" class="{cls}" {attrs_str} '
            f'x="{_f(px - hs)}" y="{_f(py - hs)}" width="{_f(2.0 * hs)}" height="{_f(2.0 * hs)}" '
            f'fill="{_esc(fill_hex)}"{op_attr} stroke="none"/>'
        )
    if kind == 2:
        rd = r_pt * 1.18
        pts = f"{_f(px)},{_f(py - rd)} {_f(px + rd)},{_f(py)} {_f(px)},{_f(py + rd)} {_f(px - rd)},{_f(py)}"
        return (
            f'      <polygon id="{_esc(mark_id)}" class="{cls}" {attrs_str} '
            f'points="{pts}" fill="{_esc(fill_hex)}"{op_attr} stroke="none"/>'
        )
    if kind == 3:
        # Exact centroid y = ((py - rt) + (py + 0.5*rt) + (py + 0.5*rt)) / 3 = py for geometric DT4 readback
        rt = r_pt * 1.24
        hw = rt * 0.88
        pts = f"{_f(px)},{_f(py - rt)} {_f(px + hw)},{_f(py + 0.5 * rt)} {_f(px - hw)},{_f(py + 0.5 * rt)}"
        return (
            f'      <polygon id="{_esc(mark_id)}" class="{cls}" {attrs_str} '
            f'points="{pts}" fill="{_esc(fill_hex)}"{op_attr} stroke="none"/>'
        )
    return (
        f'      <circle id="{_esc(mark_id)}" class="{cls}" {attrs_str} '
        f'cx="{_f(px)}" cy="{_f(py)}" r="{_f(r_pt)}" fill="{_esc(fill_hex)}"{op_attr} stroke="none"/>'
    )


def _render_legend_swatch_svg(chart: str, cur_x: float, leg_y: float, col_hex: str, shape_idx: int) -> tuple[list[str], float]:
    """Render CNS borderless legend glyph: —●—/—■—/—◆—/—▲— for line, ●/■/◆/▲ for scatter, flat swatch for bar/box."""
    ym = leg_y + 3.4
    kind = shape_idx % 4
    if chart == "line":
        cx = cur_x + 7.0
        parts = [
            f'          <line x1="{_f(cur_x)}" y1="{_f(ym)}" x2="{_f(cur_x + 14.0)}" y2="{_f(ym)}" '
            f'stroke="{_esc(col_hex)}" stroke-width="1.15" stroke-linecap="round"/>',
        ]
        r_m = 2.05
        if kind == 1:
            hs = r_m * 0.88
            parts.append(f'          <rect x="{_f(cx - hs)}" y="{_f(ym - hs)}" width="{_f(2.0 * hs)}" height="{_f(2.0 * hs)}" fill="{_esc(col_hex)}" stroke="none"/>')
        elif kind == 2:
            rd = r_m * 1.18
            pts = f"{_f(cx)},{_f(ym - rd)} {_f(cx + rd)},{_f(ym)} {_f(cx)},{_f(ym + rd)} {_f(cx - rd)},{_f(ym)}"
            parts.append(f'          <polygon points="{pts}" fill="{_esc(col_hex)}" stroke="none"/>')
        elif kind == 3:
            rt = r_m * 1.24
            hw = rt * 0.88
            pts = f"{_f(cx)},{_f(ym - rt)} {_f(cx + hw)},{_f(ym + 0.5 * rt)} {_f(cx - hw)},{_f(ym + 0.5 * rt)}"
            parts.append(f'          <polygon points="{pts}" fill="{_esc(col_hex)}" stroke="none"/>')
        else:
            parts.append(f'          <circle cx="{_f(cx)}" cy="{_f(ym)}" r="{_f(r_m)}" fill="{_esc(col_hex)}" stroke="none"/>')
        return parts, 17.5
    if chart == "scatter":
        cx = cur_x + 3.2
        r_m = 2.25
        if kind == 1:
            hs = r_m * 0.88
            el = f'          <rect x="{_f(cx - hs)}" y="{_f(ym - hs)}" width="{_f(2.0 * hs)}" height="{_f(2.0 * hs)}" fill="{_esc(col_hex)}" stroke="none"/>'
        elif kind == 2:
            rd = r_m * 1.18
            pts = f"{_f(cx)},{_f(ym - rd)} {_f(cx + rd)},{_f(ym)} {_f(cx)},{_f(ym + rd)} {_f(cx - rd)},{_f(ym)}"
            el = f'          <polygon points="{pts}" fill="{_esc(col_hex)}" stroke="none"/>'
        elif kind == 3:
            rt = r_m * 1.24
            hw = rt * 0.88
            pts = f"{_f(cx)},{_f(ym - rt)} {_f(cx + hw)},{_f(ym + 0.5 * rt)} {_f(cx - hw)},{_f(ym + 0.5 * rt)}"
            el = f'          <polygon points="{pts}" fill="{_esc(col_hex)}" stroke="none"/>'
        else:
            el = f'          <circle cx="{_f(cx)}" cy="{_f(ym)}" r="{_f(r_m)}" fill="{_esc(col_hex)}" stroke="none"/>'
        return [el], 9.5
    return [
        f'          <rect x="{_f(cur_x)}" y="{_f(leg_y + 0.6)}" width="7.20" height="5.60" '
        f'rx="0.80" fill="{_esc(col_hex)}" stroke="none"/>'
    ], 10.0


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _linear_ols(xs: list[float], ys: list[float]) -> Optional[tuple[float, float, float]]:
    """Return (slope, intercept, r_squared) via deterministic ordinary least squares."""
    n = min(len(xs), len(ys))
    if n < 2:
        return None
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    sxx = sum((x - mx) ** 2 for x in xs[:n])
    syy = sum((y - my) ** 2 for y in ys[:n])
    if sxx <= 1e-12:
        return None
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = 1.0 if syy <= 1e-12 else max(0.0, min(1.0, (sxy * sxy) / (sxx * syy)))
    return slope, intercept, r2


def _heatmap_color(val: float, v_min: float, v_max: float) -> tuple[str, str]:
    """Return (fill_hex, contrasting_text_hex) using a refined Nature/CNS editorial sequential or diverging ramp."""
    if v_min < 0.0 < v_max:
        v_abs = max(abs(v_min), abs(v_max)) or 1.0
        t = max(-1.0, min(1.0, val / v_abs))
        base = (248, 249, 250)
        end = (201, 74, 56) if t >= 0 else (59, 110, 165)
        w = abs(t)
        r = int(round(base[0] * (1.0 - w) + end[0] * w))
        g = int(round(base[1] * (1.0 - w) + end[1] * w))
        b = int(round(base[2] * (1.0 - w) + end[2] * w))
    else:
        t = max(0.0, min(1.0, (val - v_min) / ((v_max - v_min) or 1.0)))
        stops = [
            (0.0, (250, 251, 253)),
            (0.35, (184, 214, 236)),
            (0.70, (46, 109, 164)),
            (1.0, (19, 54, 92)),
        ]
        r, g, b = stops[-1][1]
        for i in range(len(stops) - 1):
            t0, c0 = stops[i]
            t1, c1 = stops[i + 1]
            if t0 <= t <= t1:
                w = (t - t0) / ((t1 - t0) or 1.0)
                r = int(round(c0[0] * (1.0 - w) + c1[0] * w))
                g = int(round(c0[1] * (1.0 - w) + c1[1] * w))
                b = int(round(c0[2] * (1.0 - w) + c1[2] * w))
                break
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return f"#{r:02X}{g:02X}{b:02X}", ("#FFFFFF" if lum < 142.0 else "#111827")


def _parse_ref_lines(spec: str) -> list[tuple[float, str]]:
    """Parse comma-separated reference line spec like '1.0:Baseline,2.5:Cutoff' into [(val, label)]."""
    if not (spec or "").strip():
        return []
    out: list[tuple[float, str]] = []
    for raw_part in str(spec).split(","):
        part = raw_part.strip()
        if not part:
            continue
        if ":" in part:
            v_s, lbl = part.split(":", 1)
            lbl = lbl.strip()
        else:
            v_s, lbl = part, ""
        fv = _parse_float(v_s)
        if fv is not None:
            out.append((fv, lbl))
    return out


def _mean_sd(vals: list[float]) -> tuple[float, float]:
    """Compute arithmetic mean and sample standard deviation (ddof=1) for replicate bar plots."""
    if not vals:
        return 0.0, 0.0
    m = sum(vals) / len(vals)
    if len(vals) < 2:
        return m, 0.0
    var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1)
    return m, math.sqrt(max(0.0, var))


def _detect_bar_replicates(
    pspec: PanelSpec,
    table: TableData,
    x_col: str,
    y_cols: list[str],
    err_cols: list[str],
    is_log: bool,
) -> tuple[bool, list[str]]:
    """Single-source-of-truth detector for replicate-dot bar mode (chart=bar, no err=, dup x keys, replicates!=none)."""
    if pspec.chart.lower() != "bar" or err_cols or getattr(pspec, "replicates", "").lower() == "none":
        return False, []
    raw_keys = [
        rw.get(x_col, "").strip()
        for rw in table.rows
        if rw.get(x_col, "").strip()
        and any((lambda fv: fv is not None and (not is_log or fv > 0))(_parse_float(rw.get(yc, ""))) for yc in y_cols)
    ]
    groups_order: list[str] = []
    seen_g: set[str] = set()
    for k in raw_keys:
        if k not in seen_g:
            seen_g.add(k)
            groups_order.append(k)
    if len(groups_order) < len(raw_keys):
        return True, groups_order
    return False, []


_SCI_SUB_SKIP = {
    "is", "in", "of", "by", "to", "at", "on", "no", "as", "or", "an", "if",
    "the", "for", "per", "vs", "and", "not", "all", "new", "old", "raw",
    "log", "col", "row", "val", "err", "std", "avg", "max", "min", "sum",
    "set", "key", "cat", "grp", "idx", "num", "pct", "rel", "abs", "net",
    "sub", "sup", "top", "bot", "pre", "mid", "low", "run", "exp", "fig",
    "tab", "bar", "box", "fit", "day", "hrs", "sec", "age", "sex",
}


def _format_sci_label(raw: str) -> str:
    """Turn underscore scientific column identifiers (e.g. FE_Oxygenates, j_NH3) into clean sub/superscript notation."""
    if not raw:
        return ""
    s = raw.strip().replace("_to_", " / ")
    # Preserve already-braced _{...} / ^{...} notation AND convert FE_Oxygenates / j_NH3 -> FE_{Oxygenates} / j_{NH3}
    s = re.sub(r"_\{([^}]+)\}", r"<SUB>{\1}", s)
    s = re.sub(r"\^\{([^}]+)\}", r"<SUP>{\1}", s)

    def _sub_repl(m: re.Match[str]) -> str:
        lead, tail = m.group(1), m.group(2)
        if lead.lower() in _SCI_SUB_SKIP:
            return m.group(0)
        if lead.isupper() or len(lead) == 1 or any(ch.isdigit() for ch in tail) or (tail[0].isupper()):
            return f"{lead}<SUB>{{{tail}}}"
        return m.group(0)

    s = re.sub(r"\b([A-Za-z]{1,3})_([A-Za-z0-9]+)\b", _sub_repl, s)
    s = s.replace("_", " ").replace("<SUB>", "_").replace("<SUP>", "^")
    return s


def _wrap_chart_lines(text: str, max_w: float, font_pt: float, *, bold: bool = True, max_lines: int = 2) -> list[str]:
    """Wrap chart titles / axis labels / category ticks ONLY when exceeding `max_w` (zero change when already fitting)."""
    s = (text or "").strip()
    if not s or max_w <= 12.0:
        return [s] if s else []
    plain = re.sub(r"[_^]\{([^}]*)\}", r"\1", s)
    if measure_text_pt(plain, font_pt, bold=bold) <= max_w:
        return [s]
    words = s.split()
    if len(words) < 2:
        # Try splitting on / or - for compound category labels (e.g. "Ni(OH)x/Cu")
        parts = [p for p in re.split(r"(?<=[/\-])", s) if p]
        if len(parts) < 2:
            return [s]
        words = parts
        joiner = ""
    else:
        joiner = " "
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur}{joiner}{w}"
        cand_plain = re.sub(r"[_^]\{([^}]*)\}", r"\1", cand)
        if measure_text_pt(cand_plain, font_pt, bold=bold) <= max_w or len(lines) + 1 >= max_lines:
            cur = cand
        else:
            lines.append(cur.strip())
            cur = w
    if cur.strip():
        lines.append(cur.strip())
    return lines or [s]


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
# SVG panel renderers (bar, line, hbar, scatter, heatmap, box + log scale)
# ---------------------------------------------------------------------------

def _render_hbar_panel_svg(
    placed_panel: PlacedPanel,
    data_spec: DataSpec,
    table: TableData,
    x_col: str,
    y_cols: list[str],
    err_cols: list[str],
    title_raw: str,
    cat_axis_label: str,
    val_axis_label: str,
    font_stack: str,
    color_map: Optional[dict[str, str]] = None,
    axis_override: Optional[tuple[float, float, list[float]]] = None,
    panel_label_upper: bool = False,
) -> BoundPanel:
    """Render a horizontal bar chart (categories on Y-axis, values + error bars on X-axis)."""
    pspec = placed_panel.spec
    r = placed_panel.rect
    letter = placed_panel.letter
    is_log = (pspec.scale.lower() == "log")

    if len(y_cols) == 1:
        categories = [
            row.get(x_col, "")
            for row in table.rows
            if row.get(x_col, "")
            and (lambda fv: fv is not None and (not is_log or fv > 0))(_parse_float(row.get(y_cols[0], "")))
        ]
        cmap = color_map if color_map is not None else build_color_map(categories)
    else:
        categories = list(y_cols)
        cmap = color_map if color_map is not None else build_color_map(categories)

    all_vals: list[float] = []
    all_hi: list[float] = []
    all_lo: list[float] = []
    expected_marks = 0
    expected_err_bars = 0
    for row in table.rows:
        for s_idx, yc in enumerate(y_cols):
            fv = _parse_float(row.get(yc, ""))
            if fv is None or (is_log and fv <= 0):
                continue
            expected_marks += 1
            ev = 0.0
            if s_idx < len(err_cols):
                ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                if ev_raw is not None and ev_raw != 0:
                    ev = abs(ev_raw)
                    expected_err_bars += 1
            all_vals.append(fv)
            all_hi.append(fv + abs(ev))
            all_lo.append(fv - abs(ev))

    hbar_vlines = _parse_ref_lines(getattr(pspec, "vline", ""))
    for rv, _ in hbar_vlines:
        if not is_log or rv > 0:
            all_lo.append(rv)
            all_hi.append(rv)

    if not all_vals:
        all_lo, all_hi = [0.0], [1.0]
    if is_log and any(v > 0 for v in all_vals):
        pos_lo = min([v for v in all_lo if v > 0] + [v for v in all_vals if v > 0])
        pos_hi = max(all_hi)
        x_min, x_max, ticks = _nice_log_axis_bounds(pos_lo, pos_hi)
    elif (
        axis_override is not None
        and axis_override[2]
        and min(all_lo) >= float(axis_override[0]) - 1e-6
        and max(all_hi) <= float(axis_override[1]) + 1e-6
    ):
        x_min, x_max, ticks = float(axis_override[0]), float(axis_override[1]), list(axis_override[2])
        is_log = False
    else:
        is_pct_axis = ("%" in (val_axis_label or "")) or ("%" in (data_spec.unit or ""))
        x_min, x_max, ticks = _nice_axis_bounds(
            min(all_lo), max(all_hi), include_zero=True, cap_100_pct=is_pct_axis,
        )
        is_log = False

    is_compact = r.w < 245.0
    tick_font = 6.5 if is_compact else 6.8
    leg_font = 6.5 if is_compact else 6.8
    axis_font = 7.4 if is_compact else 7.8
    row_keys = [row.get(x_col, f"r{i + 1}") for i, row in enumerate(table.rows)]
    max_cat_w = max((measure_text_pt(k, tick_font, bold=True) for k in row_keys), default=28.0)
    pad_left = min(118.0, max(48.0, max_cat_w + (24.0 if cat_axis_label else 12.0)))
    pad_right = 26.0
    leg_rows = 1 if (categories and len(y_cols) > 1) else 0
    if leg_rows:
        sim_x = r.x + pad_left
        max_leg_x = r.x2 - 12.0
        for cat in categories:
            item_w = 10.0 + measure_text_pt(_format_sci_label(cat), leg_font) + 12.0
            if sim_x + item_w > max_leg_x and sim_x > r.x + pad_left + 1.0:
                leg_rows += 1
                sim_x = r.x + pad_left
            sim_x += item_w
    title_lines_hb = _wrap_chart_lines(title_raw, max(80.0, r.w - 22.0), 8.2, bold=True, max_lines=2)
    title_extra_hb = max(0, len(title_lines_hb) - 1) * 9.5
    legend_h = (16.0 + max(0, leg_rows - 1) * 12.0) if leg_rows else 0.0
    pad_top = 24.0 + title_extra_hb + legend_h
    pad_bottom = 32.0
    plot_x1 = r.x + pad_left
    plot_x2 = r.x2 - pad_right
    plot_y1 = r.y + pad_top
    plot_y2 = r.y2 - pad_bottom
    plot_w = max(40.0, plot_x2 - plot_x1)
    plot_h = max(36.0, plot_y2 - plot_y1)
    if plot_y2 - plot_y1 < 36.0:
        plot_y2 = plot_y1 + plot_h
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    if is_log:
        log_min = math.log10(max(x_min, 1e-12))
        log_max = math.log10(max(x_max, x_min * 10.0))
        log_span = (log_max - log_min) or 1.0

        def x_to_pt(v: float) -> float:
            lv = math.log10(max(v, x_min))
            return plot_x1 + ((lv - log_min) / log_span) * plot_w
    else:
        x_span = (x_max - x_min) or 1.0

        def x_to_pt(v: float) -> float:
            return plot_x1 + ((v - x_min) / x_span) * plot_w

    zero_val = x_min if is_log else min(x_max, max(x_min, 0.0))
    zero_x_pt = x_to_pt(zero_val)
    scale_attr = ' data-x-scale="log"' if is_log else ""

    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="hbar" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" '
        f'data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="{_esc(",".join(err_cols))}" '
        f'data-x-min="{_f_num(x_min)}" data-x-max="{_f_num(x_max)}" '
        f'data-plot-x1="{_f(plot_x1)}" data-plot-x2="{_f(plot_x2)}" data-zero-x="{_f(zero_x_pt)}"{scale_attr} '
        f'data-y-min="{_f_num(x_min)}" data-y-max="{_f_num(x_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-expected-marks="{expected_marks}" data-expected-err-bars="{expected_err_bars}" '
        f'data-expected-legend="{len(categories) if len(y_cols) > 1 else 0}">',
        f'      <rect id="box-panel-{_esc(letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" fill="none" stroke="none"/>',
        "      "
        + _render_multiline_text(
            f"letter-panel-{letter}", [letter.upper() if panel_label_upper else letter], r.x + 2.0, r.y + 12.0, 12.0,
            font_stack, 10.5, "#000000", anchor="start", all_bold=True, css_class="panel-letter",
        ),
        "      "
        + _render_multiline_text(
            f"title-panel-{letter}", title_lines_hb, r.x + 16.0, r.y + 11.5, 9.5,
            font_stack, 8.2, "#111827", anchor="start", all_bold=True, css_class="panel-title",
        ),
    ]

    if categories and len(y_cols) > 1:
        leg_y = r.y + 21.0 + title_extra_hb
        cur_x = plot_x1
        max_leg_x = r.x2 - 12.0
        out.append(f'      <g id="legend-panel-{_esc(letter)}" class="data-legend" data-panel="{_esc(letter)}">')
        for c_idx, cat in enumerate(categories):
            col_hex = cmap[cat]
            disp_cat = _format_sci_label(cat)
            sw_els, sw_adv = _render_legend_swatch_svg("hbar", cur_x, leg_y, col_hex, c_idx)
            item_w = sw_adv + measure_text_pt(disp_cat, leg_font) + 12.0
            if cur_x + item_w > max_leg_x and cur_x > plot_x1 + 1.0:
                cur_x = plot_x1
                leg_y += 12.0
                sw_els, sw_adv = _render_legend_swatch_svg("hbar", cur_x, leg_y, col_hex, c_idx)
            out.append(
                f'        <g id="legend-item-{_esc(letter)}-{c_idx}" class="data-legend-item" '
                f'data-panel="{_esc(letter)}" data-category="{_esc(cat)}" data-color="{_esc(col_hex)}">'
            )
            out.extend(sw_els)
            out.append(
                "          "
                + _render_multiline_text(
                    f"legend-cat-{letter}-{c_idx}", [disp_cat], cur_x + sw_adv, leg_y + 5.7, 8.5,
                    font_stack, leg_font, "#1F2937", anchor="start",
                )
            )
            out.append("        </g>")
            cur_x += item_w
        out.append("      </g>")

    # Clean CNS outward X ticks (zero background gridline clutter)
    for t_idx, tv in enumerate(ticks):
        tx = x_to_pt(tv)
        if tx < plot_x1 - 0.5 or tx > plot_x2 + 0.5:
            continue
        out.append(
            f'      <line id="tick-x-{_esc(letter)}-{t_idx}" x1="{_f(tx)}" y1="{_f(plot_y2)}" '
            f'x2="{_f(tx)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
        )
        out.append(
            "      "
            + _render_multiline_text(
                f"xtick-lbl-{letter}-{t_idx}", [_format_tick_val(tv, is_log=is_log)],
                tx, plot_y2 + 11.0, 8.5, font_stack, tick_font, "#1F2937", anchor="middle",
            )
        )

    out.append(
        f'      <line id="axis-y-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y1)}" '
        f'x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#111827" stroke-width="0.65" stroke-linecap="square"/>'
    )
    out.append(
        f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" '
        f'x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#111827" stroke-width="0.65" stroke-linecap="square"/>'
    )
    if not is_log and x_min < 0.0 < x_max:
        out.append(
            f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(zero_x_pt)}" y1="{_f(plot_y1)}" '
            f'x2="{_f(zero_x_pt)}" y2="{_f(plot_y2)}" stroke="#64748B" stroke-width="0.60" stroke-dasharray="3,2"/>'
        )
    for r_idx, (rv, rlbl) in enumerate(hbar_vlines):
        if is_log and rv <= 0:
            continue
        vx_p = x_to_pt(rv)
        if plot_x1 - 0.5 <= vx_p <= plot_x2 + 0.5:
            out.append(
                f'      <line id="vline-{_esc(letter)}-{r_idx}" class="ref-line ref-vline" '
                f'x1="{_f(vx_p)}" y1="{_f(plot_y1)}" x2="{_f(vx_p)}" y2="{_f(plot_y2)}" '
                f'stroke="#475569" stroke-width="0.75" stroke-dasharray="3.5,2.5"/>'
            )
            if rlbl:
                rlbl_w = measure_text_pt(rlbl, 6.2)
                if vx_p + 3.0 + rlbl_w > plot_x2:
                    vl_x, vl_anc = max(plot_x1 + 2.0, vx_p - 3.0), "end"
                else:
                    vl_x, vl_anc = vx_p + 3.0, "start"
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"vline-lbl-{letter}-{r_idx}", [rlbl], vl_x,
                        plot_y1 + 8.0, 7.5, font_stack, 6.2, "#334155", anchor=vl_anc,
                    )
                )

    if val_axis_label:
        out.append(
            "      "
            + _render_multiline_text(
                f"xlabel-{letter}", [val_axis_label], 0.5 * (plot_x1 + plot_x2), r.y2 - 4.5,
                9.0, font_stack, axis_font, "#111827", anchor="middle", all_bold=True,
            )
        )
    if cat_axis_label:
        yl_x = max(r.x + 10.5, plot_x1 - max_cat_w - 13.5)
        yl_y = 0.5 * (plot_y1 + plot_y2)
        out.append(f'      <g transform="rotate(-90 {_f(yl_x)} {_f(yl_y)})">')
        out.append(
            "        "
            + _render_multiline_text(
                f"ylabel-{letter}", [cat_axis_label], yl_x, yl_y, 9.0,
                font_stack, axis_font, "#111827", anchor="middle", all_bold=True,
            )
        )
        out.append("      </g>")

    n_rows = len(table.rows)
    if n_rows > 0:
        n_series = max(1, len(y_cols))
        slot_h = plot_h / n_rows
        group_h = slot_h * 0.64
        bar_h = min(24.0, group_h / n_series)
        for r_i, row in enumerate(table.rows):
            row_idx = row.get("_row_idx", str(r_i + 1))
            key_val = row.get(x_col, f"r{row_idx}")
            slot_cy = plot_y1 + (r_i + 0.5) * slot_h
            out.append(
                f'      <line id="tick-y-{_esc(letter)}-{r_i}" x1="{_f(plot_x1 - 2.6)}" y1="{_f(slot_cy)}" '
                f'x2="{_f(plot_x1)}" y2="{_f(slot_cy)}" stroke="#111827" stroke-width="0.60"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"ytick-lbl-{letter}-{r_i}", [key_val], plot_x1 - 5.5, slot_cy + 2.3,
                    8.5, font_stack, tick_font, "#111827", anchor="end", all_bold=True,
                )
            )
            for s_i, yc in enumerate(y_cols):
                fv = _parse_float(row.get(yc, ""))
                if fv is None or (is_log and fv <= 0):
                    continue
                ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                cat_key = key_val if n_series == 1 else yc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[0])
                by = slot_cy - (bar_h * n_series) * 0.5 + s_i * bar_h
                val_x = x_to_pt(fv)
                bx = min(val_x, zero_x_pt)
                bw = max(0.5, abs(val_x - zero_x_pt))
                mark_id = f"mark-{letter}-r{row_idx}" if n_series == 1 else f"mark-{letter}-s{s_i}-r{row_idx}"
                ev_mag = abs(ev) if ev is not None else None
                err_attr = f' data-err="{_f_num(ev_mag)}"' if ev_mag is not None else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark hbar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(fv)}"{err_attr} '
                    f'x="{_f(bx)}" y="{_f(by)}" width="{_f(bw)}" height="{_f(bar_h)}" rx="1.00" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.90" stroke="#1E293B" stroke-width="0.55"/>'
                )
                right_tip = bx + bw
                left_tip = bx
                eb_cy = by + bar_h * 0.5
                if ev_mag is not None and ev_mag > 0:
                    eb_x1 = x_to_pt(max(x_min, fv - ev_mag))
                    eb_x2 = x_to_pt(min(x_max, fv + ev_mag))
                    cap = min(2.8, bar_h * 0.24)
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev_mag)}" '
                        f'x1="{_f(eb_x1)}" y1="{_f(eb_cy)}" x2="{_f(eb_x2)}" y2="{_f(eb_cy)}" '
                        f'stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line id="errcap-l-{_esc(mark_id)}" x1="{_f(eb_x1)}" y1="{_f(eb_cy - cap)}" '
                        f'x2="{_f(eb_x1)}" y2="{_f(eb_cy + cap)}" stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line id="errcap-r-{_esc(mark_id)}" x1="{_f(eb_x2)}" y1="{_f(eb_cy - cap)}" '
                        f'x2="{_f(eb_x2)}" y2="{_f(eb_cy + cap)}" stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    right_tip = max(right_tip, eb_x2)
                    left_tip = min(left_tip, eb_x1)
                val_str_hb = _minus_typographic(_format_num(fv))
                if fv < 0:
                    est_w_hb = measure_text_pt(val_str_hb, 6.4, bold=True)
                    if left_tip - 3.5 - est_w_hb < plot_x1 + 2.0:
                        lbl_x = plot_x1 + 2.0
                        lbl_anchor = "start"
                    else:
                        lbl_x = left_tip - 3.5
                        lbl_anchor = "end"
                else:
                    lbl_x = min(r.x2 - 4.0, right_tip + 3.5)
                    lbl_anchor = "start"
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}", [val_str_hb], lbl_x, eb_cy + 2.2,
                        7.8, font_stack, 6.4, "#111827", anchor=lbl_anchor, all_bold=True,
                        css_class="bar-value-label",
                    )
                )

    out.append("    </g>")
    return BoundPanel(
        panel=placed_panel,
        data_spec=data_spec,
        table=table,
        color_map=cmap,
        svg_fragment="\n".join(out),
        y_min=x_min,
        y_max=x_max,
        plot_rect=plot_rect,
        y_ticks=list(ticks),
        x_min=x_min,
        x_max=x_max,
        x_ticks=list(ticks),
        y_scale="linear",
        x_scale=("log" if is_log else "linear"),
    )


def _render_heatmap_panel_svg(
    placed_panel: PlacedPanel,
    data_spec: DataSpec,
    table: TableData,
    x_col: str,
    y_cols: list[str],
    title_raw: str,
    x_axis_label: str,
    y_axis_label: str,
    font_stack: str,
    panel_label_upper: bool = False,
) -> BoundPanel:
    """Render a matrix heatmap with luminance-aware cell labels and right-side continuous colorbar."""
    pspec = placed_panel.spec
    r = placed_panel.rect
    letter = placed_panel.letter
    row_keys = [row.get(x_col, f"r{i + 1}") for i, row in enumerate(table.rows)]
    all_vals: list[float] = []
    expected_marks = 0
    for row in table.rows:
        for yc in y_cols:
            fv = _parse_float(row.get(yc, ""))
            if fv is not None:
                all_vals.append(fv)
                expected_marks += 1
    v_min = min(all_vals) if all_vals else 0.0
    v_max = max(all_vals) if all_vals else 1.0
    if abs(v_max - v_min) < 1e-9:
        v_max = v_min + 1.0

    is_compact = r.w < 245.0
    tick_font = 6.5 if is_compact else 6.8
    axis_font = 7.4 if is_compact else 7.8
    title_lines_hm = _wrap_chart_lines(title_raw, max(80.0, r.w - 22.0), 8.2, bold=True, max_lines=2)
    title_extra_hm = max(0, len(title_lines_hm) - 1) * 9.5
    max_row_w = max((measure_text_pt(k, tick_font, bold=True) for k in row_keys), default=28.0)
    pad_left = min(108.0, max(48.0, max_row_w + (24.0 if y_axis_label else 12.0)))
    pad_right = 44.0
    pad_top = 24.0 + title_extra_hm
    est_cell_w = max(20.0, (r.w - pad_left - pad_right) / max(1, len(y_cols)))
    hm_col_wrapped = [
        _wrap_chart_lines(_format_sci_label(yc), max(22.0, est_cell_w * 0.94), tick_font, bold=True, max_lines=2)
        for yc in y_cols
    ]
    hm_max_xlines = max((len(ls) for ls in hm_col_wrapped), default=1)
    hm_needs_tilt = any(
        len(ls) == 1 and measure_text_pt(re.sub(r"[_^]\{([^}]*)\}", r"\1", ls[0]), tick_font, bold=True) > est_cell_w * 0.94
        for ls in hm_col_wrapped
    )
    pad_bottom = 33.0 + (12.0 if hm_needs_tilt else (max(0, hm_max_xlines - 1) * 8.5))
    plot_x1 = r.x + pad_left
    plot_x2 = r.x2 - pad_right
    plot_y1 = r.y + pad_top
    plot_y2 = r.y2 - pad_bottom
    plot_w = max(40.0, plot_x2 - plot_x1)
    plot_h = max(36.0, plot_y2 - plot_y1)
    if plot_y2 - plot_y1 < 36.0:
        plot_y2 = plot_y1 + plot_h
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="heatmap" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" '
        f'data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="" '
        f'data-v-min="{_f_num(v_min)}" data-v-max="{_f_num(v_max)}" '
        f'data-y-min="{_f_num(v_min)}" data-y-max="{_f_num(v_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-expected-marks="{expected_marks}" data-expected-err-bars="0" data-expected-legend="0">',
        f'      <rect id="box-panel-{_esc(letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" fill="none" stroke="none"/>',
        "      "
        + _render_multiline_text(
            f"letter-panel-{letter}", [letter.upper() if panel_label_upper else letter], r.x + 2.0, r.y + 12.0, 12.0,
            font_stack, 10.5, "#000000", anchor="start", all_bold=True, css_class="panel-letter",
        ),
        "      "
        + _render_multiline_text(
            f"title-panel-{letter}", title_lines_hm, r.x + 16.0, r.y + 11.5, 9.5,
            font_stack, 8.2, "#111827", anchor="start", all_bold=True, css_class="panel-title",
        ),
    ]

    n_rows = max(1, len(table.rows))
    n_cols = max(1, len(y_cols))
    cell_w = plot_w / n_cols
    cell_h = plot_h / n_rows

    for r_i, row in enumerate(table.rows):
        row_idx = row.get("_row_idx", str(r_i + 1))
        key_val = row.get(x_col, f"r{row_idx}")
        cy_top = plot_y1 + r_i * cell_h
        out.append(
            "      "
            + _render_multiline_text(
                f"ytick-lbl-{letter}-{r_i}", [key_val], plot_x1 - 5.0, cy_top + cell_h * 0.5 + 2.2,
                8.5, font_stack, tick_font, "#111827", anchor="end", all_bold=True,
            )
        )
        for c_i, yc in enumerate(y_cols):
            fv = _parse_float(row.get(yc, ""))
            if fv is None:
                continue
            cx_left = plot_x1 + c_i * cell_w
            fill_hex, txt_hex = _heatmap_color(fv, v_min, v_max)
            mark_id = f"mark-{letter}-s{c_i}-r{row_idx}"
            out.append(
                f'      <rect id="{_esc(mark_id)}" class="data-mark heatmap-mark" '
                f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                f'data-key="{_esc(key_val)}" data-category="{_esc(yc)}" data-col="{_esc(yc)}" '
                f'data-value="{_f_num(fv)}" x="{_f(cx_left)}" y="{_f(cy_top)}" '
                f'width="{_f(cell_w)}" height="{_f(cell_h)}" fill="{_esc(fill_hex)}" '
                f'stroke="#FFFFFF" stroke-width="0.55"/>'
            )
            if cell_w >= 18.0 and cell_h >= 10.0:
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}", [_minus_typographic(_format_num(fv))],
                        cx_left + cell_w * 0.5, cy_top + cell_h * 0.5 + 2.1,
                        7.8, font_stack, min(6.5, max(5.4, cell_h * 0.36)), txt_hex,
                        anchor="middle", all_bold=True, css_class="heatmap-value-label",
                    )
                )

    for c_i, yc in enumerate(y_cols):
        cx_mid = plot_x1 + (c_i + 0.5) * cell_w
        xl_lines = hm_col_wrapped[c_i] if c_i < len(hm_col_wrapped) else [_format_sci_label(yc)]
        if hm_needs_tilt:
            out.append(f'      <g transform="rotate(-28 {_f(cx_mid)} {_f(plot_y2 + 9.5)})">')
            out.append(
                "        "
                + _render_multiline_text(
                    f"xtick-lbl-{letter}-{c_i}", [_format_sci_label(yc)],
                    cx_mid, plot_y2 + 9.5, 8.2, font_stack, tick_font, "#111827", anchor="end", all_bold=True,
                )
            )
            out.append("      </g>")
        else:
            out.append(
                "      "
                + _render_multiline_text(
                    f"xtick-lbl-{letter}-{c_i}", xl_lines,
                    cx_mid, plot_y2 + 11.2, 8.2, font_stack, tick_font, "#111827", anchor="middle", all_bold=True,
                )
            )

    out.append(
        f'      <rect id="frame-heatmap-{_esc(letter)}" x="{_f(plot_x1)}" y="{_f(plot_y1)}" '
        f'width="{_f(plot_w)}" height="{_f(plot_h)}" fill="none" stroke="#111827" stroke-width="0.65"/>'
    )

    # Continuous vertical colorbar on the right (strictly symmetric around 0 for diverging ramps!)
    cb_x = plot_x2 + 9.0
    cb_w = 7.5
    n_steps = 16
    step_h = plot_h / n_steps
    is_diverging = (v_min < 0.0 < v_max)
    cb_lo = -max(abs(v_min), abs(v_max)) if is_diverging else v_min
    cb_hi = max(abs(v_min), abs(v_max)) if is_diverging else v_max
    cb_mid = 0.0 if is_diverging else 0.5 * (v_min + v_max)
    out.append(f'      <g id="colorbar-panel-{_esc(letter)}" class="data-colorbar" data-panel="{_esc(letter)}">')
    for k in range(n_steps):
        frac = 1.0 - (k + 0.5) / n_steps
        val_k = cb_lo + frac * (cb_hi - cb_lo)
        c_hex, _ = _heatmap_color(val_k, v_min, v_max)
        out.append(
            f'        <rect x="{_f(cb_x)}" y="{_f(plot_y1 + k * step_h)}" width="{_f(cb_w)}" '
            f'height="{_f(step_h + 0.3)}" fill="{_esc(c_hex)}" stroke="none"/>'
        )
    out.append(
        f'        <rect x="{_f(cb_x)}" y="{_f(plot_y1)}" width="{_f(cb_w)}" height="{_f(plot_h)}" '
        f'fill="none" stroke="#334155" stroke-width="0.55"/>'
    )
    for t_i, (tv, ty) in enumerate([(cb_hi, plot_y1 + 4.5), (cb_mid, 0.5 * (plot_y1 + plot_y2) + 2.0), (cb_lo, plot_y2)]):
        out.append(
            "        "
            + _render_multiline_text(
                f"cbtick-{letter}-{t_i}", [_minus_typographic(_format_num(tv))], cb_x + cb_w + 3.5, ty,
                7.8, font_stack, 6.2, "#1F2937", anchor="start",
            )
        )
    out.append("      </g>")

    if x_axis_label:
        out.append(
            "      "
            + _render_multiline_text(
                f"xlabel-{letter}", [x_axis_label], 0.5 * (plot_x1 + plot_x2), r.y2 - 4.5,
                9.0, font_stack, axis_font, "#111827", anchor="middle", all_bold=True,
            )
        )
    if y_axis_label:
        yl_x = max(r.x + 10.5, plot_x1 - max_row_w - 13.5)
        yl_y = 0.5 * (plot_y1 + plot_y2)
        out.append(f'      <g transform="rotate(-90 {_f(yl_x)} {_f(yl_y)})">')
        out.append(
            "        "
            + _render_multiline_text(
                f"ylabel-{letter}", [y_axis_label], yl_x, yl_y, 9.0,
                font_stack, axis_font, "#111827", anchor="middle", all_bold=True,
            )
        )
        out.append("      </g>")

    out.append("    </g>")
    return BoundPanel(
        panel=placed_panel,
        data_spec=data_spec,
        table=table,
        color_map={},
        svg_fragment="\n".join(out),
        y_min=v_min,
        y_max=v_max,
        plot_rect=plot_rect,
        y_ticks=[v_min, 0.5 * (v_min + v_max), v_max],
    )


def render_data_panel_svg(
    placed_panel: PlacedPanel,
    data_spec: DataSpec,
    table: TableData,
    font_family: str = "Arial",
    color_map: Optional[dict[str, str]] = None,
    axis_override: Optional[tuple[float, float, list[float]]] = None,
    panel_label_upper: bool = False,
) -> BoundPanel:
    """Render a publication-grade bar, line, hbar, scatter, heatmap, or box SVG panel inside `placed_panel.rect`."""
    pspec = placed_panel.spec
    r = placed_panel.rect
    letter = placed_panel.letter
    font_stack = _font_stack(font_family)
    chart = pspec.chart.lower()
    is_log = (pspec.scale.lower() == "log")

    x_col = _resolve_col_selector(pspec.x or data_spec.key or (table.columns[0] if table.columns else ""), table)
    y_spec = pspec.y or data_spec.value or (table.columns[1] if len(table.columns) > 1 else "")
    y_cols = _split_col_list(y_spec, table)
    err_spec = pspec.err or data_spec.err
    err_cols = _split_col_list(err_spec, table) if err_spec else []

    title_raw = pspec.title or (
        f"{_format_sci_label(pspec.unit or table.shared_y_label or y_spec)} by {_format_axis_label(x_col)}"
        if (pspec.unit or table.shared_y_label or y_spec)
        else placed_panel.title
    )
    # Strip redundant leading "Panel b:" / "Panel B." prefix since panel letter is already drawn beside title
    title_raw = re.sub(rf"^\s*panel\s+{re.escape(letter)}\s*[:.\-–—]\s*", "", title_raw, flags=re.IGNORECASE).strip()

    # Compose semantic Y-axis label: prefer explicit ylabel, then multi-row shared_y_label, then column + unit
    explicit_ylabel = (pspec.ylabel or data_spec.ylabel).strip()
    unit_raw = (pspec.unit or data_spec.unit).strip()
    _pure_unit_re = re.compile(
        r"^(?:%|wt%|vol%|at%|a\.u\.|arb\.\s*units?|ppm|ppb|pH|(?:\S+\s*(?:mg|g|kg|mol|mmol|cm|mm|m|L|mL|s|min|h|K|°C|V|mV|A|mA|μA|uA|W|mW|Hz|eV|Pa|bar)(?:\s*[-−^]?\s*\d+)?\s*)+)$",
        re.IGNORECASE,
    )
    if explicit_ylabel:
        y_axis_label = _format_axis_label(explicit_ylabel)
    elif table.shared_y_label and (not unit_raw or _pure_unit_re.match(unit_raw)):
        if unit_raw and unit_raw.lower() not in table.shared_y_label.lower():
            y_axis_label = _format_axis_label(f"{table.shared_y_label} ({unit_raw})")
        else:
            y_axis_label = _format_axis_label(table.shared_y_label)
    elif unit_raw and y_cols and _pure_unit_re.match(unit_raw):
        y_base = y_cols[0].strip()
        y_base_clean = re.sub(r"\s*\([^)]*\)\s*$", "", y_base).strip()
        if y_base_clean and y_base_clean.lower() != unit_raw.lower() and not re.match(r"^[A-Z]{1,2}$", y_base_clean):
            y_axis_label = _format_axis_label(f"{y_base_clean} ({unit_raw})")
        else:
            y_axis_label = _format_axis_label(unit_raw)
    else:
        y_axis_label = _format_axis_label(unit_raw or table.shared_y_label or (y_cols[0] if y_cols else ""))

    # Compose semantic X-axis label: if x_col came from a blank Excel header cell (e.g. "G"),
    # fall back cleanly to explicit xlabel or legend title instead of printing raw column letter "G".
    explicit_xlabel = (pspec.xlabel or data_spec.xlabel).strip()
    if explicit_xlabel:
        x_axis_label = _format_axis_label(explicit_xlabel)
    elif x_col in table.blank_header_cols:
        leg_fallback = re.sub(r"\s*\([^)]*\)\s*$", "", (data_spec.legend or "").strip()).strip()
        x_axis_label = _format_axis_label(leg_fallback or x_col)
    else:
        x_axis_label = _format_axis_label(x_col)

    if chart == "hbar":
        cat_lbl = explicit_ylabel if explicit_ylabel else x_axis_label
        val_lbl = explicit_xlabel if explicit_xlabel else y_axis_label
        return _render_hbar_panel_svg(
            placed_panel, data_spec, table, x_col, y_cols, err_cols,
            title_raw, cat_lbl, val_lbl, font_stack,
            color_map=color_map, axis_override=axis_override,
            panel_label_upper=panel_label_upper,
        )

    if chart == "heatmap":
        hm_xlabel = explicit_xlabel if explicit_xlabel else (data_spec.legend.strip() or "Condition")
        hm_ylabel = explicit_ylabel if explicit_ylabel else _format_axis_label(x_col)
        return _render_heatmap_panel_svg(
            placed_panel, data_spec, table, x_col, y_cols,
            title_raw, _format_axis_label(hm_xlabel), _format_axis_label(hm_ylabel), font_stack,
            panel_label_upper=panel_label_upper,
        )

    # Detect replicate-group box/bar plot modes (shared helpers guarantee render/DT4/DT5 parity)
    if chart == "stacked_bar":
        is_log = False
    box_rep_mode = False
    box_groups_order: list[str] = []
    if chart == "box":
        raw_keys = [
            row.get(x_col, "").strip()
            for row in table.rows
            if row.get(x_col, "").strip()
            and any((lambda fv: fv is not None and (not is_log or fv > 0))(_parse_float(row.get(yc, ""))) for yc in y_cols)
        ]
        seen_bg: set[str] = set()
        for k in raw_keys:
            if k not in seen_bg:
                seen_bg.add(k)
                box_groups_order.append(k)
        box_rep_mode = len(box_groups_order) < len(raw_keys)
    bar_rep_mode, bar_groups_order = _detect_bar_replicates(pspec, table, x_col, y_cols, err_cols, is_log)

    # Legend items: omit redundant single-item legend on single-series line/scatter when no legend title is given,
    # and omit redundant numeric-only bar legend when every bar is already labeled identically on the X-axis.
    if chart in ("bar", "box") and len(y_cols) == 1:
        bar_cats = (
            list(box_groups_order)
            if chart == "box"
            else (
                list(bar_groups_order)
                if bar_rep_mode
                else [
                    row.get(x_col, "")
                    for row in table.rows
                    if row.get(x_col, "")
                    and (lambda fv: fv is not None and (not is_log or fv > 0))(_parse_float(row.get(y_cols[0], "")))
                ]
            )
        )
        cmap = color_map if color_map is not None else build_color_map(bar_cats)
        if chart == "bar" and bar_cats and all(_parse_float(c) is not None for c in bar_cats):
            categories = []
        else:
            categories = bar_cats
    elif chart in ("line", "scatter") and len(y_cols) == 1 and not data_spec.legend.strip():
        categories = []
        cmap = color_map if color_map is not None else build_color_map(list(y_cols))
    else:
        categories = list(y_cols)
        cmap = color_map if color_map is not None else build_color_map(categories)

    # Compute value range and exact expected mark/error-bar counts for disk-truth verification
    all_vals: list[float] = []
    all_hi: list[float] = []
    all_lo: list[float] = []
    expected_marks = 0
    expected_err_bars = 0
    if chart == "stacked_bar":
        for row in table.rows:
            pos_s = 0.0
            neg_s = 0.0
            for yc in y_cols:
                fv = _parse_float(row.get(yc, ""))
                if fv is None:
                    continue
                expected_marks += 1
                all_vals.append(fv)
                if fv >= 0:
                    pos_s += fv
                else:
                    neg_s += fv
            all_hi.append(pos_s)
            all_lo.append(neg_s)
    elif chart == "bar" and bar_rep_mode:
        for gk in bar_groups_order:
            for yc in y_cols:
                g_vals = [
                    fv for rw in table.rows
                    if rw.get(x_col, "").strip() == gk
                    for fv in [_parse_float(rw.get(yc, ""))]
                    if fv is not None and (not is_log or fv > 0)
                ]
                if not g_vals:
                    continue
                expected_marks += 1
                m_v, sd_v = _mean_sd(g_vals)
                if sd_v > 0:
                    expected_err_bars += 1
                all_vals.append(m_v)
                all_hi.append(max(m_v + sd_v, max(g_vals)))
                all_lo.append(min(m_v - sd_v, min(g_vals)))
                all_lo.append(min(g_vals))
    else:
        for row in table.rows:
            xv_sc = _parse_float(row.get(x_col, "")) if chart == "scatter" else 0.0
            if chart == "scatter" and xv_sc is None:
                continue
            for s_idx, yc in enumerate(y_cols):
                fv = _parse_float(row.get(yc, ""))
                if fv is None or (is_log and fv <= 0):
                    continue
                expected_marks += 1
                ev = 0.0
                if s_idx < len(err_cols):
                    ev_raw = _parse_float(row.get(err_cols[s_idx], ""))
                    if ev_raw is not None and ev_raw != 0:
                        ev = abs(ev_raw)
                        expected_err_bars += 1
                all_vals.append(fv)
                all_hi.append(fv + abs(ev))
                all_lo.append(fv - abs(ev))
    if chart == "box" and box_rep_mode:
        expected_marks = sum(
            1
            for gk in box_groups_order
            for yc in y_cols
            if any(
                rw.get(x_col, "").strip() == gk
                and (lambda fv: fv is not None and (not is_log or fv > 0))(_parse_float(rw.get(yc, "")))
                for rw in table.rows
            )
        )
        expected_err_bars = 0

    h_ref_lines = _parse_ref_lines(getattr(pspec, "hline", ""))
    v_ref_lines = _parse_ref_lines(getattr(pspec, "vline", ""))
    for rv, _ in h_ref_lines:
        if not is_log or rv > 0:
            all_lo.append(rv)
            all_hi.append(rv)

    if not all_vals:
        all_lo, all_hi = [0.0], [1.0]
    if is_log and any(v > 0 for v in all_vals):
        pos_lo_cands = [v for v in all_lo if v > 0] + [v for v in all_vals if v > 0]
        pos_lo = min(pos_lo_cands)
        pos_hi = max(all_hi)
        y_min, y_max, ticks = _nice_log_axis_bounds(pos_lo, pos_hi)
    elif (
        axis_override is not None
        and axis_override[2]
        and min(all_lo) >= float(axis_override[0]) - 1e-6
        and max(all_hi) <= float(axis_override[1]) + 1e-6
    ):
        y_min, y_max, ticks = float(axis_override[0]), float(axis_override[1]), list(axis_override[2])
        is_log = False
    else:
        is_pct_axis = ("%" in (y_axis_label or "")) or ("%" in (unit_raw or ""))
        y_min, y_max, ticks = _nice_axis_bounds(
            min(all_lo),
            max(all_hi),
            include_zero=(chart in ("bar", "stacked_bar")),
            cap_100_pct=(is_pct_axis and chart in ("line", "bar", "stacked_bar", "scatter")),
        )
        is_log = False
    y_span = (y_max - y_min) or 1.0

    # Pre-compute legend row count and generous CNS typography spacing
    is_compact = r.w < 245.0
    tick_font = 6.5 if is_compact else 6.8
    leg_font = 6.5 if is_compact else 6.8
    axis_font = 7.4 if is_compact else 7.8
    max_ytick_w = max((measure_text_pt(_format_tick_val(tv, is_log=is_log), tick_font) for tv in ticks), default=12.0)
    pad_left = max(38.0, 25.0 + max_ytick_w + 9.0)
    pad_right = 16.0
    leg_title = data_spec.legend.strip() if (chart in ("bar", "box") and len(y_cols) == 1) else ""
    leg_rows = 0
    swatch_step = 17.5 if chart == "line" else (9.5 if chart == "scatter" else 10.0)
    if categories:
        leg_rows = 1
        sim_x = r.x + pad_left
        if leg_title:
            sim_x += measure_text_pt(f"{leg_title}:", leg_font, bold=True) + 8.0
        max_leg_x = r.x2 - 12.0
        for cat in categories:
            disp_cat = _format_sci_label(cat) if (chart not in ("bar", "box") or len(y_cols) > 1) else cat
            item_w = swatch_step + measure_text_pt(disp_cat, leg_font) + 12.0
            if sim_x + item_w > max_leg_x and sim_x > r.x + pad_left + 1.0:
                leg_rows += 1
                sim_x = r.x + pad_left
            sim_x += item_w
    title_lines_main = _wrap_chart_lines(title_raw, max(80.0, r.w - 22.0), 8.2, bold=True, max_lines=2)
    title_extra_main = max(0, len(title_lines_main) - 1) * 9.5
    legend_h = (15.0 + max(0, leg_rows - 1) * 12.0) if categories else 0.0
    extra_top_lbl = 8.0 if chart == "stacked_bar" else (5.0 if (chart == "bar" and bar_rep_mode) else 0.0)
    pad_top = 22.0 + title_extra_main + legend_h + extra_top_lbl
    # Pre-check category X-tick wrapping/tilt for bar/box so colliding category ticks never overlap (VE5)
    cat_xtick_wrapped: list[list[str]] = []
    cat_xtick_disp: list[str] = []
    cat_xtick_tilt = False
    pad_bottom = 32.0
    if chart in ("bar", "stacked_bar", "box") and table.rows:
        est_pw = max(40.0, (r.x2 - pad_right) - (r.x + pad_left))
        raw_cat_keys = (
            list(box_groups_order)
            if (chart == "box" and box_rep_mode)
            else (
                list(bar_groups_order)
                if (chart == "bar" and bar_rep_mode)
                else [row.get(x_col, f"r{i + 1}") for i, row in enumerate(table.rows)]
            )
        )
        pow10_bar = _format_pow10_x_ticks(raw_cat_keys)
        cat_keys_chk = pow10_bar if pow10_bar is not None else [_minus_typographic(ck) for ck in raw_cat_keys]
        cat_xtick_disp = list(cat_keys_chk)
        est_slot = est_pw / max(1, len(cat_keys_chk))
        cat_xtick_wrapped = [
            [ck] if pow10_bar is not None else _wrap_chart_lines(ck, max(18.0, est_slot * 0.92), tick_font, bold=True, max_lines=2)
            for ck in cat_keys_chk
        ]
        max_cat_xlines = max((len(ls) for ls in cat_xtick_wrapped), default=1)
        cat_xtick_tilt = any(
            len(ls) == 1 and measure_text_pt(re.sub(r"[_^]\{([^}]*)\}", r"\1", ls[0]), tick_font, bold=True) > est_slot * 0.94
            for ls in cat_xtick_wrapped
        )
        if cat_xtick_tilt:
            pad_bottom += 12.0
        elif max_cat_xlines > 1:
            pad_bottom += (max_cat_xlines - 1) * 8.5
    plot_x1 = r.x + pad_left
    plot_x2 = r.x2 - pad_right
    plot_y1 = r.y + pad_top
    plot_y2 = r.y2 - pad_bottom
    plot_w = max(40.0, plot_x2 - plot_x1)
    plot_h = max(36.0, plot_y2 - plot_y1)
    if plot_y2 - plot_y1 < 36.0:
        plot_y2 = plot_y1 + plot_h
    # Give sparse full-width log/single-series panels balanced Nature/Science aspect ratio (~2.4:1) instead of 5:1 strips
    if chart in ("line", "scatter") and len(y_cols) == 1 and len(table.rows) <= 6 and plot_w > plot_h * 2.85:
        target_pw = max(230.0, plot_h * 2.55)
        if target_pw < plot_w - 20.0:
            inset_h = (plot_w - target_pw) * 0.5
            plot_x1 = max(r.x + pad_left, plot_x1 + inset_h)
            plot_x2 = plot_x1 + target_pw
            plot_w = target_pw
    plot_rect = Rect(plot_x1, plot_y1, plot_w, plot_h)

    if is_log:
        log_ymin = math.log10(max(y_min, 1e-12))
        log_ymax = math.log10(max(y_max, y_min * 10.0))
        log_yspan = (log_ymax - log_ymin) or 1.0

        def y_to_pt(v: float) -> float:
            lv = math.log10(max(v, y_min))
            return plot_y2 - ((lv - log_ymin) / log_yspan) * plot_h
    else:
        def y_to_pt(v: float) -> float:
            return plot_y2 - ((v - y_min) / y_span) * plot_h

    zero_val = y_min if is_log else min(y_max, max(y_min, 0.0))
    zero_y_pt = y_to_pt(zero_val)
    extra_panel_attrs = ""
    if is_log:
        extra_panel_attrs += ' data-y-scale="log"'
    if chart == "box" and box_rep_mode:
        extra_panel_attrs += ' data-box-mode="replicates"'
    if chart == "bar" and bar_rep_mode:
        extra_panel_attrs += ' data-bar-mode="replicates"'
    scatter_x_bounds: Optional[tuple[float, float, list[float]]] = None
    if chart == "scatter" and table.rows:
        _sc_xs = [v for v in (_parse_float(rw.get(x_col, "")) for rw in table.rows) if v is not None]
        for rv, _ in v_ref_lines:
            _sc_xs.append(rv)
        if _sc_xs:
            scatter_x_bounds = _nice_axis_bounds(min(_sc_xs), max(_sc_xs), include_zero=False)
            extra_panel_attrs += (
                f' data-x-min="{_f_num(scatter_x_bounds[0])}" data-x-max="{_f_num(scatter_x_bounds[1])}" '
                f'data-plot-x1="{_f(plot_x1)}" data-plot-x2="{_f(plot_x2)}"'
            )

    out: list[str] = [
        f'    <g id="panel-{_esc(letter)}" class="data-panel" data-kind="panel" '
        f'data-panel-id="{_esc(pspec.id)}" data-chart="{_esc(chart)}" data-table="{_esc(table.data_id)}" '
        f'data-source-file="{_esc(data_spec.file)}" data-x-col="{_esc(x_col)}" '
        f'data-y-cols="{_esc(",".join(y_cols))}" data-err-cols="{_esc("" if chart == "stacked_bar" else ",".join(err_cols))}" '
        f'data-y-min="{_f_num(y_min)}" data-y-max="{_f_num(y_max)}" '
        f'data-plot-y1="{_f(plot_y1)}" data-plot-y2="{_f(plot_y2)}" '
        f'data-zero-y="{_f(zero_y_pt)}"{extra_panel_attrs} '
        f'data-expected-marks="{expected_marks}" data-expected-err-bars="{expected_err_bars}" '
        f'data-expected-legend="{len(categories)}">',
        f'      <rect id="box-panel-{_esc(letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" fill="none" stroke="none"/>',
        "      "
        + _render_multiline_text(
            f"letter-panel-{letter}",
            [letter.upper() if panel_label_upper else letter],
            r.x + 2.0,
            r.y + 12.0,
            12.0,
            font_stack,
            10.5,
            "#000000",
            anchor="start",
            all_bold=True,
            css_class="panel-letter",
        ),
        "      "
        + _render_multiline_text(
            f"title-panel-{letter}",
            title_lines_main,
            r.x + 16.0,
            r.y + 11.5,
            9.5,
            font_stack,
            8.2,
            "#111827",
            anchor="start",
            all_bold=True,
            css_class="panel-title",
        ),
    ]

    # Borderless CNS legend strip cleanly above the plot area (—●—/—■—/—◆—/—▲— for lines, flat swatches for bars)
    if categories:
        leg_y = r.y + 21.0 + title_extra_main
        leg_title_disp = data_spec.legend.strip() if (chart in ("bar", "box") and len(y_cols) == 1) else ""
        cur_x = plot_x1
        out.append(f'      <g id="legend-panel-{_esc(letter)}" class="data-legend" data-panel="{_esc(letter)}">')
        if leg_title_disp:
            out.append(
                "        "
                + _render_multiline_text(
                    f"legend-title-{letter}",
                    [f"{leg_title_disp}:"],
                    cur_x,
                    leg_y + 5.7,
                    8.5,
                    font_stack,
                    leg_font,
                    "#334155",
                    anchor="start",
                    all_bold=True,
                )
            )
            cur_x += measure_text_pt(f"{leg_title_disp}:", leg_font, bold=True) + 8.0
        max_leg_x = r.x2 - 12.0
        for c_idx, cat in enumerate(categories):
            col_hex = cmap[cat]
            disp_cat = _format_sci_label(cat) if (chart not in ("bar", "box") or len(y_cols) > 1) else cat
            sw_els, sw_adv = _render_legend_swatch_svg(chart, cur_x, leg_y, col_hex, c_idx)
            item_w = sw_adv + measure_text_pt(disp_cat, leg_font) + 12.0
            if cur_x + item_w > max_leg_x and cur_x > plot_x1 + 1.0:
                cur_x = plot_x1
                leg_y += 12.0
                sw_els, sw_adv = _render_legend_swatch_svg(chart, cur_x, leg_y, col_hex, c_idx)
            out.append(
                f'        <g id="legend-item-{_esc(letter)}-{c_idx}" class="data-legend-item" '
                f'data-panel="{_esc(letter)}" data-category="{_esc(cat)}" data-color="{_esc(col_hex)}">'
            )
            out.extend(sw_els)
            out.append(
                "          "
                + _render_multiline_text(
                    f"legend-cat-{letter}-{c_idx}",
                    [disp_cat],
                    cur_x + sw_adv,
                    leg_y + 5.7,
                    8.5,
                    font_stack,
                    leg_font,
                    "#1F2937",
                    anchor="start",
                )
            )
            out.append("        </g>")
            cur_x += item_w
        out.append("      </g>")

    # Clean CNS outward Y ticks + crisp logarithmic minor decade ticks (2..9 x 10^k) when scale=log!
    for t_idx, tv in enumerate(ticks):
        ty = y_to_pt(tv)
        if ty < plot_y1 - 0.5 or ty > plot_y2 + 0.5:
            continue
        out.append(
            f'      <line id="tick-y-{_esc(letter)}-{t_idx}" x1="{_f(plot_x1 - 2.8)}" y1="{_f(ty)}" '
            f'x2="{_f(plot_x1)}" y2="{_f(ty)}" stroke="#111827" stroke-width="0.62"/>'
        )
        out.append(
            "      "
            + _render_multiline_text(
                f"ytick-lbl-{letter}-{t_idx}",
                [_format_tick_val(tv, is_log=is_log)],
                plot_x1 - 5.2,
                ty + tick_font * 0.35,
                8.5,
                font_stack,
                tick_font,
                "#1F2937",
                anchor="end",
            )
        )
    if is_log and len(ticks) >= 2:
        m_idx = 0
        for d_i in range(len(ticks) - 1):
            base_v = ticks[d_i]
            if base_v <= 0:
                continue
            for mult in (2, 3, 4, 5, 6, 7, 8, 9):
                mv = base_v * mult
                if mv >= y_max:
                    break
                mty = y_to_pt(mv)
                if plot_y1 + 0.5 < mty < plot_y2 - 0.5:
                    out.append(
                        f'      <line id="mtick-y-{_esc(letter)}-{m_idx}" class="log-minor-tick" '
                        f'x1="{_f(plot_x1 - 1.55)}" y1="{_f(mty)}" x2="{_f(plot_x1)}" y2="{_f(mty)}" '
                        f'stroke="#475569" stroke-width="0.58"/>'
                    )
                    m_idx += 1

    # Hairline L-shaped axes (+ subtle dashed y=0 line when crossing zero)
    out.append(
        f'      <line id="axis-y-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y1)}" '
        f'x2="{_f(plot_x1)}" y2="{_f(plot_y2)}" stroke="#111827" stroke-width="0.65" stroke-linecap="square"/>'
    )
    out.append(
        f'      <line id="axis-x-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(plot_y2)}" '
        f'x2="{_f(plot_x2)}" y2="{_f(plot_y2)}" stroke="#111827" stroke-width="0.65" stroke-linecap="square"/>'
    )
    if y_min < 0.0 < y_max:
        out.append(
            f'      <line id="axis-zero-{_esc(letter)}" x1="{_f(plot_x1)}" y1="{_f(zero_y_pt)}" '
            f'x2="{_f(plot_x2)}" y2="{_f(zero_y_pt)}" stroke="#64748B" stroke-width="0.60" stroke-dasharray="3,2"/>'
        )

    # Authoritative CNS axis titles (7.8 pt / 7.4 pt compact; gently fit or wrap very long rotated Y labels to plot height)
    if y_axis_label:
        yl_font = axis_font
        yl_lines = [y_axis_label]
        yl_w_est = measure_text_pt(re.sub(r"[_^]\{([^}]*)\}", r"\1", y_axis_label), yl_font, bold=True)
        if yl_w_est > plot_h * 1.06:
            yl_font = max(6.4, axis_font * (plot_h * 1.06 / yl_w_est))
            if measure_text_pt(re.sub(r"[_^]\{([^}]*)\}", r"\1", y_axis_label), yl_font, bold=True) > plot_h * 1.12:
                yl_lines = _wrap_chart_lines(y_axis_label, max(45.0, plot_h * 1.06), yl_font, bold=True, max_lines=2)
        yl_x = max(r.x + (13.0 if len(yl_lines) > 1 else 10.5), plot_x1 - 5.2 - max_ytick_w - 9.5)
        yl_y = 0.5 * (plot_y1 + plot_y2)
        yl_base_y = yl_y - (4.2 if len(yl_lines) > 1 else 0.0)
        out.append(f'      <g transform="rotate(-90 {_f(yl_x)} {_f(yl_y)})">')
        out.append(
            "        "
            + _render_multiline_text(
                f"ylabel-{letter}",
                yl_lines,
                yl_x,
                yl_base_y,
                8.4,
                font_stack,
                yl_font,
                "#111827",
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
                r.y2 - 4.5,
                9.0,
                font_stack,
                axis_font,
                "#111827",
                anchor="middle",
                all_bold=True,
            )
        )

    # Data marks
    n_rows = len(table.rows)
    if chart == "stacked_bar" and n_rows > 0:
        slot_w = plot_w / n_rows
        bar_w = min(42.0, slot_w * 0.62)
        zero_y = y_to_pt(min(y_max, max(y_min, 0.0)))
        for r_i, row in enumerate(table.rows):
            row_idx = row.get("_row_idx", str(r_i + 1))
            key_val = row.get(x_col, f"r{row_idx}")
            disp_key_b = cat_xtick_disp[r_i] if r_i < len(cat_xtick_disp) else _minus_typographic(key_val)
            slot_cx = plot_x1 + (r_i + 0.5) * slot_w
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{r_i}" x1="{_f(slot_cx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(slot_cx)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
            )
            xl_lines_b = cat_xtick_wrapped[r_i] if r_i < len(cat_xtick_wrapped) else [disp_key_b]
            if cat_xtick_tilt:
                out.append(f'      <g transform="rotate(-28 {_f(slot_cx)} {_f(plot_y2 + 9.5)})">')
                out.append(
                    "        "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{r_i}", [disp_key_b], slot_cx, plot_y2 + 9.5,
                        8.2, font_stack, tick_font, "#111827", anchor="end", all_bold=True,
                    )
                )
                out.append("      </g>")
            else:
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{r_i}", xl_lines_b, slot_cx, plot_y2 + 11.2,
                        8.2, font_stack, tick_font, "#111827", anchor="middle", all_bold=True,
                    )
                )
            bx = slot_cx - bar_w * 0.5
            pos_acc = 0.0
            neg_acc = 0.0
            for s_i, yc in enumerate(y_cols):
                fv = _parse_float(row.get(yc, ""))
                if fv is None:
                    continue
                fill_hex = cmap.get(yc, DATA_PALETTE[s_i % len(DATA_PALETTE)])
                if fv >= 0:
                    y_bot = y_to_pt(pos_acc)
                    pos_acc += fv
                    y_top = y_to_pt(pos_acc)
                    bh = max(0.5, y_bot - y_top)
                    by = y_bot - bh
                else:
                    y_top = y_to_pt(neg_acc)
                    neg_acc += fv
                    y_bot = y_to_pt(neg_acc)
                    bh = max(0.5, y_bot - y_top)
                    by = y_top
                mark_id = f"mark-{letter}-s{s_i}-r{row_idx}"
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark stacked-bar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(yc)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(fv)}" x="{_f(bx)}" y="{_f(by)}" width="{_f(bar_w)}" height="{_f(bh)}" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.92" stroke="#FFFFFF" stroke-width="0.60"/>'
                )
                if bh >= 11.0 and abs(fv) > 0:
                    val_seg = _minus_typographic(_format_num(fv))
                    if measure_text_pt(val_seg, 5.8, bold=True) <= bar_w - 3.0:
                        hx = fill_hex.lstrip("#")
                        lum = 0.299 * int(hx[0:2], 16) + 0.587 * int(hx[2:4], 16) + 0.114 * int(hx[4:6], 16) if len(hx) == 6 else 128
                        seg_tc = "#FFFFFF" if lum < 145 else "#111827"
                        out.append(
                            "      "
                            + _render_multiline_text(
                                f"val-{mark_id}", [val_seg], slot_cx, by + bh * 0.5 + 2.0,
                                7.0, font_stack, 5.8, seg_tc, anchor="middle", all_bold=True,
                            )
                        )
            if pos_acc > 0:
                tot_y = max(plot_y1 - 5.0, y_to_pt(pos_acc) - 3.2)
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-tot-{letter}-r{row_idx}", [_format_num(pos_acc)], slot_cx, tot_y,
                        7.5, font_stack, 6.2, "#111827", anchor="middle", all_bold=True, css_class="bar-value-label",
                    )
                )
    elif chart == "bar" and bar_rep_mode and bar_groups_order:
        n_groups = len(bar_groups_order)
        n_series = max(1, len(y_cols))
        slot_w = plot_w / n_groups
        group_w = slot_w * (0.72 if n_series >= 2 else 0.58)
        bar_w = min(40.0, group_w / n_series)
        zero_y = y_to_pt(y_min if is_log else min(y_max, max(y_min, 0.0)))
        placed_val_boxes = []
        for g_i, g_key in enumerate(bar_groups_order):
            disp_key_b = cat_xtick_disp[g_i] if g_i < len(cat_xtick_disp) else _minus_typographic(g_key)
            slot_cx = plot_x1 + (g_i + 0.5) * slot_w
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{g_i}" x1="{_f(slot_cx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(slot_cx)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
            )
            xl_lines_b = cat_xtick_wrapped[g_i] if g_i < len(cat_xtick_wrapped) else [disp_key_b]
            if cat_xtick_tilt:
                out.append(f'      <g transform="rotate(-28 {_f(slot_cx)} {_f(plot_y2 + 9.5)})">')
                out.append(
                    "        "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{g_i}", [disp_key_b], slot_cx, plot_y2 + 9.5,
                        8.2, font_stack, tick_font, "#111827", anchor="end", all_bold=True,
                    )
                )
                out.append("      </g>")
            else:
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{g_i}", xl_lines_b, slot_cx, plot_y2 + 11.2,
                        8.2, font_stack, tick_font, "#111827", anchor="middle", all_bold=True,
                    )
                )
            for s_i, yc in enumerate(y_cols):
                g_rows = [
                    (rw.get("_row_idx", str(ri + 1)), fv)
                    for ri, rw in enumerate(table.rows)
                    if rw.get(x_col, "").strip() == g_key
                    for fv in [_parse_float(rw.get(yc, ""))]
                    if fv is not None and (not is_log or fv > 0)
                ]
                if not g_rows:
                    continue
                g_vals = [v for _, v in g_rows]
                m_v, sd_v = _mean_sd(g_vals)
                cat_key = g_key if n_series == 1 else yc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[s_i % len(DATA_PALETTE)])
                bx = slot_cx - (bar_w * n_series) * 0.5 + s_i * bar_w
                val_y = y_to_pt(m_v)
                by = min(val_y, zero_y)
                bh = max(0.5, abs(zero_y - val_y))
                mark_id = f"mark-{letter}-g{g_i}" if n_series == 1 else f"mark-{letter}-s{s_i}-g{g_i}"
                err_attr = f' data-err="{_f_num(sd_v)}"' if sd_v > 0 else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark bar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{g_rows[0][0]}" data-source="{_esc(table.data_id)}:r{g_rows[0][0]}" '
                    f'data-key="{_esc(g_key)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(m_v)}"{err_attr} '
                    f'x="{_f(bx)}" y="{_f(by)}" width="{_f(bar_w)}" height="{_f(bh)}" rx="1.00" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.78" stroke="#1E293B" stroke-width="0.55"/>'
                )
                top_label_y = by
                bot_label_y = by + bh
                eb_cx = bx + bar_w * 0.5
                if sd_v > 0:
                    eb_y1 = y_to_pt(min(y_max, m_v + sd_v))
                    eb_y2 = y_to_pt(max(y_min, m_v - sd_v))
                    cap = min(3.2, bar_w * 0.22)
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(g_key)}" data-col="{_esc(yc)}" '
                        f'data-err-col="SD" data-err="{_f_num(sd_v)}" '
                        f'x1="{_f(eb_cx)}" y1="{_f(eb_y1)}" x2="{_f(eb_cx)}" y2="{_f(eb_y2)}" '
                        f'stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(eb_cx - cap)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(eb_cx + cap)}" y2="{_f(eb_y1)}" stroke="#1E293B" stroke-width="0.65" stroke-linecap="square"/>'
                    )
                    out.append(
                        f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(eb_cx - cap)}" y1="{_f(eb_y2)}" '
                        f'x2="{_f(eb_cx + cap)}" y2="{_f(eb_y2)}" stroke="#1E293B" stroke-width="0.65" stroke-linecap="square"/>'
                    )
                    top_label_y = min(top_label_y, eb_y1)
                    bot_label_y = max(bot_label_y, eb_y2)
                n_dots = len(g_vals)
                for d_i, dv in enumerate(sorted(g_vals)):
                    jit = 0.0 if n_dots <= 1 else (((d_i / (n_dots - 1)) - 0.5) * min(bar_w * 0.52, 14.0))
                    dy_pt = y_to_pt(dv)
                    top_label_y = min(top_label_y, dy_pt - 2.2)
                    bot_label_y = max(bot_label_y, dy_pt + 2.2)
                    out.append(
                        f'      <circle id="dot-{_esc(mark_id)}-{d_i}" class="replicate-dot" '
                        f'cx="{_f(eb_cx + jit)}" cy="{_f(dy_pt)}" r="1.85" '
                        f'fill="#FFFFFF" stroke="#0F172A" stroke-width="0.72"/>'
                    )
                val_txt = _minus_typographic(_format_num(m_v))
                val_font = 6.2
                if n_series >= 2:
                    est_vw = measure_text_pt(val_txt, val_font, bold=True)
                    if est_vw > bar_w * 1.05:
                        val_font = max(5.2, round(val_font * (bar_w * 1.05 / max(est_vw, 1.0)), 2))
                val_hw = measure_text_pt(val_txt, val_font, bold=True) * 0.5 + 1.0
                val_lbl_y = (
                    min(plot_y2 - 2.0, bot_label_y + 7.8)
                    if m_v < 0
                    else max(plot_y1 - 3.0, top_label_y - 3.2)
                )
                for _ in range(3):
                    vx1, vx2 = eb_cx - val_hw, eb_cx + val_hw
                    vy1, vy2 = val_lbl_y - val_font, val_lbl_y + 1.2
                    hit_vb = any(
                        not (vx2 < ox1 or vx1 > ox2 or vy2 < oy1 or vy1 > oy2)
                        for ox1, oy1, ox2, oy2 in placed_val_boxes
                    )
                    if not hit_vb:
                        break
                    if m_v < 0:
                        val_lbl_y = min(plot_y2 - 1.5, val_lbl_y + val_font + 1.8)
                    else:
                        val_lbl_y = max(plot_y1 - 4.0, val_lbl_y - (val_font + 1.8))
                placed_val_boxes.append((eb_cx - val_hw, val_lbl_y - val_font, eb_cx + val_hw, val_lbl_y + 1.2))
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}", [val_txt], eb_cx, val_lbl_y,
                        7.8, font_stack, val_font, "#111827", anchor="middle", all_bold=True, css_class="bar-value-label",
                    )
                )
    elif chart == "bar" and n_rows > 0:
        n_series = max(1, len(y_cols))
        slot_w = plot_w / n_rows
        group_w = slot_w * (0.72 if n_series >= 2 else 0.60)
        bar_w = min(40.0, group_w / n_series)
        zero_y = y_to_pt(y_min if is_log else min(y_max, max(y_min, 0.0)))
        placed_val_boxes: list[tuple[float, float, float, float]] = []

        for r_i, row in enumerate(table.rows):
            row_idx = row.get("_row_idx", str(r_i + 1))
            key_val = row.get(x_col, f"r{row_idx}")
            disp_key_b = cat_xtick_disp[r_i] if r_i < len(cat_xtick_disp) else _minus_typographic(key_val)
            slot_cx = plot_x1 + (r_i + 0.5) * slot_w

            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{r_i}" x1="{_f(slot_cx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(slot_cx)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
            )
            xl_lines_b = cat_xtick_wrapped[r_i] if r_i < len(cat_xtick_wrapped) else [disp_key_b]
            if cat_xtick_tilt:
                out.append(f'      <g transform="rotate(-28 {_f(slot_cx)} {_f(plot_y2 + 9.5)})">')
                out.append(
                    "        "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{r_i}",
                        [disp_key_b],
                        slot_cx,
                        plot_y2 + 9.5,
                        8.2,
                        font_stack,
                        tick_font,
                        "#111827",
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
                        xl_lines_b,
                        slot_cx,
                        plot_y2 + 11.2,
                        8.2,
                        font_stack,
                        tick_font,
                        "#111827",
                        anchor="middle",
                        all_bold=True,
                    )
                )

            for s_i, yc in enumerate(y_cols):
                fv = _parse_float(row.get(yc, ""))
                if fv is None or (is_log and fv <= 0):
                    continue
                ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                cat_key = key_val if n_series == 1 else yc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[0])

                bx = slot_cx - (bar_w * n_series) * 0.5 + s_i * bar_w
                val_y = y_to_pt(fv)
                by = min(val_y, zero_y)
                bh = max(0.5, abs(zero_y - val_y))
                mark_id = f"mark-{letter}-r{row_idx}" if n_series == 1 else f"mark-{letter}-s{s_i}-r{row_idx}"
                ev_mag = abs(ev) if ev is not None else None
                err_attr = f' data-err="{_f_num(ev_mag)}"' if ev_mag is not None else ""
                out.append(
                    f'      <rect id="{_esc(mark_id)}" class="data-mark bar-mark" '
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(fv)}"{err_attr} '
                    f'x="{_f(bx)}" y="{_f(by)}" width="{_f(bar_w)}" height="{_f(bh)}" rx="1.00" '
                    f'fill="{_esc(fill_hex)}" fill-opacity="0.90" stroke="#1E293B" stroke-width="0.55"/>'
                )

                top_label_y = by
                bot_label_y = by + bh
                if ev_mag is not None and ev_mag > 0:
                    eb_cx = bx + bar_w * 0.5
                    eb_y1 = y_to_pt(min(y_max, fv + ev_mag))
                    eb_y2 = y_to_pt(max(y_min, fv - ev_mag))
                    cap = min(3.2, bar_w * 0.22)
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev_mag)}" '
                        f'x1="{_f(eb_cx)}" y1="{_f(eb_y1)}" x2="{_f(eb_cx)}" y2="{_f(eb_y2)}" '
                        f'stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(eb_cx - cap)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(eb_cx + cap)}" y2="{_f(eb_y1)}" stroke="#1E293B" stroke-width="0.65" stroke-linecap="square"/>'
                    )
                    out.append(
                        f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(eb_cx - cap)}" y1="{_f(eb_y2)}" '
                        f'x2="{_f(eb_cx + cap)}" y2="{_f(eb_y2)}" stroke="#1E293B" stroke-width="0.65" stroke-linecap="square"/>'
                    )
                    top_label_y = min(top_label_y, eb_y1)
                    bot_label_y = max(bot_label_y, eb_y2)

                val_txt = _minus_typographic(_format_num(fv))
                val_font = 6.3
                if n_series >= 2:
                    est_vw = measure_text_pt(val_txt, val_font, bold=True)
                    if est_vw > bar_w * 1.05:
                        val_font = max(5.2, round(val_font * (bar_w * 1.05 / max(est_vw, 1.0)), 2))
                val_cx = bx + bar_w * 0.5
                val_hw = measure_text_pt(val_txt, val_font, bold=True) * 0.5 + 1.0
                val_lbl_y = (
                    min(plot_y2 - 2.0, bot_label_y + 7.8)
                    if fv < 0
                    else max(plot_y1 + 6.0, top_label_y - 3.2)
                )
                # Prevent adjacent grouped-bar value labels from overlapping
                for _ in range(3):
                    vx1, vx2 = val_cx - val_hw, val_cx + val_hw
                    vy1, vy2 = val_lbl_y - val_font, val_lbl_y + 1.2
                    hit_vb = any(
                        not (vx2 < ox1 or vx1 > ox2 or vy2 < oy1 or vy1 > oy2)
                        for ox1, oy1, ox2, oy2 in placed_val_boxes
                    )
                    if not hit_vb:
                        break
                    if fv < 0:
                        val_lbl_y = min(plot_y2 - 1.5, val_lbl_y + val_font + 1.8)
                    else:
                        val_lbl_y = max(plot_y1 + 5.0, val_lbl_y - (val_font + 1.8))
                placed_val_boxes.append((val_cx - val_hw, val_lbl_y - val_font, val_cx + val_hw, val_lbl_y + 1.2))
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"val-{mark_id}",
                        [val_txt],
                        val_cx,
                        val_lbl_y,
                        7.8,
                        font_stack,
                        val_font,
                        "#111827",
                        anchor="middle",
                        all_bold=True,
                        css_class="bar-value-label",
                    )
                )

    elif chart == "line" and n_rows > 0:
        x_nums = [_parse_float(row.get(x_col, "")) for row in table.rows]
        numeric_x = all(v is not None for v in x_nums)
        raw_x_keys = [row.get(x_col, str(i + 1)) for i, row in enumerate(table.rows)]
        pow10_line = _format_pow10_x_ticks(raw_x_keys)
        line_log_x = False
        if numeric_x and len(set(x_nums)) > 1:
            x_vals_f = [v for v in x_nums if v is not None]
            x_min_v = min(x_vals_f)
            x_max_v = max(x_vals_f)
            pad_in = plot_w * 0.06
            if len(set(x_vals_f)) >= 4 and x_min_v > 0.0 and (x_max_v / x_min_v) >= 300.0:
                line_log_x = True
                lx_min = math.log10(x_min_v)
                lx_max = math.log10(x_max_v)
                lx_span = (lx_max - lx_min) or 1.0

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

        tick_step = max(1, math.ceil(n_rows / 10)) if n_rows > 12 else 1
        uni_dec = _uniform_decimal_places([v for v in x_nums if v is not None]) if (numeric_x and not line_log_x) else None
        for r_i, row in enumerate(table.rows):
            if tick_step > 1 and (r_i % tick_step != 0) and (r_i != n_rows - 1):
                continue
            px = x_to_pt(r_i)
            key_val = row.get(x_col, str(r_i + 1))
            if pow10_line is not None and r_i < len(pow10_line):
                disp_x = pow10_line[r_i]
            elif line_log_x and x_nums[r_i] is not None:
                disp_x = _minus_typographic(_format_num(x_nums[r_i]))
            elif uni_dec is not None and x_nums[r_i] is not None:
                disp_x = _minus_typographic(f"{x_nums[r_i]:.{uni_dec}f}")
            else:
                disp_x = _minus_typographic(key_val)
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{r_i}" x1="{_f(px)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(px)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
            )
            out.append(
                "      "
                + _render_multiline_text(
                    f"xtick-lbl-{letter}-{r_i}",
                    [disp_x],
                    px,
                    plot_y2 + 11.2,
                    8.5,
                    font_stack,
                    tick_font,
                    "#1F2937",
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
                ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                pts.append((x_to_pt(r_i), y_to_pt(fv), row.get("_row_idx", str(r_i + 1)), row.get(x_col, ""), fv, ev))
            # Subtle translucent ±SD confidence band behind error bars (Nature / Science multi-series style)
            if len(pts) >= 2 and any(ev is not None and ev != 0 for *_, ev in pts):
                upper_pts = [f"{_f(px)},{_f(y_to_pt(min(y_max, fv + abs(ev or 0.0))))}" for px, _py, _ri, _kv, fv, ev in pts]
                lower_pts = [f"{_f(px)},{_f(y_to_pt(max(y_min, fv - abs(ev or 0.0))))}" for px, _py, _ri, _kv, fv, ev in reversed(pts)]
                out.append(
                    f'      <polygon id="ribbon-{_esc(letter)}-{s_i}" class="confidence-ribbon" '
                    f'points="{" ".join(upper_pts + lower_pts)}" fill="{_esc(stroke_hex)}" '
                    f'fill-opacity="0.11" stroke="none"/>'
                )
            elif len(pts) >= 2 and len(y_cols) == 1 and is_log:
                # Subtle editorial area wash under sparse single-series log curve
                area_pts = [f"{_f(px)},{_f(py)}" for px, py, *_ in pts] + [
                    f"{_f(pts[-1][0])},{_f(plot_y2)}",
                    f"{_f(pts[0][0])},{_f(plot_y2)}",
                ]
                out.append(
                    f'      <polygon id="area-{_esc(letter)}-{s_i}" class="curve-area-wash" '
                    f'points="{" ".join(area_pts)}" fill="{_esc(stroke_hex)}" '
                    f'fill-opacity="0.07" stroke="none"/>'
                )
            if len(pts) >= 2:
                pstr = " ".join(f"{_f(px)},{_f(py)}" for px, py, *_ in pts)
                out.append(
                    f'      <polyline id="series-{_esc(letter)}-{s_i}" class="data-line" '
                    f'points="{pstr}" fill="none" stroke="{_esc(stroke_hex)}" stroke-width="1.25" '
                    f'stroke-linecap="round" stroke-linejoin="round"/>'
                )
            for px, py, row_idx, key_val, fv, ev in pts:
                mark_id = f"mark-{letter}-s{s_i}-r{row_idx}"
                ev_mag = abs(ev) if ev is not None else None
                if ev_mag is not None and ev_mag > 0:
                    eb_y1 = y_to_pt(min(y_max, fv + ev_mag))
                    eb_y2 = y_to_pt(max(y_min, fv - ev_mag))
                    cap = 2.4
                    out.append(
                        f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                        f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev_mag)}" '
                        f'x1="{_f(px)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(px)}" y2="{_f(eb_y2)}" stroke="{_esc(stroke_hex)}" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y1)}" '
                        f'x2="{_f(px + cap)}" y2="{_f(eb_y1)}" stroke="{_esc(stroke_hex)}" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y2)}" '
                        f'x2="{_f(px + cap)}" y2="{_f(eb_y2)}" stroke="{_esc(stroke_hex)}" stroke-width="0.65"/>'
                    )
                err_attr = f' data-err="{_f_num(ev_mag)}"' if ev_mag is not None else ""
                m_attrs = (
                    f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                    f'data-key="{_esc(key_val)}" data-category="{_esc(yc)}" data-col="{_esc(yc)}" '
                    f'data-value="{_f_num(fv)}"{err_attr}'
                )
                out.append(
                    _render_series_marker_svg(
                        mark_id, "data-mark line-mark", m_attrs, px, py, stroke_hex, s_i, r_pt=2.55
                    )
                )
                if len(y_cols) == 1 and is_log and len(pts) <= 6:
                    lbl_s = _format_tick_val(fv, is_log=True)
                    lbl_hw = measure_text_pt(re.sub(r"[_^]\{([^}]*)\}", r"\1", lbl_s), 6.1, bold=True) * 0.5 + 2.5
                    lbl_x = min(max(px, plot_x1 + lbl_hw), plot_x2 - lbl_hw)
                    out.append(
                        "      "
                        + _render_multiline_text(
                            f"val-{mark_id}",
                            [lbl_s],
                            lbl_x,
                            max(plot_y1 + 6.5, py - 7.0),
                            7.6,
                            font_stack,
                            6.1,
                            "#1E293B",
                            anchor="middle",
                            all_bold=True,
                        )
                    )

    elif chart == "scatter" and n_rows > 0:
        x_nums = [_parse_float(row.get(x_col, "")) for row in table.rows]
        valid_xs = [v for v in x_nums if v is not None]
        if valid_xs:
            if scatter_x_bounds is not None:
                x_min_v, x_max_v, x_ticks = scatter_x_bounds
            else:
                x_min_v, x_max_v, x_ticks = _nice_axis_bounds(min(valid_xs), max(valid_xs), include_zero=False)
            x_span = (x_max_v - x_min_v) or 1.0

            def sx_to_pt(xv: float) -> float:
                return plot_x1 + ((xv - x_min_v) / x_span) * plot_w

            for t_i, txv in enumerate(x_ticks):
                tx = sx_to_pt(txv)
                if tx < plot_x1 - 0.5 or tx > plot_x2 + 0.5:
                    continue
                out.append(
                    f'      <line id="tick-x-{_esc(letter)}-{t_i}" x1="{_f(tx)}" y1="{_f(plot_y2)}" '
                    f'x2="{_f(tx)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
                )
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{t_i}", [_minus_typographic(_format_num(txv))],
                        tx, plot_y2 + 11.2, 8.5, font_stack, tick_font, "#1F2937", anchor="middle",
                    )
                )

            fit_y_offset = 0.0
            for s_i, yc in enumerate(y_cols):
                stroke_hex = cmap.get(yc, DATA_PALETTE[s_i % len(DATA_PALETTE)])
                s_xs: list[float] = []
                s_ys: list[float] = []
                for r_i, row in enumerate(table.rows):
                    xv = x_nums[r_i]
                    fv = _parse_float(row.get(yc, ""))
                    if xv is None or fv is None or (is_log and fv <= 0):
                        continue
                    row_idx = row.get("_row_idx", str(r_i + 1))
                    key_val = row.get(x_col, str(xv))
                    ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                    px = sx_to_pt(xv)
                    py = y_to_pt(fv)
                    s_xs.append(xv)
                    s_ys.append(fv)
                    mark_id = f"mark-{letter}-s{s_i}-r{row_idx}"
                    ev_mag = abs(ev) if ev is not None else None
                    if ev_mag is not None and ev_mag > 0:
                        eb_y1 = y_to_pt(min(y_max, fv + ev_mag))
                        eb_y2 = y_to_pt(max(y_min, fv - ev_mag))
                        cap = 2.4
                        out.append(
                            f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                            f'data-panel="{_esc(letter)}" data-key="{_esc(key_val)}" data-col="{_esc(yc)}" '
                            f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev_mag)}" '
                            f'x1="{_f(px)}" y1="{_f(eb_y1)}" x2="{_f(px)}" y2="{_f(eb_y2)}" '
                            f'stroke="{_esc(stroke_hex)}" stroke-width="0.65"/>'
                        )
                        out.append(
                            f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y1)}" '
                            f'x2="{_f(px + cap)}" y2="{_f(eb_y1)}" stroke="{_esc(stroke_hex)}" stroke-width="0.65"/>'
                        )
                        out.append(
                            f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(px - cap)}" y1="{_f(eb_y2)}" '
                            f'x2="{_f(px + cap)}" y2="{_f(eb_y2)}" stroke="{_esc(stroke_hex)}" stroke-width="0.65"/>'
                        )
                    err_attr = f' data-err="{_f_num(ev_mag)}"' if ev_mag is not None else ""
                    m_attrs = (
                        f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                        f'data-key="{_esc(key_val)}" data-category="{_esc(yc)}" data-col="{_esc(yc)}" '
                        f'data-x-val="{_f_num(xv)}" data-value="{_f_num(fv)}"{err_attr}'
                    )
                    out.append(
                        _render_series_marker_svg(
                            mark_id, "data-mark scatter-mark", m_attrs, px, py, stroke_hex, s_i,
                            r_pt=2.35, fill_opacity=0.92,
                        )
                    )
                if pspec.fit == "linear" and not is_log and len(s_xs) >= 2:
                    ols = _linear_ols(s_xs, s_ys)
                    if ols is not None:
                        slope, intercept, r2 = ols
                        fx1, fx2 = min(s_xs), max(s_xs)
                        fy1 = max(y_min, min(y_max, slope * fx1 + intercept))
                        fy2 = max(y_min, min(y_max, slope * fx2 + intercept))
                        out.append(
                            f'      <line id="fit-{_esc(letter)}-{s_i}" class="fit-line" '
                            f'data-slope="{slope:.4f}" data-intercept="{intercept:.4f}" data-r2="{r2:.4f}" '
                            f'x1="{_f(sx_to_pt(fx1))}" y1="{_f(y_to_pt(fy1))}" '
                            f'x2="{_f(sx_to_pt(fx2))}" y2="{_f(y_to_pt(fy2))}" '
                            f'stroke="{_esc(stroke_hex)}" stroke-width="0.95" stroke-dasharray="3.5,2.2"/>'
                        )
                        fit_lbl = f"R^{{2}} = {r2:.3f}" if len(y_cols) == 1 else f"{_format_sci_label(yc)}: R^{{2}} = {r2:.3f}"
                        # Place regression statistic in the open upper corner opposite the trendline (zero point overlap)
                        if slope >= 0:
                            fit_x, fit_anchor = plot_x1 + 8.0, "start"
                        else:
                            fit_x, fit_anchor = plot_x2 - 6.0, "end"
                        out.append(
                            "      "
                            + _render_multiline_text(
                                f"fit-lbl-{letter}-{s_i}", [fit_lbl],
                                fit_x, plot_y1 + 11.0 + fit_y_offset, 8.5,
                                font_stack, 6.6, stroke_hex, anchor=fit_anchor, all_bold=True,
                            )
                        )
                        fit_y_offset += 10.0

    elif chart == "box" and n_rows > 0:
        n_series = max(1, len(y_cols))
        groups = list(box_groups_order) if box_rep_mode else [row.get(x_col, f"r{i + 1}") for i, row in enumerate(table.rows)]
        n_g = max(1, len(groups))
        slot_w = plot_w / n_g
        box_w = min(26.0, (slot_w * 0.52) / n_series)
        for g_i, g_key in enumerate(groups):
            slot_cx = plot_x1 + (g_i + 0.5) * slot_w
            out.append(
                f'      <line id="tick-x-{_esc(letter)}-{g_i}" x1="{_f(slot_cx)}" y1="{_f(plot_y2)}" '
                f'x2="{_f(slot_cx)}" y2="{_f(plot_y2 + 2.6)}" stroke="#111827" stroke-width="0.60"/>'
            )
            xl_lines_bx = cat_xtick_wrapped[g_i] if g_i < len(cat_xtick_wrapped) else [g_key]
            if cat_xtick_tilt:
                out.append(f'      <g transform="rotate(-28 {_f(slot_cx)} {_f(plot_y2 + 9.5)})">')
                out.append(
                    "        "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{g_i}", [g_key], slot_cx, plot_y2 + 9.5,
                        8.2, font_stack, tick_font, "#111827", anchor="end", all_bold=True,
                    )
                )
                out.append("      </g>")
            else:
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"xtick-lbl-{letter}-{g_i}", xl_lines_bx, slot_cx, plot_y2 + 11.2,
                        8.2, font_stack, tick_font, "#111827", anchor="middle", all_bold=True,
                    )
                )
            for s_i, yc in enumerate(y_cols):
                cat_key = g_key if n_series == 1 else yc
                fill_hex = cmap.get(cat_key, DATA_PALETTE[s_i % len(DATA_PALETTE)])
                bx = slot_cx - (box_w * n_series) * 0.5 + s_i * box_w
                cx = bx + box_w * 0.5
                if box_rep_mode:
                    g_vals = sorted(
                        fv for rw in table.rows
                        if rw.get(x_col, "").strip() == g_key
                        for fv in [_parse_float(rw.get(yc, ""))]
                        if fv is not None and (not is_log or fv > 0)
                    )
                    if not g_vals:
                        continue
                    v_min_g, v_max_g = g_vals[0], g_vals[-1]
                    q1 = _quantile(g_vals, 0.25)
                    med = _quantile(g_vals, 0.50)
                    q3 = _quantile(g_vals, 0.75)
                    y_q1, y_q3, y_med = y_to_pt(q1), y_to_pt(q3), y_to_pt(med)
                    y_w_hi, y_w_lo = y_to_pt(v_max_g), y_to_pt(v_min_g)
                    cap = min(3.8, box_w * 0.28)
                    mark_id = f"mark-{letter}-g{g_i}" if n_series == 1 else f"mark-{letter}-s{s_i}-g{g_i}"
                    out.append(
                        f'      <line id="whisker-{_esc(mark_id)}" x1="{_f(cx)}" y1="{_f(y_w_hi)}" '
                        f'x2="{_f(cx)}" y2="{_f(y_w_lo)}" stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line x1="{_f(cx - cap)}" y1="{_f(y_w_hi)}" x2="{_f(cx + cap)}" y2="{_f(y_w_hi)}" '
                        f'stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <line x1="{_f(cx - cap)}" y1="{_f(y_w_lo)}" x2="{_f(cx + cap)}" y2="{_f(y_w_lo)}" '
                        f'stroke="#1E293B" stroke-width="0.65"/>'
                    )
                    out.append(
                        f'      <rect id="iqr-{_esc(mark_id)}" class="box-iqr" '
                        f'x="{_f(bx)}" y="{_f(min(y_q1, y_q3))}" width="{_f(box_w)}" '
                        f'height="{_f(max(1.5, abs(y_q1 - y_q3)))}" rx="1.00" '
                        f'fill="{_esc(fill_hex)}" fill-opacity="0.22" stroke="{_esc(fill_hex)}" stroke-width="0.75"/>'
                    )
                    out.append(
                        f'      <line id="{_esc(mark_id)}" class="data-mark box-mark" '
                        f'data-panel="{_esc(letter)}" data-key="{_esc(g_key)}" data-category="{_esc(cat_key)}" '
                        f'data-col="{_esc(yc)}" data-value="{_f_num(med)}" '
                        f'x1="{_f(bx)}" y1="{_f(y_med)}" x2="{_f(bx + box_w)}" y2="{_f(y_med)}" '
                        f'fill="{_esc(fill_hex)}" stroke="#0F172A" stroke-width="1.20"/>'
                    )
                    # Deterministic symmetric borderless solid replicate dots (stroke="none")
                    n_pts = len(g_vals)
                    for d_i, dv in enumerate(g_vals):
                        jit = 0.0 if n_pts <= 1 else (((d_i / (n_pts - 1)) - 0.5) * box_w * 0.54)
                        out.append(
                            f'      <circle class="replicate-dot" cx="{_f(cx + jit)}" cy="{_f(y_to_pt(dv))}" '
                            f'r="1.75" fill="{_esc(fill_hex)}" fill-opacity="0.90" stroke="none"/>'
                        )
                else:
                    row = table.rows[g_i]
                    row_idx = row.get("_row_idx", str(g_i + 1))
                    fv = _parse_float(row.get(yc, ""))
                    if fv is None or (is_log and fv <= 0):
                        continue
                    ev = _parse_float(row.get(err_cols[s_i], "")) if s_i < len(err_cols) else None
                    mark_id = f"mark-{letter}-r{row_idx}" if n_series == 1 else f"mark-{letter}-s{s_i}-r{row_idx}"
                    ev_mag = abs(ev) if ev is not None else None
                    if ev_mag is not None and ev_mag > 0:
                        eb_y1 = y_to_pt(min(y_max, fv + ev_mag))
                        eb_y2 = y_to_pt(max(y_min, fv - ev_mag))
                        iqr_y1 = y_to_pt(min(y_max, fv + ev_mag * 0.5))
                        iqr_y2 = y_to_pt(max(y_min, fv - ev_mag * 0.5))
                        cap = min(3.4, box_w * 0.28)
                        out.append(
                            f'      <line id="err-{_esc(mark_id)}" class="error-bar" '
                            f'data-panel="{_esc(letter)}" data-key="{_esc(g_key)}" data-col="{_esc(yc)}" '
                            f'data-err-col="{_esc(err_cols[s_i] if s_i < len(err_cols) else "")}" data-err="{_f_num(ev_mag)}" '
                            f'x1="{_f(cx)}" y1="{_f(eb_y1)}" x2="{_f(cx)}" y2="{_f(eb_y2)}" '
                            f'stroke="#1E293B" stroke-width="0.65"/>'
                        )
                        out.append(
                            f'      <line id="errcap-t-{_esc(mark_id)}" x1="{_f(cx - cap)}" y1="{_f(eb_y1)}" '
                            f'x2="{_f(cx + cap)}" y2="{_f(eb_y1)}" stroke="#1E293B" stroke-width="0.65"/>'
                        )
                        out.append(
                            f'      <line id="errcap-b-{_esc(mark_id)}" x1="{_f(cx - cap)}" y1="{_f(eb_y2)}" '
                            f'x2="{_f(cx + cap)}" y2="{_f(eb_y2)}" stroke="#1E293B" stroke-width="0.65"/>'
                        )
                        out.append(
                            f'      <rect id="iqr-{_esc(mark_id)}" class="box-iqr" '
                            f'x="{_f(bx)}" y="{_f(min(iqr_y1, iqr_y2))}" width="{_f(box_w)}" '
                            f'height="{_f(max(2.0, abs(iqr_y2 - iqr_y1)))}" rx="1.00" '
                            f'fill="{_esc(fill_hex)}" fill-opacity="0.22" stroke="{_esc(fill_hex)}" stroke-width="0.75"/>'
                        )
                    py = y_to_pt(fv)
                    out.append(
                        f'      <line x1="{_f(bx)}" y1="{_f(py)}" x2="{_f(bx + box_w)}" y2="{_f(py)}" '
                        f'stroke="#0F172A" stroke-width="1.20"/>'
                    )
                    err_attr = f' data-err="{_f_num(ev_mag)}"' if ev_mag is not None else ""
                    out.append(
                        f'      <circle id="{_esc(mark_id)}" class="data-mark box-mark" '
                        f'data-panel="{_esc(letter)}" data-row="r{row_idx}" data-source="{_esc(table.data_id)}:r{row_idx}" '
                        f'data-key="{_esc(g_key)}" data-category="{_esc(cat_key)}" data-col="{_esc(yc)}" '
                        f'data-value="{_f_num(fv)}"{err_attr} cx="{_f(cx)}" cy="{_f(py)}" r="2.20" '
                        f'fill="{_esc(fill_hex)}" stroke="none"/>'
                    )

    # Optional reference threshold lines (hline= / vline=)
    for r_idx, (rv, rlbl) in enumerate(h_ref_lines):
        if is_log and rv <= 0:
            continue
        hy_p = y_to_pt(rv)
        if plot_y1 - 0.5 <= hy_p <= plot_y2 + 0.5:
            out.append(
                f'      <line id="hline-{_esc(letter)}-{r_idx}" class="ref-line ref-hline" '
                f'x1="{_f(plot_x1)}" y1="{_f(hy_p)}" x2="{_f(plot_x2)}" y2="{_f(hy_p)}" '
                f'stroke="#475569" stroke-width="0.75" stroke-dasharray="3.5,2.5"/>'
            )
            if rlbl:
                out.append(
                    "      "
                    + _render_multiline_text(
                        f"hline-lbl-{letter}-{r_idx}", [rlbl], plot_x2 - 3.0,
                        max(plot_y1 + 7.0, hy_p - 2.6), 7.5, font_stack, 6.2, "#334155", anchor="end",
                    )
                )
    if v_ref_lines and chart == "scatter" and scatter_x_bounds is not None:
        sx_min_r, sx_max_r = scatter_x_bounds[0], scatter_x_bounds[1]
        sx_span_r = (sx_max_r - sx_min_r) or 1.0
        for r_idx, (rv, rlbl) in enumerate(v_ref_lines):
            vx_p = plot_x1 + ((rv - sx_min_r) / sx_span_r) * plot_w
            if plot_x1 - 0.5 <= vx_p <= plot_x2 + 0.5:
                out.append(
                    f'      <line id="vline-{_esc(letter)}-{r_idx}" class="ref-line ref-vline" '
                    f'x1="{_f(vx_p)}" y1="{_f(plot_y1)}" x2="{_f(vx_p)}" y2="{_f(plot_y2)}" '
                    f'stroke="#475569" stroke-width="0.75" stroke-dasharray="3.5,2.5"/>'
                )
                if rlbl:
                    rlbl_w = measure_text_pt(rlbl, 6.2)
                    if vx_p + 3.0 + rlbl_w > plot_x2:
                        vl_x, vl_anc = max(plot_x1 + 2.0, vx_p - 3.0), "end"
                    else:
                        vl_x, vl_anc = vx_p + 3.0, "start"
                    out.append(
                        "      "
                        + _render_multiline_text(
                            f"vline-lbl-{letter}-{r_idx}", [rlbl], vl_x,
                            plot_y1 + 8.0, 7.5, font_stack, 6.2, "#334155", anchor=vl_anc,
                        )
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
        x_min=scatter_x_bounds[0] if scatter_x_bounds else 0.0,
        x_max=scatter_x_bounds[1] if scatter_x_bounds else 1.0,
        x_ticks=list(scatter_x_bounds[2]) if scatter_x_bounds else [],
        y_scale=("log" if is_log else "linear"),
    )


def build_data_content_map_entries(
    bound_panels: list[BoundPanel],
    *,
    version: str = "v1",
    export_checks: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Build traceable content_map entries for every plotted bar/point mark AND error bar with exact table row/col/cell provenance."""
    def _ec_for(elem_id: str, panel_ltr: str) -> dict[str, Any]:
        if not isinstance(export_checks, dict) or not export_checks:
            return {}
        hit = export_checks.get(elem_id) or export_checks.get(f"panel-{panel_ltr}")
        if isinstance(hit, dict):
            return dict(hit)
        # Flat boolean/status dict fallback (legacy callers passing {"svg": True, ...})
        if all(not isinstance(v, dict) for v in export_checks.values()):
            return dict(export_checks)
        # Infer aggregate panel export status from first element dict (all formats share canvas export)
        sample = next((v for v in export_checks.values() if isinstance(v, dict) and v), None)
        if sample:
            return {k: (True if k == "svg" else v) for k, v in sample.items()}
        return {}

    entries: list[dict[str, Any]] = []
    for bp in bound_panels or []:
        tbl = bp.table
        dspec = bp.data_spec
        pspec = bp.panel.spec
        ltr = bp.panel.letter
        fname = tbl.path.name if tbl.path else dspec.file
        sheet = tbl.sheet_name or ""
        chart_l = pspec.chart.lower()
        is_log = (bp.y_scale == "log" or bp.x_scale == "log")

        x_col = _resolve_col_selector(pspec.x or dspec.key, tbl)
        y_cols = _split_col_list(pspec.y or dspec.value or "", tbl)
        if not y_cols and len(tbl.columns) >= 2:
            y_cols = [tbl.columns[1]]
        err_cols = _split_col_list(pspec.err or dspec.err or "", tbl)
        is_multi = (chart_l not in ("bar", "hbar", "box")) or (len(y_cols) > 1)
        loc_prefix = f"{fname}!{sheet}" if sheet else fname

        # Replicate-group bar plot emits one mean ± SD mark per group (mark-{ltr}-g{i} / mark-{ltr}-s{s}-g{i})
        bar_rep_cm, bar_groups_cm = _detect_bar_replicates(pspec, tbl, x_col, y_cols, err_cols, is_log)
        if bar_rep_cm:
            for g_i, g_key in enumerate(bar_groups_cm):
                for s_i, yc in enumerate(y_cols):
                    g_rows = [
                        (rw.get("_row_idx", str(ri + 1)), fv)
                        for ri, rw in enumerate(tbl.rows)
                        if rw.get(x_col, "").strip() == g_key
                        for fv in [_parse_float(rw.get(yc, ""))]
                        if fv is not None and (not is_log or fv > 0)
                    ]
                    if not g_rows:
                        continue
                    m_v, sd_v = _mean_sd([v for _, v in g_rows])
                    mark_id = f"mark-{ltr}-g{g_i}" if len(y_cols) == 1 else f"mark-{ltr}-s{s_i}-g{g_i}"
                    rids = [rid for rid, _ in g_rows]
                    m_entry = {
                        "id": mark_id,
                        "kind": "data_mark",
                        "panel": ltr,
                        "label": f"{g_key}: {yc} mean={_format_num(m_v)}" + (f" ± {_format_num(sd_v)}" if sd_v > 0 else "") + f" (n={len(g_rows)})",
                        "source_id": f"{tbl.data_id}:r{rids[0]}",
                        "sources": [f"{tbl.data_id}:r{rid}" for rid in rids],
                        "source_file": fname,
                        "key_col": x_col,
                        "key_value": g_key,
                        "value_col": yc,
                        "value": _format_num(m_v),
                        "locator": f"{loc_prefix} rows {','.join(rids)} ({x_col}={g_key}, {yc} mean={_format_num(m_v)})",
                        "version": version,
                    }
                    if sd_v > 0:
                        m_entry["err_col"] = "SD"
                        m_entry["err_value"] = _format_num(sd_v)
                    if sheet:
                        m_entry["sheet"] = sheet
                    m_entry["export_check"] = _ec_for(mark_id, ltr)
                    entries.append(m_entry)
            continue

        # Replicate-group box plot emits one median mark per group (mark-{ltr}-g{i} / mark-{ltr}-s{s}-g{i})
        if chart_l == "box":
            raw_keys = [
                rw.get(x_col, "").strip()
                for rw in tbl.rows
                if rw.get(x_col, "").strip()
                and any((lambda fv: fv is not None and (not is_log or fv > 0))(_parse_float(rw.get(yc, ""))) for yc in y_cols)
            ]
            seen_g: list[str] = []
            for k in raw_keys:
                if k not in seen_g:
                    seen_g.append(k)
            if len(seen_g) < len(raw_keys):
                for g_i, g_key in enumerate(seen_g):
                    for s_i, yc in enumerate(y_cols):
                        g_rows = [
                            (rw.get("_row_idx", str(ri + 1)), fv)
                            for ri, rw in enumerate(tbl.rows)
                            if rw.get(x_col, "").strip() == g_key
                            for fv in [_parse_float(rw.get(yc, ""))]
                            if fv is not None and (not is_log or fv > 0)
                        ]
                        if not g_rows:
                            continue
                        med = _quantile(sorted(v for _, v in g_rows), 0.50)
                        mark_id = f"mark-{ltr}-g{g_i}" if len(y_cols) == 1 else f"mark-{ltr}-s{s_i}-g{g_i}"
                        rids = [rid for rid, _ in g_rows]
                        m_entry: dict[str, Any] = {
                            "id": mark_id,
                            "kind": "data_mark",
                            "panel": ltr,
                            "label": f"{g_key}: {yc} median={_format_num(med)} (n={len(g_rows)})",
                            "source_id": f"{tbl.data_id}:r{rids[0]}",
                            "sources": [f"{tbl.data_id}:r{rid}" for rid in rids],
                            "source_file": fname,
                            "key_col": x_col,
                            "key_value": g_key,
                            "value_col": yc,
                            "value": _format_num(med),
                            "locator": f"{loc_prefix} rows {','.join(rids)} ({x_col}={g_key}, {yc} median={_format_num(med)})",
                            "version": version,
                        }
                        if sheet:
                            m_entry["sheet"] = sheet
                        m_entry["export_check"] = _ec_for(mark_id, ltr)
                        entries.append(m_entry)
                continue

        for r_i, row in enumerate(tbl.rows):
            row_idx = str(row.get("_row_idx") or (r_i + 1))
            key_val = str(row.get(x_col, "")).strip()
            if chart_l == "scatter" and _parse_float(key_val) is None:
                continue
            cref_row = tbl.cell_refs[r_i] if r_i < len(tbl.cell_refs) else {}
            key_cell = cref_row.get(x_col, "")

            for s_i, yc in enumerate(y_cols):
                val_str = str(row.get(yc, "")).strip()
                fv = _parse_float(val_str)
                if fv is None or (is_log and fv <= 0):
                    continue
                val_cell = cref_row.get(yc, "")
                ec = err_cols[s_i] if s_i < len(err_cols) else ""
                err_str = str(row.get(ec, "")).strip() if ec else ""
                err_val = _parse_float(err_str) if err_str else None
                err_cell = cref_row.get(ec, "") if ec else ""

                mark_id = f"mark-{ltr}-s{s_i}-r{row_idx}" if is_multi else f"mark-{ltr}-r{row_idx}"
                cell_note = f" cell={val_cell}" if val_cell else ""
                err_disp = err_str.lstrip("+-−–") if (err_val is not None and err_val < 0) else err_str
                err_note = f", {ec}=±{err_disp}" + (f" ({err_cell})" if err_cell else "") if (ec and err_val is not None) else ""
                m_entry = {
                    "id": mark_id,
                    "kind": "data_mark",
                    "panel": ltr,
                    "label": f"{key_val}: {yc}={val_str}" + (f" ± {err_disp}" if (ec and err_val is not None) else ""),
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
                m_entry["export_check"] = _ec_for(mark_id, ltr)
                entries.append(m_entry)

                if ec and err_val is not None and err_val != 0 and chart_l not in ("heatmap", "stacked_bar"):
                    eb_id = f"err-{mark_id}"
                    eb_entry: dict[str, Any] = {
                        "id": eb_id,
                        "kind": "error_bar",
                        "panel": ltr,
                        "label": f"{key_val} error bar ({ec}=±{err_disp})",
                        "source_id": f"{tbl.data_id}:r{row_idx}",
                        "source_file": fname,
                        "table_row": int(row_idx) if row_idx.isdigit() else row_idx,
                        "key_col": x_col,
                        "key_value": key_val,
                        "value_col": yc,
                        "err_col": ec,
                        "err_value": err_str,
                        "locator": f"{loc_prefix} row {row_idx} ({x_col}={key_val}, {ec}=±{err_disp}" + (f" cell={err_cell}" if err_cell else "") + ")",
                        "version": version,
                    }
                    if sheet:
                        eb_entry["sheet"] = sheet
                    if err_cell:
                        eb_entry["err_cell"] = err_cell
                    eb_entry["export_check"] = _ec_for(eb_id, ltr)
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
    matched_fill_groups: list[tuple[str, list[tuple[str, str, str]]]] = []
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
        used_cats_for_dspec: list[tuple[str, str, str]] = []
        seen_used_c: set[str] = set()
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
                if cat_orig not in seen_used_c:
                    seen_used_c.add(cat_orig)
                    used_cats_for_dspec.append((cat_orig, stroke_hex, fill_hex))
        if used_cats_for_dspec:
            matched_fill_groups.append((dspec.legend.strip() or x_col, used_cats_for_dspec))
    if matched_fill_groups:
        attach_fill_legend(layout, matched_fill_groups)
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
        bp = render_data_panel_svg(
            pp, dspec, table, font_family=layout.font_family, axis_override=ax_ov,
            panel_label_upper=bool(getattr(layout, "panel_label_upper", False)),
        )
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
    """Resolve `B:r2.Col`, `B:r2.c3`, `B_main:r2.AL`, or a numeric literal verified in cited_text."""
    s = ref.strip()
    m_cell = re.match(r"^([A-Za-z0-9_-]+):r(\d+)\.(.+)$", s)
    if m_cell:
        did, r_no_s, col_ref = m_cell.group(1), m_cell.group(2), m_cell.group(3)
        tbl = tables.get(did)
        if tbl is None:
            return None, f"table {did!r} not loaded"
        row = next((r for r in tbl.rows if r.get("_row_idx") == r_no_s), None)
        if row is None:
            return None, f"row r{r_no_s} missing in {did}"
        col_name = _resolve_col_selector(col_ref, tbl)
        m_cidx = re.match(r"^c(\d+)$", col_ref, re.IGNORECASE)
        if col_name not in row and m_cidx:
            idx = int(m_cidx.group(1)) - 1
            if 0 <= idx < len(tbl.columns):
                col_name = tbl.columns[idx]
        fv = _parse_float(row.get(col_name, ""))
        if fv is None:
            return None, f"non-numeric cell {s}"
        return fv, ""
    fv = _parse_float(s.rstrip("%"))
    if fv is not None:
        # Ensure literal operand appears in cited source material (normalizing Unicode minus & numeric equivalence)
        norm_s = s.replace(",", "").replace("−", "-").replace("–", "-").rstrip("%").strip()
        hay = re.sub(r"(\d),(\d{3})\b", r"\1\2", cited_text).replace("−", "-").replace("–", "-")
        if re.search(rf"(?<!\d){re.escape(norm_s)}(?!\d)", hay):
            return fv, ""
        for nm in re.finditer(r"(?<![A-Za-z0-9_.])-?\d+(?:\.\d+)?(?![A-Za-z0-9_.])", hay):
            try:
                if abs(float(nm.group(0)) - fv) <= 1e-6:
                    return fv, ""
            except ValueError:
                continue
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
    span_pt = p2 - p1
    if span_pt <= 1e-6:
        return v_min
    frac = ((p2 - pos_pt) / span_pt) if inverted else ((pos_pt - p1) / span_pt)
    if is_log and v_min > 0 and v_max > 0:
        lmin = math.log10(v_min)
        lmax = math.log10(v_max)
        return 10.0 ** (lmin + frac * (lmax - lmin))
    return v_min + frac * (v_max - v_min)


def _extract_geometry_maps(
    svg_text: str,
    panel_letter: Optional[str] = None,
) -> tuple[
    dict[tuple[str, str, str], float],
    dict[tuple[str, str, str], float],
    dict[tuple[str, str, str], float],
]:
    """Read back plotted numerical values STRICTLY from SVG mark geometry.

    Returns (by_key, by_row, scatter_x_by_row):
    - by_key: {(panel_letter, row_key, col_name): geom_y_or_val}
    - by_row: {(panel_letter, data_row, col_name): geom_y_or_val} (collision-free on duplicate X keys!)
    - scatter_x_by_row: {(panel_letter, data_row, col_name): geom_x_val} (for scatter cx verification)
    """
    root = ET.fromstring(svg_text)
    out: dict[tuple[str, str, str], float] = {}
    by_row: dict[tuple[str, str, str], float] = {}
    scatter_x: dict[tuple[str, str, str], float] = {}

    def _record(ltr: str, key: str, row_id: str, col: str, val: float) -> None:
        out[(ltr, key, col)] = val
        if row_id:
            by_row[(ltr, row_id, col)] = val

    for el in root.iter():
        if el.attrib.get("data-kind") != "panel":
            continue
        pid = el.attrib.get("id", "")
        letter = pid.replace("panel-", "", 1) if pid.startswith("panel-") else el.attrib.get("data-panel-id", "")
        if panel_letter and letter != panel_letter:
            continue
        chart = el.attrib.get("data-chart", "bar").lower()

        if chart == "hbar" and "data-x-min" in el.attrib and "data-plot-x1" in el.attrib:
            x_min = float(el.attrib["data-x-min"])
            x_max = float(el.attrib["data-x-max"])
            plot_x1 = float(el.attrib["data-plot-x1"])
            plot_x2 = float(el.attrib["data-plot-x2"])
            is_log_x = (el.attrib.get("data-x-scale", "linear").lower() == "log")
            if "data-zero-x" in el.attrib:
                zero_x = float(el.attrib["data-zero-x"])
            else:
                zvx = x_min if is_log_x else min(x_max, max(x_min, 0.0))
                zero_x = plot_x1 + ((zvx - x_min) / ((x_max - x_min) or 1.0)) * (plot_x2 - plot_x1)
            for child in el.iter():
                if "data-mark" not in child.attrib.get("class", ""):
                    continue
                if _local_tag(child.tag) == "rect" and "x" in child.attrib:
                    lx = float(child.attrib["x"])
                    bw = float(child.attrib.get("width", "0"))
                    ref_x = lx if (x_min < 0.0 and abs((lx + bw) - zero_x) <= 0.85 and lx < zero_x - 0.85) else (lx + bw)
                    val = _decode_axis_coord(ref_x, plot_x1, plot_x2, x_min, x_max, is_log=is_log_x, inverted=False)
                    _record(letter, child.attrib.get("data-key", ""), child.attrib.get("data-row", ""), child.attrib.get("data-col", ""), val)
            continue

        if chart == "heatmap":
            txt_by_id: dict[str, str] = {}
            for child in el.iter():
                if _local_tag(child.tag) == "text":
                    tid = child.attrib.get("id", "")
                    if tid:
                        txt_by_id[tid] = "".join(child.itertext()).strip()
            for child in el.iter():
                if "data-mark" not in child.attrib.get("class", ""):
                    continue
                mid = child.attrib.get("id", "")
                key = child.attrib.get("data-key", "")
                row_id = child.attrib.get("data-row", "")
                col = child.attrib.get("data-col", "")
                txt_v = _parse_float(txt_by_id.get(f"val-{mid}", ""))
                if txt_v is not None:
                    _record(letter, key, row_id, col, txt_v)
                elif "data-value" in child.attrib:
                    dv = _parse_float(child.attrib["data-value"])
                    if dv is not None:
                        _record(letter, key, row_id, col, dv)
            continue

        if "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib:
            continue
        y_min = float(el.attrib["data-y-min"])
        y_max = float(el.attrib["data-y-max"])
        plot_y1 = float(el.attrib["data-plot-y1"])
        plot_y2 = float(el.attrib["data-plot-y2"])
        is_log_y = (el.attrib.get("data-y-scale", "linear").lower() == "log")
        plot_h = plot_y2 - plot_y1
        if plot_h <= 1e-6:
            continue
        if "data-zero-y" in el.attrib:
            zero_y = float(el.attrib["data-zero-y"])
        else:
            zv = min(y_max, max(y_min, 0.0))
            zero_y = plot_y2 - ((zv - y_min) / ((y_max - y_min) or 1.0)) * plot_h

        has_sc_x = (chart == "scatter" and "data-x-min" in el.attrib and "data-plot-x1" in el.attrib)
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
            ref_x_pt: Optional[float] = None
            if tag == "rect" and "y" in child.attrib:
                top_y = float(child.attrib["y"])
                bh = float(child.attrib.get("height", "0"))
                if chart == "stacked_bar":
                    v_top = _decode_axis_coord(top_y, plot_y1, plot_y2, y_min, y_max, is_log=False, inverted=True)
                    v_bot = _decode_axis_coord(top_y + bh, plot_y1, plot_y2, y_min, y_max, is_log=False, inverted=True)
                    seg_v = -(v_top - v_bot) if (y_min < 0.0 and (top_y + 0.5 * bh) > zero_y + 1e-3) else (v_top - v_bot)
                    _record(letter, key, row_id, col, seg_v)
                else:
                    if "line-mark" in cls or "scatter-mark" in cls:
                        ref_y = top_y + 0.5 * bh
                        if "x" in child.attrib:
                            ref_x_pt = float(child.attrib["x"]) + 0.5 * float(child.attrib.get("width", "0"))
                    elif not is_log_y and y_min < 0.0 and abs(top_y - zero_y) <= 0.85 and (top_y + bh) > zero_y + 0.85:
                        ref_y = top_y + bh
                    else:
                        ref_y = top_y
                    _record(letter, key, row_id, col, _decode_axis_coord(ref_y, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True))
            elif tag == "circle" and "cy" in child.attrib:
                cy = float(child.attrib["cy"])
                if "cx" in child.attrib:
                    ref_x_pt = float(child.attrib["cx"])
                _record(letter, key, row_id, col, _decode_axis_coord(cy, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True))
            elif tag == "polygon" and "points" in child.attrib:
                pairs_p = [pair.split(",", 1) for pair in child.attrib["points"].strip().split() if "," in pair]
                ys_p = [float(p[1]) for p in pairs_p]
                xs_p = [float(p[0]) for p in pairs_p]
                if ys_p:
                    cy_p = sum(ys_p) / len(ys_p)
                    if xs_p:
                        ref_x_pt = sum(xs_p) / len(xs_p)
                    _record(letter, key, row_id, col, _decode_axis_coord(cy_p, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True))
            elif tag == "line" and "y1" in child.attrib:
                ly = 0.5 * (float(child.attrib["y1"]) + float(child.attrib.get("y2", child.attrib["y1"])))
                _record(letter, key, row_id, col, _decode_axis_coord(ly, plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True))
            if has_sc_x and ref_x_pt is not None and row_id:
                scatter_x[(letter, row_id, col)] = _decode_axis_coord(ref_x_pt, sc_px1, sc_px2, sc_x_min, sc_x_max, is_log=False, inverted=False)
    return out, by_row, scatter_x


def extract_geometry_values(svg_text: str, panel_letter: Optional[str] = None) -> dict[tuple[str, str, str], float]:
    """Read back plotted numerical values STRICTLY from SVG mark geometry (bar/line/hbar/scatter/box/heatmap + log).

    Returns {(panel_letter, row_key, col_name): geom_value}.
    """
    out, _, _ = _extract_geometry_maps(svg_text, panel_letter=panel_letter)
    return out


_COL_GENERIC_TOKS = {
    "err", "error", "sd", "std", "stdev", "sem", "se", "ci", "unc", "uncertainty",
    "standard", "deviation", "dev", "val", "value", "mean", "avg", "ratio", "fe",
    "to", "of", "by", "for", "the", "a", "an", "col", "column", "data", "series",
    "values", "誤差", "误差", "标准差", "比值", "值",
}

# Match explicit error terms case-insensitively with ()/space/underscore/hyphen boundaries, while requiring
# uppercase SD/SE/CI after hyphens so chemical formulas like "Fe-Se" never false-match "-Se"!
_ERR_COL_HINT_RE = re.compile(
    r"(?:(?i:(?:^|[_\-\s/()])(?:err|error|std|stdev|sem|unc|uncertainty)(?:$|[_\-\s/()\d.]))"
    r"|(?:^|[_\-\s/()])(?:SD|SE|CI)(?:$|[_\-\s/()\d.])"
    r"|(?:^|[_\s/(±])(?:sd|se|ci)(?:$|[_\s/()\d.])"
    r"|(?i:standard\s+deviation|standard\s+error|std\.?\s*dev|std\.?\s*err|误差|标准差|±))"
)


_CJK_ERR_STRIP_RE = re.compile(r"(?:标准差|误差棒|误差|均值|平均|比值|数值|值)+$")
_GROUP_PREFIX_WORDS = {"group", "sample", "series", "site", "panel", "tier", "type", "phase", "cat", "condition", "cluster", "cohort", "strain", "arm", "set", "batch", "catalyst"}


def _col_qualifiers(col_name: str) -> set[str]:
    """Extract lowercase discriminating qualifiers from a column header (generic across English/Chinese/camelCase)."""
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", col_name or "")
    # Strip ONLY uppercase 1-2 letter Excel column disambiguators like " (B)" or " (AK)", NEVER chemical symbols like "(Cu)"!
    s = re.sub(r"\s+\([A-Z]{1,2}\)\s*$", "", s).strip()
    raw_toks = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+", s.lower())
    out: set[str] = set()
    for idx_t, t in enumerate(raw_toks):
        if "\u4e00" <= t[0] <= "\u9fff":
            t_clean = _CJK_ERR_STRIP_RE.sub("", t)
            if t_clean and t_clean not in _COL_GENERIC_TOKS:
                out.add(t_clean)
            elif t not in _COL_GENERIC_TOKS:
                out.add(t)
            continue
        if t in _COL_GENERIC_TOKS or t.isdigit():
            continue
        if len(t) == 1:
            # Preserve single-letter group identifiers like "Group A" / "Sample B" as "group_a" / "sample_b"
            if idx_t > 0 and raw_toks[idx_t - 1] in _GROUP_PREFIX_WORDS:
                out.add(f"{raw_toks[idx_t - 1]}_{t}")
            continue
        out.add(t)
    return out


def _col_has_numeric_data(col_name: str, table: TableData) -> bool:
    for rw in (table.rows or [])[:25]:
        if _parse_float(rw.get(col_name, "")) is not None:
            return True
    return False


def _qualifier_match_score(y_toks: set[str], e_toks: set[str]) -> tuple[int, float, int]:
    """Rank value/error column pairing by (exact_match, jaccard_similarity, intersection_count)."""
    inter = len(y_toks & e_toks)
    if inter == 0:
        return (0, 0.0, 0)
    exact = 1 if (y_toks == e_toks and len(y_toks) > 0) else 0
    union = len(y_toks | e_toks)
    jacc = inter / float(union) if union else 0.0
    return (exact, jacc, inter)


def check_paired_error_column(y_col: str, err_col: str, table: TableData) -> Optional[str]:
    """Detect mismatched value/error column pairs generically (exact/Jaccard semantic qualifiers + positional adjacency)."""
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

    # 1. Check if another error column in the table shares strictly stronger qualifiers with y_col (exact/Jaccard)
    score_self = _qualifier_match_score(y_toks, e_toks)
    best_alt_err = ""
    best_alt_score = score_self
    for cand in err_like_cols:
        if cand == err_col:
            continue
        sc = _qualifier_match_score(y_toks, _col_qualifiers(cand))
        if sc > best_alt_score:
            best_alt_score = sc
            best_alt_err = cand
    if best_alt_err and best_alt_score > score_self:
        return (
            f"mismatched error column: value column {y_col!r} paired with {err_col!r}, "
            f"expected {best_alt_err!r}"
        )

    # 2. Check if err_col's discriminating qualifiers match a DIFFERENT numeric value column strictly better than y_col
    # Skip non-numeric X-axis label columns (e.g. 'Treatment' vs 'Treatment SD' when y_col is 'Response'), and avoid
    # false-triggering when y_col and err_col already share a genuine exact/high qualifier overlap (D25-13).
    if e_toks and score_self[0] == 0:
        for other_c in cols:
            if other_c in (y_col, err_col) or _ERR_COL_HINT_RE.search(other_c):
                continue
            if table.rows and not _col_has_numeric_data(other_c, table):
                continue
            sc_other = _qualifier_match_score(_col_qualifiers(other_c), e_toks)
            if sc_other > score_self and sc_other[2] > 0 and (score_self[2] == 0 or sc_other[0] > score_self[0] or sc_other[1] > score_self[1] + 0.15):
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
        chart = el.attrib.get("data-chart", "bar").lower()

        # Build fallback map mark_id -> (key, col) for SVGs without data-key on err line
        mark_meta: dict[str, tuple[str, str]] = {}
        for ch in el.iter():
            if "data-mark" in ch.attrib.get("class", ""):
                mid = ch.attrib.get("id", "")
                if mid:
                    mark_meta[mid] = (ch.attrib.get("data-key", ""), ch.attrib.get("data-col", ""))

        if chart == "hbar" and "data-x-min" in el.attrib and "data-plot-x1" in el.attrib:
            x_min = float(el.attrib["data-x-min"])
            x_max = float(el.attrib["data-x-max"])
            plot_x1 = float(el.attrib["data-plot-x1"])
            plot_x2 = float(el.attrib["data-plot-x2"])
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
                if (not key or not col) and eid.startswith("err-"):
                    mk = mark_meta.get(eid[4:])
                    if mk:
                        key = key or mk[0]
                        col = col or mk[1]
                v1 = _decode_axis_coord(float(ch.attrib["x1"]), plot_x1, plot_x2, x_min, x_max, is_log=is_log_x, inverted=False)
                v2 = _decode_axis_coord(float(ch.attrib["x2"]), plot_x1, plot_x2, x_min, x_max, is_log=is_log_x, inverted=False)
                out[(letter, key, col)] = (v1, v2) if v1 >= v2 else (v2, v1)
            continue

        if "data-y-min" not in el.attrib or "data-plot-y1" not in el.attrib:
            continue
        y_min = float(el.attrib["data-y-min"])
        y_max = float(el.attrib["data-y-max"])
        plot_y1 = float(el.attrib["data-plot-y1"])
        plot_y2 = float(el.attrib["data-plot-y2"])
        is_log_y = (el.attrib.get("data-y-scale", "linear").lower() == "log")
        if (plot_y2 - plot_y1) <= 1e-6:
            continue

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
            v1 = _decode_axis_coord(float(ch.attrib["y1"]), plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
            v2 = _decode_axis_coord(float(ch.attrib["y2"]), plot_y1, plot_y2, y_min, y_max, is_log=is_log_y, inverted=True)
            out[(letter, key, col)] = (v1, v2) if v1 >= v2 else (v2, v1)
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

    _NUM_SCI = r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
    # Split into readable clauses on sentence / semicolon / while-keep boundaries
    raw_parts = [p.strip() for p in re.split(r"(?:[;。]|(?=\bwhile\s+(?:keep|retain|preserv|leav))|(?=(?:其余|其他|并保持|且保持)))", er_str, flags=re.IGNORECASE) if p and p.strip()]
    clauses: list[dict[str, Any]] = []
    for part in raw_parts:
        is_prot = bool(
            re.search(r"(?:keep(?:ing)?|retain(?:ing)?|preserv(?:e|ing)|leav(?:e|ing)|remain(?:s|ing)?\s+unchanged|保持|保留|维持|其余|其他).*(?:unchanged|intact|constant|fixed|as[- ]?is|same|unmodified|不变|原样|一致|相同|原值)", part, re.IGNORECASE)
        )
        is_edit = bool(
            not is_prot
            and re.search(rf"(?:change|update|modify|set|edit|alter|replace|adjust|from\s+{_NUM_SCI}\s+to|改为|修改为|更新为|调整为|设为|变为|改成|换成|->|→|=>)", part, re.IGNORECASE)
        )
        clauses.append({
            "kind": "protect" if is_prot else ("edit" if is_edit else "other"),
            "text": part,
        })

    old_val: Optional[float] = None
    new_val: Optional[float] = None
    m_pair = re.search(
        rf"(?:from|从|由)\s*({_NUM_SCI})\s*(?:to|改为|修改为|更新为|调整为|变为|改成|换成|->|→|=>)\s*({_NUM_SCI})",
        er_str,
        flags=re.IGNORECASE,
    )
    if m_pair:
        old_val = _parse_float(m_pair.group(1))
        new_val = _parse_float(m_pair.group(2))
    else:
        m_arrow = re.search(rf"({_NUM_SCI})\s*(?:->|→|=>)\s*({_NUM_SCI})", er_str)
        if m_arrow:
            old_val = _parse_float(m_arrow.group(1))
            new_val = _parse_float(m_arrow.group(2))
    if new_val is None:
        val_matches = [
            m for m in re.finditer(
                rf"(?:改为|修改为|更新为|调整为|设为|变为|改成|换成|\bto\b|->|→|=>)\s*({_NUM_SCI})",
                er_str,
                flags=re.IGNORECASE,
            )
            if not any(ks <= m.start() and m.end() <= ke for ks, ke in keep_spans)
        ]
        if not val_matches:
            val_matches = [
                m for m in re.finditer(rf"(?<![=<>!])=\s*({_NUM_SCI})", er_str, flags=re.IGNORECASE)
                if not any(ks <= m.start() and m.end() <= ke for ks, ke in keep_spans)
                and not re.search(r"\b(?:x|y|t|n|p|k|m|r|ph|temp|id|col|row|panel|fig)\s*$", er_str[: m.start()], flags=re.IGNORECASE)
            ]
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
    """Resolve exact panel, table, row key (longest-first boundary match), column, old/new values, and protected rows.

    Iterates across ALL bound panels (never hardcoding bound_panels[0]), masks numeric value transition spans before
    matching numeric X-keys, avoids false-triggering on schematic node renames (e.g. 'T cell'), and flags ambiguity.
    """
    raw_er = workorder.get("edit_request")
    if not raw_er or not bound_panels:
        return {
            "has_request": False, "panel_letter": None, "data_id": None,
            "row_key": None, "col_name": None,
            "old_value": None, "old_value_source": "", "new_value": None,
            "protected_rows": [], "candidate_targets": [], "clauses": [],
            "raw_text": "", "error": "",
        }

    def _panel_meta(bp: BoundPanel) -> tuple[str, list[str], list[str]]:
        xc = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        ycs = _split_col_list(bp.panel.spec.y or bp.data_spec.value, bp.table)
        rks = [rw.get(xc, "").strip() for rw in bp.table.rows if rw.get(xc, "").strip()]
        return xc, ycs, rks

    def _lookup_table_old(bp: BoundPanel, xc: str, rk: Optional[str], cname: Optional[str]) -> Optional[float]:
        if not rk or not cname:
            return None
        for rw in bp.table.rows:
            if _num_keys_equal(rw.get(xc, ""), rk):
                return _parse_float(rw.get(cname, ""))
        return None

    # Structured dict form: scan all bound panels for the matching row/panel
    if isinstance(raw_er, dict):
        er_row = raw_er.get("row") or raw_er.get("row_key") or raw_er.get("catalyst") or raw_er.get("key") or raw_er.get("sample")
        er_col = raw_er.get("column") or raw_er.get("col") or raw_er.get("field")
        er_panel_hint = str(raw_er.get("panel") or raw_er.get("panel_letter") or "").strip().lower()
        er_data_hint = str(raw_er.get("data_id") or raw_er.get("table") or "").strip()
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
            chosen_bp = bound_panels[0]
            chosen_xc, chosen_ycs, chosen_rks = _panel_meta(chosen_bp)
            matched_bp = False
            for cand_bp in bound_panels:
                if er_panel_hint and cand_bp.panel.letter.lower() != er_panel_hint:
                    continue
                if er_data_hint:
                    dh_norm = er_data_hint.replace("\\", "/").lower()
                    df_norm = (cand_bp.data_spec.file or "").replace("\\", "/").lower()
                    if (
                        cand_bp.data_spec.id.lower() != dh_norm
                        and df_norm != dh_norm
                        and not df_norm.endswith("/" + dh_norm)
                        and Path(df_norm).name != Path(dh_norm).name
                    ):
                        continue
                xc, ycs, rks = _panel_meta(cand_bp)
                hit_rk = next((k for k in rks if k == rk_s), None) or next((k for k in rks if _num_keys_equal(k, rk_s)), None)
                if hit_rk is not None:
                    rk_s = hit_rk
                    chosen_bp, chosen_xc, chosen_ycs, chosen_rks = cand_bp, xc, ycs, rks
                    matched_bp = True
                    break
            col_res = _resolve_col_selector(str(er_col), chosen_bp.table) if er_col else (chosen_ycs[0] if chosen_ycs else None)
            if not matched_bp:
                all_rks = sorted({k for bp_i in bound_panels for k in _panel_meta(bp_i)[2]})
                return {
                    "has_request": True, "panel_letter": chosen_bp.panel.letter, "data_id": chosen_bp.data_spec.id,
                    "row_key": rk_s, "col_name": col_res,
                    "old_value": er_old, "old_value_source": "clause" if er_old is not None else "",
                    "new_value": er_new, "protected_rows": prot_list, "candidate_targets": [rk_s],
                    "clauses": [{"kind": "edit", "text": json.dumps(raw_er, ensure_ascii=False)}],
                    "raw_text": json.dumps(raw_er, ensure_ascii=False),
                    "error": f"requested row_key {rk_s!r} not found in table keys {all_rks}",
                }
            old_src = "clause" if er_old is not None else "table"
            if er_old is None:
                er_old = _lookup_table_old(chosen_bp, chosen_xc, rk_s, col_res)
            return {
                "has_request": True, "panel_letter": chosen_bp.panel.letter, "data_id": chosen_bp.data_spec.id,
                "row_key": rk_s, "col_name": col_res,
                "old_value": er_old, "old_value_source": old_src if er_old is not None else "",
                "new_value": er_new, "protected_rows": prot_list, "candidate_targets": [rk_s],
                "clauses": [{"kind": "edit", "text": json.dumps(raw_er, ensure_ascii=False)}],
                "raw_text": json.dumps(raw_er, ensure_ascii=False), "error": "",
            }
        # Dict without explicit row key (e.g. schematic rename edit_request) -> check if it has description/text
        desc = " ".join(str(v) for v in raw_er.values() if isinstance(v, str))
        if not desc:
            return {
                "has_request": False, "panel_letter": None, "data_id": None,
                "row_key": None, "col_name": None,
                "old_value": None, "old_value_source": "", "new_value": None,
                "protected_rows": [], "candidate_targets": [], "clauses": [],
                "raw_text": "", "error": "",
            }
        er_str = desc
    elif isinstance(raw_er, str):
        er_str = raw_er.strip()
    else:
        return {
            "has_request": False, "panel_letter": None, "data_id": None,
            "row_key": None, "col_name": None,
            "old_value": None, "old_value_source": "", "new_value": None,
            "protected_rows": [], "candidate_targets": [], "clauses": [],
            "raw_text": "", "error": "",
        }

    clause_info = parse_edit_request_clauses(er_str)
    clauses_out = list(clause_info["clauses"])
    keep_clause_spans = list(clause_info["keep_spans"])
    er_old = clause_info["old_value_hint"]
    er_new = clause_info["new_value_hint"]

    # Mask numeric old/new transition spans ("from 8.8e-7 to 1.5e-6", "10 -> 20", "to 20") before matching numeric X-keys;
    # never mask bare "=" so coordinate selectors like "x = 0.1" or "x = 0" remain matchable row keys!
    _NUM_SCI_R = r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
    val_trans_spans: list[tuple[int, int]] = []
    for vp in (
        rf"(?:from|从|由)\s*{_NUM_SCI_R}\s*(?:to|改为|修改为|更新为|调整为|变为|改成|换成|->|→|=>)\s*{_NUM_SCI_R}",
        rf"{_NUM_SCI_R}\s*(?:->|→|=>)\s*{_NUM_SCI_R}",
        rf"(?:\bto\b|改为|修改为|更新为|调整为|设为|变为|改成|换成)\s*{_NUM_SCI_R}",
    ):
        for vm in re.finditer(vp, er_str, flags=re.IGNORECASE):
            val_trans_spans.append((vm.start(), vm.end()))

    _GENERIC_SHEET_NAMES = frozenset({"data", "sheet", "sheet1", "sheet2", "table", "table1", "source", "results", "summary"})
    _REF_PREFIX_RE = re.compile(
        r"(?:\b(?:figure|figs?|sheet|table|panel|step|row|col(?:umn)?|no\.?|extended\s+data\s+fig\.?)\s*|#\s*)$",
        re.IGNORECASE,
    )
    _STANDALONE_NUM_RE = re.compile(rf"(?<![A-Za-z0-9/_.\-])({_NUM_SCI_R})(?![A-Za-z0-9/_.\-])")
    er_compact_alnum = re.sub(r"[^a-z0-9]+", "", er_str.lower()).replace("figure", "fig")

    def _sheet_alias_hit(bp: BoundPanel) -> int:
        sn = (bp.table.sheet_name or "").strip()
        if len(sn) >= 3:
            sn_low = sn.lower()
            if sn_low in _GENERIC_SHEET_NAMES:
                if re.search(rf"\bsheet\s+['\"]?{re.escape(sn)}['\"]?(?![A-Za-z0-9])", er_str, re.IGNORECASE):
                    return 1
            elif re.search(rf"(?<![A-Za-z0-9]){re.escape(sn)}(?![A-Za-z0-9])", er_str, re.IGNORECASE):
                return 1
            # Compact alias (e.g. "Figure 3b" <-> "fig3b")
            sn_c = re.sub(r"[^a-z0-9]+", "", sn_low).replace("figure", "fig")
            if len(sn_c) >= 4 and re.search(r"\d", sn_c) and sn_c in er_compact_alnum:
                return 1
        stem = Path(bp.data_spec.file or "").stem.strip().lower()
        if len(stem) >= 4 and stem not in _GENERIC_SHEET_NAMES:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(stem)}(?![A-Za-z0-9])", er_str, re.IGNORECASE):
                return 1
            st_c = re.sub(r"[^a-z0-9]+", "", stem).replace("figure", "fig")
            m_fg = re.search(r"fig\d+[a-z]?", st_c)
            if m_fg and m_fg.group(0) in er_compact_alnum:
                return 1
        return 0

    def _eval_panel(bp: BoundPanel) -> tuple[tuple[int, int, int, int, int, int], BoundPanel, str, list[str], list[str], list[tuple[int, int, str]], Optional[str]]:
        xc, ycs, rks = _panel_meta(bp)
        uniq_rks = sorted(set(rks), key=lambda s: (-len(s), s))
        m_spans: list[tuple[int, int, str]] = []
        for kv in uniq_rks:
            is_num_key = (_parse_float(kv) is not None)
            pat = re.compile(rf"(?<![A-Za-z0-9/_.\-]){re.escape(kv)}(?![A-Za-z0-9/_.\-])")
            for m in pat.finditer(er_str):
                s0, e0 = m.start(), m.end()
                if any(ms <= s0 and e0 <= me for ms, me, _ in m_spans):
                    continue
                if is_num_key and (
                    any(vs <= s0 and e0 <= ve for vs, ve in val_trans_spans)
                    or _REF_PREFIX_RE.search(er_str[max(0, s0 - 24):s0])
                ):
                    continue
                m_spans.append((s0, e0, kv))
        # Numeric float-equivalence fallback (e.g. request mentions "0.0001" while sheet stores "1E-4")
        num_rks = [kv for kv in uniq_rks if _parse_float(kv) is not None]
        if num_rks:
            for nm in _STANDALONE_NUM_RE.finditer(er_str):
                s0, e0 = nm.start(1), nm.end(1)
                if any(ms <= s0 and e0 <= me for ms, me, _ in m_spans):
                    continue
                if any(vs <= s0 and e0 <= ve for vs, ve in val_trans_spans):
                    continue
                if _REF_PREFIX_RE.search(er_str[max(0, s0 - 24):s0]):
                    continue
                tok = nm.group(1)
                for kv in num_rks:
                    if _num_keys_equal(tok, kv):
                        m_spans.append((s0, e0, kv))
                        break
        # Explicit column mention (case-insensitive, prefer plotted y_cols first, then non-error columns)
        col_hit: Optional[str] = None
        for col_pool in (ycs, [c for c in bp.table.columns if c != xc and not _ERR_COL_HINT_RE.search(c)]):
            for cname in sorted(col_pool, key=lambda s: (-len(s), s)):
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(cname)}(?![A-Za-z0-9_])", er_str, flags=re.IGNORECASE):
                    col_hit = cname
                    break
            if col_hit is not None:
                break
        panel_mentioned = 1 if re.search(rf"\bpanel\s+{re.escape(bp.panel.letter)}\b", er_str, re.IGNORECASE) else 0
        sheet_mentioned = _sheet_alias_hit(bp)
        col_matched = 1 if col_hit is not None else 0
        if col_hit is None and ycs:
            col_hit = ycs[0]
        old_val_matched = 0
        if er_old is not None and col_hit and m_spans:
            for _, _, kv in m_spans:
                tv = _lookup_table_old(bp, xc, kv, col_hit)
                if tv is not None and math.isclose(tv, er_old, rel_tol=1e-4, abs_tol=1e-12):
                    old_val_matched = 1
                    break
        uniq_k = len({kv for _, _, kv in m_spans})
        max_klen = max((len(kv) for _, _, kv in m_spans), default=0)
        score = (panel_mentioned, 1 if uniq_k > 0 else 0, old_val_matched, sheet_mentioned, col_matched, max_klen)
        return score, bp, xc, ycs, rks, m_spans, col_hit

    evaluated = [_eval_panel(bp) for bp in bound_panels]
    evaluated.sort(key=lambda item: item[0], reverse=True)
    _, bp0, x_col0, y_cols0, row_keys, matched_spans, er_col = evaluated[0]

    matched_keys: list[str] = []
    for _, _, kv in sorted(matched_spans, key=lambda t: t[0]):
        if kv not in matched_keys:
            matched_keys.append(kv)

    # Check if this string is actually a data-edit request (avoid false-triggering on node renames like "T cell"!)
    explicit_data_kw = bool(
        re.search(
            r"(?:\b(?:data\s+cell|table\s+cell|bar\s+value|row\s+value|data\s+value|data\s+table|propagat\w*)\b|数据表|表格|柱状图|折线图|散点图|误差棒|比值数据)",
            er_str,
            re.IGNORECASE,
        )
    )
    is_data_edit_str = bool(
        (matched_keys and (er_new is not None or explicit_data_kw or re.search(r"\b(?:update|change|modify|set|adjust)\b|改为|修改为|更新为|调整为|修改|更改|更新|调整|变更|设为", er_str, re.IGNORECASE)))
        or (er_new is not None and not re.search(r"\b(?:rename|relabel|font|color|stroke|fill|width|height|dpi|px|pt|mm)\b", er_str, re.IGNORECASE))
        or explicit_data_kw
    )
    if not is_data_edit_str:
        return {
            "has_request": False, "panel_letter": None, "data_id": None,
            "row_key": None, "col_name": None,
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
        after_raw = er_str[e0 : min(len(er_str), e0 + 20)]
        before_raw = er_str[max(0, s0 - 18) : s0]
        # Stop context window at clause punctuation so "Update WT to 42, keep KO unchanged." never marks WT as kept!
        after_ctx = re.split(r"[,;.\n，；。]", after_raw, maxsplit=1)[0]
        before_ctx = re.split(r"[,;.\n，；。]", before_raw)[-1]
        if re.search(r"(?:保持|不变|unchanged|keep|retain|remains)", after_ctx + " " + before_ctx, re.IGNORECASE):
            keep_keys.add(kv)

    protected_rows = [k for k in matched_keys if k in keep_keys]
    edit_cands = [k for k in matched_keys if k not in keep_keys]

    # Attach matched keys onto each parsed clause for auditability in work/edit_request_parse.json
    for cl in clauses_out:
        ctext = cl["text"]
        c_nums = [nm.group(1) for nm in _STANDALONE_NUM_RE.finditer(ctext)]
        cl["keys"] = [
            k for k in matched_keys
            if re.search(rf"(?<![A-Za-z0-9/_.\-]){re.escape(k)}(?![A-Za-z0-9/_.\-])", ctext)
            or (_parse_float(k) is not None and any(_num_keys_equal(cn, k) for cn in c_nums))
        ]

    if len(edit_cands) == 1:
        resolved_key = edit_cands[0]
        old_src = "clause" if er_old is not None else "table"
        if er_old is None:
            er_old = _lookup_table_old(bp0, x_col0, resolved_key, er_col)
        return {
            "has_request": True,
            "panel_letter": bp0.panel.letter,
            "data_id": bp0.data_spec.id,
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
            r"(?:change|update|modify|set|edit|alter|replace|adjust|将|把)\b(?:(?!\.(?:\s|$))[^;。\n])*?(?:from\s+-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\s+to|改为|修改为|更新为|调整为|变为|->|→)\s*-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?",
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
                er_old = _lookup_table_old(bp0, x_col0, resolved_key, er_col)
            return {
                "has_request": True,
                "panel_letter": bp0.panel.letter,
                "data_id": bp0.data_spec.id,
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
            "panel_letter": bp0.panel.letter,
            "data_id": bp0.data_spec.id,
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
        "panel_letter": bp0.panel.letter,
        "data_id": bp0.data_spec.id,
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
    total_marks_n = 0
    total_err_n = 0
    total_cats_n = 0
    total_leg_n = 0

    if declared_panel_count > len(bound_panels):
        msg = f"only {len(bound_panels)}/{declared_panel_count} declared panel(s) bound"
        if d_errs:
            msg += f" ({d_errs[0]})"
        dt2_issues.append(msg)
        dt4_issues.append(msg)

    geo_vals, geo_by_row, scatter_x_by_row = _extract_geometry_maps(svg_text)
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

        chart_kind = bp.panel.spec.chart.lower()
        is_log_panel = (bp.y_scale == "log" or bp.x_scale == "log")
        is_box_rep = (panel_el.attrib.get("data-box-mode") == "replicates")
        is_bar_rep = (panel_el.attrib.get("data-bar-mode") == "replicates")
        legend_items = [
            e for e in panel_el.iter()
            if "data-legend-item" in e.attrib.get("class", "")
        ]
        legend_cats = [e.attrib.get("data-category", "") for e in legend_items]
        legend_colors = [e.attrib.get("data-color", "").lower() for e in legend_items]

        mark_els = [e for e in panel_el.iter() if "data-mark" in e.attrib.get("class", "")]
        total_marks_n += len(mark_els)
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
        total_cats_n += len(used_cats)
        total_leg_n += len(legend_cats)

        # DT1: Legend entries equal used categories (heatmap checks colorbar; single-series hbar/numeric-bar/line uses axis labels)
        x_col = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        y_cols = _split_col_list(bp.panel.spec.y or bp.data_spec.value, bp.table)
        err_spec = "" if chart_kind == "stacked_bar" else (bp.panel.spec.err or bp.data_spec.err)
        err_cols = _split_col_list(err_spec, bp.table) if err_spec else []
        if chart_kind == "heatmap":
            has_cb = any("data-colorbar" in e.attrib.get("class", "") for e in panel_el.iter())
            if not has_cb:
                dt1_issues.append(f"panel {letter}: heatmap colorbar missing")
        elif (
            (chart_kind == "hbar" and len(y_cols) == 1)
            or (chart_kind in ("line", "scatter") and len(y_cols) == 1 and not bp.data_spec.legend.strip())
            or (chart_kind == "bar" and len(y_cols) == 1 and used_cats and all(_parse_float(c) is not None for c in used_cats))
        ):
            pass
        else:
            if set(legend_cats) != set(used_cats) or len(legend_cats) != len(set(legend_cats)):
                dt1_issues.append(f"panel {letter}: legend={legend_cats} != used={used_cats}")
            if expected_legend_override is not None and set(expected_legend_override) != set(used_cats):
                dt1_issues.append(f"panel {letter}: workorder legend {expected_legend_override} disagrees with data {used_cats}")

        # DT2: Drawn categories equal source table categories (ignoring non-numeric ND/NaN or is_log <= 0 rows)
        if chart_kind in ("bar", "hbar", "box") and len(y_cols) == 1:
            expected_cats = [
                r.get(x_col, "")
                for r in bp.table.rows
                if r.get(x_col, "")
                and (lambda fv: fv is not None and (not is_log_panel or fv > 0))(_parse_float(r.get(y_cols[0], "")))
            ]
        else:
            expected_cats = [
                yc
                for yc in y_cols
                if any(
                    (chart_kind != "scatter" or _parse_float(r.get(x_col, "")) is not None)
                    and (lambda fv: fv is not None and (not is_log_panel or fv > 0))(_parse_float(r.get(yc, "")))
                    for r in bp.table.rows
                )
            ]
        if set(used_cats) != set(expected_cats):
            dt2_issues.append(f"panel {letter}: drawn={used_cats} != table={expected_cats}")

        # DT3: Distinct colors across discrete categories (skip continuous-color heatmap)
        if chart_kind != "heatmap":
            color_list = [used_colors_by_cat[c] for c in used_cats if c in used_colors_by_cat]
            if len(color_list) != len(set(color_list)) or len(legend_colors) != len(set(legend_colors)):
                dt3_issues.append(f"panel {letter}: duplicate color across categories ({color_list})")

        # Paired value/error column audit (catches swapping series A's error column with series B's!)
        for s_idx, yc in enumerate(y_cols):
            if s_idx < len(err_cols) and err_cols[s_idx]:
                pair_err = check_paired_error_column(yc, err_cols[s_idx], bp.table)
                if pair_err:
                    dt4_issues.append(f"panel {letter}: {pair_err}")

        # DT4: Every mark's geometry-recomputed value (incl. scatter cx) AND error-bar endpoints equal source table cells!
        base_tol = max(0.02, 0.015 * ((bp.y_max - bp.y_min) or 1.0))
        x_base_tol = max(0.02, 0.015 * ((bp.x_max - bp.x_min) or 1.0))
        expected_err_n = 0
        if is_box_rep:
            seen_g: list[str] = []
            for row in bp.table.rows:
                k = row.get(x_col, "").strip()
                if k and k not in seen_g:
                    seen_g.append(k)
            for k in seen_g:
                for yc in y_cols:
                    g_vals = sorted(
                        fv for rw in bp.table.rows
                        if rw.get(x_col, "").strip() == k
                        for fv in [_parse_float(rw.get(yc, ""))]
                        if fv is not None and (not is_log_panel or fv > 0)
                    )
                    if not g_vals:
                        continue
                    exp_med = _quantile(g_vals, 0.50)
                    tol_v = _log_or_lin_tol(exp_med, is_log_panel, base_tol)
                    obs_v = geo_vals.get((letter, k, yc))
                    if obs_v is None:
                        dt4_issues.append(f"panel {letter}: missing box median mark for ({k}, {yc})")
                    elif abs(obs_v - exp_med) > tol_v:
                        dt4_issues.append(f"panel {letter}: ({k}, {yc}) box median geom={_fmt_val_msg(obs_v)} != expected={_fmt_val_msg(exp_med)}")
        elif is_bar_rep:
            seen_g_b: list[str] = []
            for row in bp.table.rows:
                k = row.get(x_col, "").strip()
                if k and k not in seen_g_b:
                    seen_g_b.append(k)
            for k in seen_g_b:
                for yc in y_cols:
                    g_vals = [
                        fv for rw in bp.table.rows
                        if rw.get(x_col, "").strip() == k
                        for fv in [_parse_float(rw.get(yc, ""))]
                        if fv is not None and (not is_log_panel or fv > 0)
                    ]
                    if not g_vals:
                        continue
                    exp_mean, exp_sd = _mean_sd(g_vals)
                    tol_v = _log_or_lin_tol(exp_mean, is_log_panel, base_tol)
                    obs_v = geo_vals.get((letter, k, yc))
                    if obs_v is None:
                        dt4_issues.append(f"panel {letter}: missing replicate bar mark for ({k}, {yc})")
                    elif abs(obs_v - exp_mean) > tol_v:
                        dt4_issues.append(f"panel {letter}: ({k}, {yc}) replicate bar mean geom={_fmt_val_msg(obs_v)} != expected={_fmt_val_msg(exp_mean)}")
                    if exp_sd > 0:
                        expected_err_n += 1
                        ep = err_endpoints.get((letter, k, yc))
                        if ep is None:
                            dt4_issues.append(f"panel {letter}: missing replicate SD error bar for ({k}, {yc})")
                        else:
                            exp_hi = min(bp.y_max, exp_mean + exp_sd)
                            exp_lo = max(bp.y_min, exp_mean - exp_sd)
                            tol_hi = _log_or_lin_tol(exp_hi, is_log_panel, base_tol)
                            tol_lo = _log_or_lin_tol(exp_lo, is_log_panel, base_tol)
                            if abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                                dt4_issues.append(
                                    f"panel {letter}: ({k}, {yc}) replicate SD endpoints=({_fmt_val_msg(ep[1])},{_fmt_val_msg(ep[0])}) "
                                    f"!= expected=({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})"
                                )
        else:
            for r_i, row in enumerate(bp.table.rows):
                k = row.get(x_col, "")
                row_id = f"r{row.get('_row_idx', str(r_i + 1))}"
                xv_sc = _parse_float(k) if chart_kind == "scatter" else None
                if chart_kind == "scatter" and xv_sc is None:
                    continue
                for s_idx, yc in enumerate(y_cols):
                    expected_v = _parse_float(row.get(yc, ""))
                    if expected_v is None or (is_log_panel and expected_v <= 0):
                        continue
                    tol_v = _log_or_lin_tol(expected_v, is_log_panel, base_tol)
                    ev_f: Optional[float] = None
                    if s_idx < len(err_cols) and chart_kind not in ("heatmap", "stacked_bar"):
                        ev_f = _parse_float(row.get(err_cols[s_idx], ""))
                        if ev_f is not None and ev_f != 0:
                            expected_err_n += 1
                    obs_v = geo_by_row.get((letter, row_id, yc))
                    if obs_v is None:
                        obs_v = geo_vals.get((letter, k, yc))
                    if obs_v is None:
                        dt4_issues.append(f"panel {letter}: missing mark for ({k}, {yc})")
                    elif abs(obs_v - expected_v) > tol_v:
                        dt4_issues.append(f"panel {letter}: ({k}, {yc}) geom={_fmt_val_msg(obs_v)} != cell={_fmt_val_msg(expected_v)}")
                    if chart_kind == "scatter" and xv_sc is not None:
                        obs_x = scatter_x_by_row.get((letter, row_id, yc))
                        if obs_x is not None and abs(obs_x - xv_sc) > x_base_tol:
                            dt4_issues.append(f"panel {letter}: scatter ({row_id}, {yc}) x_geom={_fmt_val_msg(obs_x)} != x_cell={_fmt_val_msg(xv_sc)}")
                    if ev_f is not None and ev_f != 0:
                        ev_mag = abs(ev_f)
                        ep = err_endpoints.get((letter, k, yc))
                        if ep is None:
                            dt4_issues.append(f"panel {letter}: missing error bar for ({k}, {yc})")
                        else:
                            exp_hi = min(bp.y_max, expected_v + ev_mag)
                            exp_lo = max(bp.y_min, expected_v - ev_mag)
                            tol_hi = _log_or_lin_tol(exp_hi, is_log_panel, base_tol)
                            tol_lo = _log_or_lin_tol(exp_lo, is_log_panel, base_tol)
                            if abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                                dt4_issues.append(
                                    f"panel {letter}: ({k}, {yc}) error-bar endpoints=({_fmt_val_msg(ep[1])},{_fmt_val_msg(ep[0])}) "
                                    f"!= expected=({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})"
                                )

        total_err_n += expected_err_n
        if expected_err_n > 0:
            err_els = [
                e for e in panel_el.iter()
                if "error-bar" in e.attrib.get("class", "") or e.attrib.get("id", "").startswith("err-mark-")
            ]
            if len(err_els) < expected_err_n:
                dt4_issues.append(f"panel {letter}: missing error bars (observed={len(err_els)}, expected={expected_err_n})")

    n_bp = len(bound_panels)
    checks.append({
        "id": "DT1",
        "target": "legend equals used set",
        "method": "svg_legend_vs_marks",
        "expected": "exact match",
        "observed": f"{n_bp} panel(s) legend aligned ({total_leg_n} items)" if not dt1_issues else "; ".join(dt1_issues),
        "verdict": "pass" if not dt1_issues else "fail",
    })
    checks.append({
        "id": "DT2",
        "target": "categories equal data",
        "method": "svg_marks_vs_table",
        "expected": "exact match",
        "observed": f"{n_bp} panel(s), {total_marks_n} marks match table categories" if not dt2_issues else "; ".join(dt2_issues),
        "verdict": "pass" if not dt2_issues else "fail",
    })
    checks.append({
        "id": "DT3",
        "target": "distinct category colors",
        "method": "svg_fill_uniqueness",
        "expected": "all unique",
        "observed": f"{total_cats_n} discrete categories use distinct fills" if not dt3_issues else "; ".join(dt3_issues),
        "verdict": "pass" if not dt3_issues else "fail",
    })
    checks.append({
        "id": "DT4",
        "target": "plotted marks, paired error columns & error-bar endpoints equal table cells",
        "method": "svg_geometry_readback",
        "expected": "all marks, paired error columns, and error-bar endpoints match table",
        "observed": f"{total_marks_n} marks & {total_err_n} error bars verified against table" if not dt4_issues else "; ".join(dt4_issues),
        "verdict": "pass" if not dt4_issues else "fail",
    })

    # DT7: Axis-title semantics (catch unresolved blank Excel column placeholders like "G"/"Unnamed"/"col_1", never gene symbols like "COL1")
    dt7_fails: list[str] = []
    dt7_warns: list[str] = []
    for bp in bound_panels:
        ltr = bp.panel.letter
        ckind = bp.panel.spec.chart.lower()
        x_col = _resolve_col_selector(bp.panel.spec.x or bp.data_spec.key or (bp.table.columns[0] if bp.table.columns else ""), bp.table)
        xl_el = next((el for el in root.iter() if el.attrib.get("id") == f"xlabel-{ltr}"), None)
        yl_el = next((el for el in root.iter() if el.attrib.get("id") == f"ylabel-{ltr}"), None)
        xl_txt = " ".join("".join(xl_el.itertext()).split()).strip() if xl_el is not None else ""
        yl_txt = " ".join("".join(yl_el.itertext()).split()).strip() if yl_el is not None else ""
        # hbar and heatmap place category x_col on the Y-axis and value axis on X-axis (hbar)
        cat_txt = yl_txt if ckind in ("hbar", "heatmap") else xl_txt
        val_txt = xl_txt if ckind == "hbar" else yl_txt
        cat_axis_name = "Y-axis" if ckind in ("hbar", "heatmap") else "X-axis"
        val_axis_name = "X-axis" if ckind == "hbar" else "Y-axis"
        if (x_col in bp.table.blank_header_cols and cat_txt == x_col) or re.match(r"^(?:unnamed.*|col[_\s]+\d+)$", cat_txt, re.I):
            dt7_fails.append(f"panel {ltr}: unresolved placeholder {cat_axis_name} label {cat_txt!r} (set xlabel=/ylabel= or legend=)")
        if val_txt in ("%", "(%)"):
            dt7_warns.append(f"panel {ltr}: bare unit {val_axis_name} label {val_txt!r} (include quantity name or ylabel=)")
    checks.append({
        "id": "DT7",
        "target": "chart axis titles are semantically meaningful (no unresolved spreadsheet column placeholders)",
        "method": "svg_axis_label_audit",
        "expected": "meaningful X/Y axis titles",
        "observed": "; ".join(dt7_fails) if dt7_fails else ("; ".join(dt7_warns) if dt7_warns else f"{n_bp} panel(s) axis titles semantically valid"),
        "verdict": "fail" if dt7_fails else ("warn" if dt7_warns else "pass"),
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

    geo_vals, geo_by_row, _ = _extract_geometry_maps(svg_text)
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
            exp_err = sum(1 for m in marks if (_parse_float(m.attrib.get("data-err", "")) or 0.0) != 0.0)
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
        pel_chart = pel.attrib.get("data-chart", "bar").lower()
        pel_is_log = (
            pel.attrib.get("data-y-scale", "linear").lower() == "log"
            or pel.attrib.get("data-x-scale", "linear").lower() == "log"
        )
        pel_box_rep = (pel.attrib.get("data-box-mode") == "replicates")
        pel_bar_rep = (pel.attrib.get("data-bar-mode") == "replicates")
        base_tol = max(0.025, 0.015 * (((y_max - y_min) if (y_min is not None and y_max is not None) else 1.0) or 1.0))

        # Verify rendered mark geometry & error-bar endpoints against mark attributes
        for me in marks:
            k = me.attrib.get("data-key", "")
            c = me.attrib.get("data-col", "")
            rid = me.attrib.get("data-row", "")
            dv = _parse_float(me.attrib.get("data-value", ""))
            de = _parse_float(me.attrib.get("data-err", ""))
            gv = geo_by_row.get((letter, rid, c)) if rid else None
            if gv is None:
                gv = geo_vals.get((letter, k, c))
            tol_v = _log_or_lin_tol(dv, pel_is_log, base_tol) if dv is not None else base_tol
            if dv is not None and gv is not None and abs(gv - dv) > tol_v:
                dt4_err.append(f"{pid}: mark ({k}, {c}) geom={_fmt_val_msg(gv)} != data-value={_fmt_val_msg(dv)}")
            if de is not None and de != 0 and dv is not None and y_min is not None and y_max is not None:
                de_mag = abs(de)
                ep = err_eps.get((letter, k, c))
                if ep is None:
                    dt4_err.append(f"{pid}: missing error-bar line for ({k}, {c})")
                else:
                    exp_hi = min(y_max, dv + de_mag)
                    exp_lo = max(y_min, dv - de_mag)
                    tol_hi = _log_or_lin_tol(exp_hi, pel_is_log, base_tol)
                    tol_lo = _log_or_lin_tol(exp_lo, pel_is_log, base_tol)
                    if abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                        dt4_err.append(
                            f"{pid}: error-bar ({k}, {c}) endpoints=({_fmt_val_msg(ep[1])},{_fmt_val_msg(ep[0])}) != expected=({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})"
                        )

        # Cross-check paired error column & raw table cells directly when table is available on disk
        tid = pel.attrib.get("data-table", "")
        if tid in tables_by_id:
            tbl, dspec = tables_by_id[tid]
            y_cols_s = pel.attrib.get("data-y-cols", "") or dspec.value
            err_cols_s = "" if pel_chart == "stacked_bar" else (pel.attrib.get("data-err-cols", "") or dspec.err)
            y_cols = _split_col_list(y_cols_s, tbl)
            err_cols = _split_col_list(err_cols_s, tbl)
            x_col = _resolve_col_selector(pel.attrib.get("data-x-col", "") or dspec.key or (tbl.columns[0] if tbl.columns else ""), tbl)
            for si, yc in enumerate(y_cols):
                if si < len(err_cols) and err_cols[si]:
                    pair_err = check_paired_error_column(yc, err_cols[si], tbl)
                    if pair_err:
                        dt4_err.append(f"{pid}: {pair_err}")
            if pel_box_rep:
                seen_bg: list[str] = []
                for rw in tbl.rows:
                    k = rw.get(x_col, "").strip()
                    if k and k not in seen_bg:
                        seen_bg.append(k)
                for k in seen_bg:
                    for yc in y_cols:
                        g_vals = sorted(
                            fv for rw in tbl.rows if rw.get(x_col, "").strip() == k
                            for fv in [_parse_float(rw.get(yc, ""))]
                            if fv is not None and (not pel_is_log or fv > 0)
                        )
                        if not g_vals:
                            continue
                        exp_med = _quantile(g_vals, 0.50)
                        tol_v = _log_or_lin_tol(exp_med, pel_is_log, base_tol)
                        gv = geo_vals.get((letter, k, yc))
                        if gv is None or abs(gv - exp_med) > tol_v:
                            dt4_err.append(f"{pid}: saved box median ({k}, {yc}) geom={_fmt_val_msg(gv)} != table median {_fmt_val_msg(exp_med)}")
            elif pel_bar_rep:
                seen_bg_b: list[str] = []
                for rw in tbl.rows:
                    k = rw.get(x_col, "").strip()
                    if k and k not in seen_bg_b:
                        seen_bg_b.append(k)
                for k in seen_bg_b:
                    for yc in y_cols:
                        g_vals = [
                            fv for rw in tbl.rows if rw.get(x_col, "").strip() == k
                            for fv in [_parse_float(rw.get(yc, ""))]
                            if fv is not None and (not pel_is_log or fv > 0)
                        ]
                        if not g_vals:
                            continue
                        exp_m, exp_sd = _mean_sd(g_vals)
                        tol_v = _log_or_lin_tol(exp_m, pel_is_log, base_tol)
                        gv = geo_vals.get((letter, k, yc))
                        if gv is None or abs(gv - exp_m) > tol_v:
                            dt4_err.append(f"{pid}: saved replicate bar mean ({k}, {yc}) geom={_fmt_val_msg(gv)} != table mean {_fmt_val_msg(exp_m)}")
                        if exp_sd > 0 and y_min is not None and y_max is not None:
                            ep = err_eps.get((letter, k, yc))
                            exp_hi = min(y_max, exp_m + exp_sd)
                            exp_lo = max(y_min, exp_m - exp_sd)
                            tol_hi = _log_or_lin_tol(exp_hi, pel_is_log, base_tol)
                            tol_lo = _log_or_lin_tol(exp_lo, pel_is_log, base_tol)
                            if ep is None or abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                                ep_str = f"({_fmt_val_msg(ep[1])},{_fmt_val_msg(ep[0])})" if ep is not None else "None"
                                dt4_err.append(f"{pid}: saved replicate SD ({k}, {yc}) endpoints={ep_str} != table ({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})")
            else:
                for ri, rw in enumerate(tbl.rows):
                    k = rw.get(x_col, "")
                    rid = f"r{rw.get('_row_idx', str(ri + 1))}"
                    if pel_chart == "scatter" and _parse_float(k) is None:
                        continue
                    for si, yc in enumerate(y_cols):
                        tv = _parse_float(rw.get(yc, ""))
                        if tv is None or (pel_is_log and tv <= 0):
                            continue
                        tol_v = _log_or_lin_tol(tv, pel_is_log, base_tol)
                        gv = geo_by_row.get((letter, rid, yc))
                        if gv is None:
                            gv = geo_vals.get((letter, k, yc))
                        if gv is None or abs(gv - tv) > tol_v:
                            dt4_err.append(f"{pid}: saved mark ({k}, {yc}) geom={_fmt_val_msg(gv)} != table cell {_fmt_val_msg(tv)}")
                        if si < len(err_cols) and err_cols[si] and pel_chart not in ("heatmap", "stacked_bar") and y_min is not None and y_max is not None:
                            te = _parse_float(rw.get(err_cols[si], ""))
                            if te is not None and te != 0:
                                te_mag = abs(te)
                                ep = err_eps.get((letter, k, yc))
                                exp_hi = min(y_max, tv + te_mag)
                                exp_lo = max(y_min, tv - te_mag)
                                tol_hi = _log_or_lin_tol(exp_hi, pel_is_log, base_tol)
                                tol_lo = _log_or_lin_tol(exp_lo, pel_is_log, base_tol)
                                if ep is None or abs(ep[0] - exp_hi) > tol_hi or abs(ep[1] - exp_lo) > tol_lo:
                                    ep_str = f"({_fmt_val_msg(ep[1])},{_fmt_val_msg(ep[0])})" if ep is not None else "None"
                                    dt4_err.append(
                                        f"{pid}: saved error-bar ({k}, {yc}) endpoints={ep_str} != table ({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})"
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
    error_reason: str = "",
    base_layout: Optional[FigureLayout] = None,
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
    layout_base = base_layout if base_layout is not None else layout_figure(ledger)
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

    target_bp = next(
        (
            b
            for b in base_bound
            if (panel_letter is None or b.panel.letter == panel_letter)
            and (data_id is None or b.data_spec.id == data_id)
        ),
        base_bound[0],
    )
    x_col = _resolve_col_selector(target_bp.panel.spec.x or target_bp.data_spec.key or target_bp.table.columns[0], target_bp.table)
    y_cols = _split_col_list(target_bp.panel.spec.y or target_bp.data_spec.value, target_bp.table)
    use_col = _resolve_col_selector(col_name, target_bp.table) if col_name else y_cols[0]
    err_spec = target_bp.panel.spec.err or target_bp.data_spec.err
    err_cols = _split_col_list(err_spec, target_bp.table) if err_spec else []
    use_err_col = err_cols[y_cols.index(use_col)] if (use_col in y_cols and y_cols.index(use_col) < len(err_cols)) else ""

    chart_t = target_bp.panel.spec.chart.lower()
    is_log_t = (target_bp.y_scale == "log" or target_bp.x_scale == "log")
    # Detect replicate-group box mode
    is_box_rep = False
    if chart_t == "box":
        raw_ks = [r.get(x_col, "").strip() for r in target_bp.table.rows if r.get(x_col, "").strip()]
        is_box_rep = len(set(raw_ks)) < len(raw_ks)
    is_bar_rep, _ = _detect_bar_replicates(target_bp.panel.spec, target_bp.table, x_col, y_cols, err_cols, is_log_t)
    is_rep_group = is_box_rep or is_bar_rep

    # Pick target row: NEVER silently fall back to row 0 when an explicit row_key was requested!
    target_row_idx = None
    if row_key is not None:
        rk_req = str(row_key).strip()
        matching_idxs = [
            idx_r
            for idx_r, row in enumerate(target_bp.table.rows)
            if row.get(x_col, "").strip() == rk_req
        ] or [
            idx_r
            for idx_r, row in enumerate(target_bp.table.rows)
            if _num_keys_equal(row.get(x_col, ""), rk_req)
        ]
        if not matching_idxs:
            avail = [r.get(x_col, "") for r in target_bp.table.rows]
            return {
                "id": "DT5",
                "target": "single-cell data change propagation",
                "method": "copy_mutate_rebuild_geom_diff",
                "expected": f"exact row {row_key!r} present in table",
                "observed": f"requested row_key {row_key!r} not found in table keys {avail}",
                "verdict": "fail",
            }
        # For replicate-group box plots, pick the replicate row closest to the group median so mutating it shifts the median!
        if is_box_rep and len(matching_idxs) > 1:
            g_pairs = [
                (idx_r, fv)
                for idx_r in matching_idxs
                for fv in [_parse_float(target_bp.table.rows[idx_r].get(use_col, ""))]
                if fv is not None and (not is_log_t or fv > 0)
            ]
            if g_pairs:
                g_pairs.sort(key=lambda t: t[1])
                target_row_idx = g_pairs[len(g_pairs) // 2][0]
            else:
                target_row_idx = matching_idxs[0]
        elif is_bar_rep and len(matching_idxs) > 1:
            target_row_idx = next(
                (
                    idx_r for idx_r in matching_idxs
                    if (lambda fv: fv is not None and (not is_log_t or fv > 0))(_parse_float(target_bp.table.rows[idx_r].get(use_col, "")))
                ),
                matching_idxs[0],
            )
        else:
            target_row_idx = matching_idxs[0]
    else:
        # Pick the first drawable numeric row (or median row of first replicate group for box_rep)
        if is_box_rep:
            first_k = next((r.get(x_col, "").strip() for r in target_bp.table.rows if r.get(x_col, "").strip()), "")
            g_pairs = [
                (idx_r, fv)
                for idx_r, row in enumerate(target_bp.table.rows)
                if row.get(x_col, "").strip() == first_k
                for fv in [_parse_float(row.get(use_col, ""))]
                if fv is not None and (not is_log_t or fv > 0)
            ]
            if g_pairs:
                g_pairs.sort(key=lambda t: t[1])
                target_row_idx = g_pairs[len(g_pairs) // 2][0]
            else:
                target_row_idx = 0
        else:
            target_row_idx = next(
                (
                    idx_r
                    for idx_r, row in enumerate(target_bp.table.rows)
                    if (lambda fv: fv is not None and (not is_log_t or fv > 0))(_parse_float(row.get(use_col, "")))
                ),
                0,
            )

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

    if new_value is not None:
        use_new = float(new_value)
    elif is_log_t and old_val > 0:
        use_new = float(f"{old_val * 2.5:.6g}")
    else:
        use_new = round(old_val * 1.15 + 0.25, 2)

    svg_before = render_svg(layout_base, extra_panel_svgs=base_svgs)
    geo_before, geo_before_row, _ = _extract_geometry_maps(svg_before, panel_letter=target_bp.panel.letter)
    err_before = extract_error_bar_endpoints(svg_before, panel_letter=target_bp.panel.letter)

    # Mutate ONE cell on an isolated copy of the table (preserving its paired error column cell).
    # Preserve the v1 axis range whenever the updated values still fit inside it so unchanged bars
    # keep identical SVG pixel geometry across v1 -> v2_data_update.
    mut_table = copy.deepcopy(target_bp.table)
    mut_table.rows[target_row_idx][use_col] = str(use_new)
    v1_axes = {
        b.panel.spec.id: (b.y_min, b.y_max, list(b.y_ticks))
        for b in base_bound
        if b.y_ticks and b.y_scale != "log" and b.x_scale != "log"
    }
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
    geo_after, geo_after_row, _ = _extract_geometry_maps(svg_after, panel_letter=target_bp.panel.letter)
    err_after = extract_error_bar_endpoints(svg_after, panel_letter=target_bp.panel.letter)

    mut_bp = next((b for b in mut_bound if b.panel.letter == target_bp.panel.letter), mut_bound[0])
    target_k = (target_bp.panel.letter, use_key, use_col)
    target_rid = f"r{target_bp.table.rows[target_row_idx].get('_row_idx', str(target_row_idx + 1))}"
    target_rk = (target_bp.panel.letter, target_rid, use_col)

    # Expected rendered value after single-cell mutation (median for replicate-group box, cell value otherwise)
    expected_after_val = use_new
    if is_rep_group:
        mut_g_vals = sorted(
            fv
            for rw in mut_table.rows
            if rw.get(x_col, "").strip() == use_key.strip()
            for fv in [_parse_float(rw.get(use_col, ""))]
            if fv is not None and (not is_log_t or fv > 0)
        )
        if mut_g_vals:
            expected_after_val = _quantile(mut_g_vals, 0.50) if is_box_rep else _mean_sd(mut_g_vals)[0]

    v_before = geo_before_row.get(target_rk) if (not is_rep_group and target_rk in geo_before_row) else geo_before.get(target_k)
    v_after = geo_after_row.get(target_rk) if (not is_rep_group and target_rk in geo_after_row) else geo_after.get(target_k)
    span_mut = abs(mut_bp.y_max - mut_bp.y_min) or 1.0
    tol = (
        max(1e-15, 0.045 * abs(expected_after_val))
        if is_log_t
        else max(0.03, 0.015 * max(span_mut, abs(expected_after_val - old_val)))
    )
    problems: list[str] = []

    if v_after is None or abs(v_after - expected_after_val) > tol:
        problems.append(f"target {target_k} geom={v_after} != expected {expected_after_val}")
    move_eps = (1e-12 * max(1.0, abs(v_before)) if is_log_t else 1e-3) if v_before is not None else 1e-3
    if v_before is not None and v_after is not None and abs(v_after - v_before) <= move_eps and abs(expected_after_val - v_before) > tol:
        problems.append(f"target {target_k} did not move ({v_before} -> {v_after})")

    # Check target error-bar endpoints shifted cleanly to (new_value +/- abs(ev)) when error column exists
    if use_err_col and not is_rep_group and chart_t not in ("heatmap", "stacked_bar"):
        ev_target = _parse_float(mut_table.rows[target_row_idx].get(use_err_col, ""))
        if ev_target is not None and ev_target != 0:
            ev_t_mag = abs(ev_target)
            ep_after = err_after.get(target_k)
            exp_hi = min(mut_bp.y_max, use_new + ev_t_mag)
            exp_lo = max(mut_bp.y_min, use_new - ev_t_mag)
            tol_hi = max(1e-15, 0.045 * abs(exp_hi)) if is_log_t else tol
            tol_lo = max(1e-15, 0.045 * abs(exp_lo)) if is_log_t else tol
            if ep_after is None or abs(ep_after[0] - exp_hi) > tol_hi or abs(ep_after[1] - exp_lo) > tol_lo:
                problems.append(f"target error-bar endpoints={ep_after} != expected=({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})")

    unchanged_count = 0
    cmp_before = geo_before_row if (not is_rep_group and geo_before_row) else geo_before
    cmp_after = geo_after_row if (not is_rep_group and geo_after_row) else geo_after
    skip_k = target_rk if (not is_rep_group and geo_before_row) else target_k
    for k, orig_v in cmp_before.items():
        if k == skip_k:
            continue
        new_v = cmp_after.get(k)
        tol_o = max(1e-15, 0.045 * abs(orig_v)) if is_log_t else max(0.03, 0.015 * span_mut)
        if new_v is None or abs(new_v - orig_v) > tol_o:
            problems.append(f"non-target {k} drifted ({_fmt_val_msg(orig_v)} -> {_fmt_val_msg(new_v) if new_v is not None else None})")
        else:
            unchanged_count += 1
    for k, ep0 in err_before.items():
        if k == target_k:
            continue
        ep1 = err_after.get(k)
        tol_e0 = max(1e-15, 0.045 * abs(ep0[0])) if is_log_t else max(0.03, 0.015 * span_mut)
        tol_e1 = max(1e-15, 0.045 * abs(ep0[1])) if is_log_t else max(0.03, 0.015 * span_mut)
        if ep1 is None or abs(ep1[0] - ep0[0]) > tol_e0 or abs(ep1[1] - ep0[1]) > tol_e1:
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
        "expected": f"{use_key}.{use_col}: {_fmt_val_msg(old_val)} -> {_fmt_val_msg(expected_after_val)}; {unchanged_count} others unchanged",
        "observed": (
            f"{use_key}.{use_col} geom {_fmt_val_msg(v_before)}->{_fmt_val_msg(v_after)}; {unchanged_count} other marks & error bars unchanged"
            if not problems and v_before is not None and v_after is not None
            else "; ".join(problems)
        ),
        "verdict": "pass" if not problems else "fail",
        "panel_letter": target_bp.panel.letter,
        "data_id": target_bp.data_spec.id,
        "row_key": use_key,
        "column": use_col,
        "error_column": use_err_col,
        "before_value": old_val,
        "after_value": expected_after_val,
        "svg_after": svg_after,
        "bound_panels_after": mut_bound,
    }

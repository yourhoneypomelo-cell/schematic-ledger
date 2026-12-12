"""Native Matplotlib editable-vector chart toolkit (svg.fonttype='none') with table provenance & v2 propagation."""
from __future__ import annotations

import json
import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from . import DATA_PALETTE
from .tableio import (
    TableData,
    _extract_sheet_arg,
    _parse_float,
    apply_table_overrides,
    check_paired_error_column,
    load_table,
    resolve_data_path,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _has_cjk(*items: Any) -> bool:
    for it in items:
        if it and _CJK_RE.search(str(it)):
            return True
    return False


def _fmt_val(v: float) -> str:
    """Format numeric label preserving real precision (never silently truncating 0.125 -> 0.13)."""
    av = abs(float(v))
    if av == 0.0:
        return "0"
    if av >= 10000.0 or av < 1e-3:
        return f"{v:.2e}".replace("e-0", "e-").replace("e+0", "e+")
    if av >= 100.0:
        s = f"{v:.1f}"
    elif av >= 1.0:
        s = f"{v:.2f}"
    else:
        s = f"{v:.3f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _select_font_family(need_cjk: bool = False) -> list[str]:
    try:
        import matplotlib.font_manager as fm  # type: ignore

        avail = {f.name for f in fm.fontManager.ttflist}
    except Exception:
        avail = set()
    latin = [f for f in ("Arial", "Liberation Sans", "Helvetica", "DejaVu Sans") if not avail or f in avail]
    cjk = [
        f
        for f in ("Noto Sans CJK SC", "WenQuanYi Zen Hei", "Microsoft YaHei", "SimHei", "PingFang SC", "Source Han Sans SC")
        if f in avail
    ]
    if need_cjk and cjk:
        return cjk + latin + ["sans-serif"]
    return (latin or ["DejaVu Sans"]) + cjk + ["sans-serif"]


def setup_pub_style(*, need_cjk: bool = False, font_size: float = 8.0) -> None:
    """Configure publication Matplotlib rcParams: editable SVG text (svg.fonttype='none'), hairline spines."""
    import matplotlib  # type: ignore

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt  # type: ignore

    fonts = _select_font_family(need_cjk=need_cjk)
    plt.rcParams.update({
        "svg.fonttype": "none",
        "svg.hashsalt": "figkit-v100",
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "font.family": "sans-serif",
        "font.sans-serif": fonts,
        "axes.unicode_minus": False,
        "font.size": font_size,
        "axes.titlesize": font_size + 1.0,
        "axes.titleweight": "bold",
        "axes.labelsize": font_size + 0.2,
        "axes.labelweight": "bold",
        "xtick.labelsize": max(6.8, font_size - 0.5),
        "ytick.labelsize": max(6.8, font_size - 0.5),
        "legend.fontsize": max(6.8, font_size - 0.6),
        "axes.linewidth": 0.75,
        "xtick.major.width": 0.70,
        "ytick.major.width": 0.70,
        "xtick.major.size": 3.2,
        "ytick.major.size": 3.2,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.edgecolor": "#1E293B",
        "axes.labelcolor": "#0F172A",
        "xtick.color": "#1E293B",
        "ytick.color": "#1E293B",
        "grid.color": "#E2E8F0",
        "grid.linewidth": 0.55,
        "figure.facecolor": "#FFFFFF",
        "axes.facecolor": "#FFFFFF",
        "savefig.facecolor": "#FFFFFF",
        "savefig.transparent": False,
    })


def _active_env_overrides() -> list[dict[str, Any]]:
    raw = os.environ.get("FIG_DATA_OVERRIDE", "").strip()
    if not raw:
        return []
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return [obj]
        if isinstance(obj, list):
            return [x for x in obj if isinstance(x, dict)]
    except Exception:
        pass
    return []


def load_plot_table(
    file_ref: Union[str, Path],
    *,
    sheet: str = "",
    cols: str = "",
    block: str = "",
    key_col: str = "",
    input_dir: Optional[Union[str, Path]] = None,
    work_dir: Optional[Union[str, Path]] = None,
    data_id: str = "B",
) -> tuple[TableData, list[dict[str, Any]]]:
    """Load CSV/TSV/XLSX/JSON table via multi-block tableio and auto-apply any FIG_DATA_OVERRIDE cells."""
    f_str = str(file_ref)
    clean_ref, frag_sheet = _extract_sheet_arg(f_str)
    eff_sheet = sheet or frag_sheet
    in_p = Path(input_dir) if input_dir else Path(os.environ.get("FIG_INPUT", "/input"))
    wk_p = Path(work_dir) if work_dir else Path(os.environ.get("FIG_WORK", "/app/work"))
    resolved = resolve_data_path(clean_ref, in_p, wk_p)
    if resolved is None:
        raise FileNotFoundError(f"Data table not found: {file_ref}")
    tbl = load_table(resolved, data_id=data_id, sheet=eff_sheet, cols=cols, block=block)
    applied: list[dict[str, Any]] = []
    ovs = _active_env_overrides()
    if ovs:
        kcol = key_col or (tbl.columns[0] if tbl.columns else "")
        matching: list[dict[str, Any]] = []
        for ov in ovs:
            of = str(ov.get("file") or "").strip()
            if of and Path(of).name.lower() != resolved.name.lower():
                continue
            osh = str(ov.get("sheet") or "").strip()
            if osh and tbl.sheet_name and osh.lower() != tbl.sheet_name.lower():
                continue
            matching.append(ov)
        if matching and kcol:
            tbl, applied = apply_table_overrides(tbl, kcol, matching)
    return tbl, applied


def _inject_svg_provenance(svg_path: Path, marks: list[dict[str, Any]], panel_meta: dict[str, Any]) -> None:
    """Inject exact data-value/data-err/data-row/data-source attributes onto gid-tagged Matplotlib SVG groups."""
    txt = svg_path.read_text(encoding="utf-8")
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    root = ET.fromstring(txt)
    mark_by_gid = {str(m["gid"]): m for m in marks if m.get("gid")}
    # Ensure root has data-kind="chart-panel"
    root.attrib["data-kind"] = "panel"
    for k, v in panel_meta.items():
        if v is not None and isinstance(v, (str, int, float)):
            root.attrib[f"data-{k}"] = str(v)
    seen_ids: dict[str, int] = {}
    for el in root.iter():
        eid = el.attrib.get("id", "")
        if eid:
            cnt = seen_ids.get(eid, 0)
            if cnt > 0:
                el.attrib["id"] = f"{eid}_{cnt}"
            seen_ids[eid] = cnt + 1
        if eid in mark_by_gid and seen_ids.get(eid, 1) == 1:
            m = mark_by_gid[eid]
            el.attrib["data-mark"] = "1"
            el.attrib["data-key"] = str(m.get("key", ""))
            el.attrib["data-col"] = str(m.get("col", ""))
            el.attrib["data-row"] = str(m.get("row_num", ""))
            el.attrib["data-value"] = str(m.get("value", ""))
            if m.get("err") is not None:
                el.attrib["data-err"] = str(m["err"])
            if m.get("source"):
                el.attrib["data-source"] = str(m["source"])
    # Write clean UTF-8 LF SVG (Python 3.8+ compatible)
    out_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"
    svg_path.write_bytes(out_xml.replace("\r\n", "\n").encode("utf-8"))


def _blend_white(hex_col: str, alpha: float) -> str:
    h = (hex_col or "#0072B2").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return "#DBEAFE"
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    mr = int(round(255 * (1.0 - alpha) + r * alpha))
    mg = int(round(255 * (1.0 - alpha) + g * alpha))
    mb = int(round(255 * (1.0 - alpha) + b * alpha))
    return f"#{mr:02X}{mg:02X}{mb:02X}"


def save_chart_svg(
    fig: Any,
    out_svg: Union[str, Path],
    *,
    panel_id: str = "b",
    table: Optional[TableData] = None,
    key_col: str = "",
    val_cols: Optional[list[str]] = None,
    err_col: str = "",
    err_cols: Optional[dict[str, str]] = None,
    marks: Optional[list[dict[str, Any]]] = None,
    overrides_applied: Optional[list[dict[str, Any]]] = None,
    manifest_path: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Save Matplotlib figure as editable pure-vector SVG with embedded provenance & manifest JSON."""
    sp = Path(out_svg)
    _prim = os.environ.get("FIG_PRIMARY_SVG", "").strip()
    _redir = os.environ.get("FIG_OUTPUT_SVG", "").strip()
    if _prim and _redir:
        try:
            if sp.resolve() == Path(_prim).resolve():
                sp = Path(_redir)
        except Exception:
            pass
    sp.parent.mkdir(parents=True, exist_ok=True)
    # Guard against accidental rasterization on collections/images
    for ax in fig.get_axes():
        for coll in ax.collections:
            try:
                coll.set_rasterized(False)
            except Exception:
                pass
    fig.savefig(str(sp), format="svg", bbox_inches="tight", pad_inches=0.06, metadata={"Date": None, "Creator": "figkit"})
    err_issues: list[str] = []
    if table:
        if err_cols:
            for vc_i, ec_i in err_cols.items():
                if vc_i and ec_i:
                    iss_i = check_paired_error_column(vc_i, ec_i, table)
                    if iss_i:
                        err_issues.append(iss_i)
        elif val_cols and err_col:
            iss_0 = check_paired_error_column(val_cols[0], err_col, table)
            if iss_0:
                err_issues.append(iss_0)
    err_issue = "; ".join(err_issues) if err_issues else None
    meta = {
        "panel": panel_id,
        "file": str(table.path.name) if (table and table.path) else "",
        "sheet": table.sheet_name if table else "",
        "cols": table.col_range if table else "",
        "key_col": key_col,
        "val_cols": ",".join(val_cols or []),
        "err_col": err_col,
    }
    _inject_svg_provenance(sp, marks or [], meta)
    manifest = {
        "panel_id": panel_id,
        "svg_path": str(sp),
        "file": str(table.path) if (table and table.path) else "",
        "file_name": str(table.path.name) if (table and table.path) else "",
        "sheet": table.sheet_name if table else "",
        "col_range": table.col_range if table else "",
        "data_id": table.data_id if table else "B",
        "key_col": key_col,
        "val_cols": list(val_cols or []),
        "err_col": err_col,
        "err_cols": dict(err_cols or {}),
        "paired_error_issue": err_issue,
        "marks": list(marks or []),
        "overrides_applied": list(overrides_applied or []),
    }
    if manifest_path is not None:
        mp = Path(manifest_path)
    else:
        mp = sp.with_suffix(".manifest.json")
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return manifest


def append_plot_manifest(work_dir: Union[str, Path], manifest: dict[str, Any]) -> Path:
    """Append or replace a panel entry inside /app/work/plot_manifest.json for verify.py."""
    mp = Path(work_dir) / "plot_manifest.json"
    mp.parent.mkdir(parents=True, exist_ok=True)
    cur: list[dict[str, Any]] = []
    if mp.is_file():
        try:
            obj = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and isinstance(obj.get("panels"), list):
                cur = [p for p in obj["panels"] if p.get("panel_id") != manifest.get("panel_id")]
        except Exception:
            cur = []
    cur.append(manifest)
    mp.write_bytes((json.dumps({"schema": "plot_manifest.v1", "panels": cur}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return mp


# ---------------------------------------------------------------------------
# High-Level Publication Chart Helpers (Zero Redundant Legends, Clean Padding)
# ---------------------------------------------------------------------------

def plot_bar(
    table: TableData,
    x_col: str,
    y_col: str,
    out_svg: Union[str, Path],
    *,
    err_col: str = "",
    panel_id: str = "b",
    title: str = "",
    xlabel: str = "",
    ylabel: str = "",
    figsize: tuple[float, float] = (3.4, 2.3),
    colors: Optional[Sequence[str]] = None,
    y_scale: str = "linear",
    show_values: bool = True,
    hline: Optional[tuple[float, str]] = None,
    sig_pairs: Optional[list[tuple[int, int, str]]] = None,
    overrides_applied: Optional[list[dict[str, Any]]] = None,
    work_dir: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Render a clean publication bar chart with error bars, value labels, and exact SVG provenance."""
    need_cjk = _has_cjk(title, xlabel, ylabel, x_col, y_col, *[r.get(x_col, "") for r in table.rows])
    setup_pub_style(need_cjk=need_cjk, font_size=8.0)
    import matplotlib.pyplot as plt  # type: ignore

    fig, ax = plt.subplots(figsize=figsize)
    xs, ys, es, rows_meta, omissions = [], [], [], [], []
    for i, r in enumerate(table.rows):
        rnum = int(r.get("_row_idx", i + 1))
        rkey = str(r.get(x_col, "")).strip()
        yv = _parse_float(r.get(y_col, ""))
        if yv is None:
            omissions.append({"row": rnum, "key": rkey, "col": y_col, "reason": "missing_or_non_numeric"})
            continue
        ev = _parse_float(r.get(err_col, "")) if err_col else None
        if ev is not None and ev < 0:
            raise ValueError(f"Negative error value {ev} in column {err_col!r} for row {rkey!r}")
        xs.append(rkey)
        ys.append(yv)
        es.append(ev)
        rows_meta.append((i, rnum, rkey, yv, ev))

    pal = list(colors) if colors else [DATA_PALETTE[i % len(DATA_PALETTE)] for i in range(len(xs))]
    idx = list(range(len(xs)))
    marks: list[dict[str, Any]] = []
    if hline is not None:
        hv, hlbl = hline
        ax.axhline(hv, color="#64748B", linestyle="--", linewidth=0.85, zorder=1)
        if hlbl:
            ax.text(len(xs) - 0.45, hv, f" {hlbl}", va="bottom", ha="right", fontsize=7.0, color="#475569",
                    bbox={"facecolor": "#FFFFFF", "edgecolor": "none", "alpha": 0.85, "pad": 0.8})

    for i, (ridx, rnum, rkey, yv, ev) in enumerate(rows_meta):
        gid = f"mark-{panel_id}-s0-r{rnum}"
        bar = ax.bar([i], [yv], width=0.58, color=pal[i], edgecolor="#1E293B", linewidth=0.70, zorder=3)
        bar[0].set_gid(gid)
        if ev is not None and ev > 0:
            eb = ax.errorbar([i], [yv], yerr=[ev], fmt="none", ecolor="#0F172A", elinewidth=0.95, capsize=3.2, capthick=0.95, zorder=4)
            sub_k = 0
            for ln in eb.lines[1:]:
                if ln:
                    for seg in (ln if isinstance(ln, (list, tuple)) else [ln]):
                        try:
                            seg.set_gid(f"err-{panel_id}-s0-r{rnum}-{sub_k}")
                            sub_k += 1
                        except Exception:
                            pass
        marks.append({
            "gid": gid, "series": y_col, "col": y_col, "key": rkey,
            "row_num": rnum, "value": yv, "err": ev, "source": f"{table.data_id}:r{rnum}",
        })

    # Clean headroom for value labels and optional significance brackets
    top_vals = [(yv + (ev or 0.0)) for _, _, _, yv, ev in rows_meta] or [1.0]
    bot_vals = [(yv - (ev or 0.0)) for _, _, _, yv, ev in rows_meta] or [0.0]
    ymax = max(top_vals + [0.0] + ([hline[0]] if hline else []))
    ymin = min(0.0, min(bot_vals))
    span = max(1e-6, ymax - ymin)
    if show_values:
        for i, (_, _, _, yv, ev) in enumerate(rows_meta):
            yt = (yv + (ev or 0.0) + span * 0.03) if yv >= 0 else (yv - (ev or 0.0) - span * 0.05)
            va = "bottom" if yv >= 0 else "top"
            ax.text(i, yt, _fmt_val(yv), ha="center", va=va, fontsize=7.2, fontweight="bold", color="#0F172A", zorder=5)

    extra_top = 0.16
    if sig_pairs:
        for si, (a_i, b_i, star) in enumerate(sig_pairs):
            by = ymax + span * (0.14 + si * 0.11)
            ax.plot([a_i, a_i, b_i, b_i], [by - span * 0.025, by, by, by - span * 0.025], color="#0F172A", linewidth=0.85, zorder=5)
            ax.text((a_i + b_i) * 0.5, by + span * 0.01, star, ha="center", va="bottom", fontsize=7.5, fontweight="bold", color="#0F172A", zorder=5)
        extra_top = 0.22 + len(sig_pairs) * 0.11

    if y_scale == "log":
        ax.set_yscale("log")
        pos_v = [yv for _, _, _, yv, _ in rows_meta if yv > 0]
        if pos_v:
            ax.set_ylim(min(pos_v) * 0.4, max(top_vals) * 2.2)
    else:
        ax.set_ylim(ymin - (span * 0.10 if ymin < 0 else 0.0), ymax + span * extra_top)
    ax.set_xticks(idx)
    ax.set_xticklabels(xs, rotation=20 if max((len(s) for s in xs), default=0) > 10 else 0, ha="right" if max((len(s) for s in xs), default=0) > 10 else "center")
    ax.yaxis.grid(True, zorder=0)
    ax.set_axisbelow(True)
    if title:
        ax.set_title(title, loc="left", pad=6.0)
    ax.set_xlabel(xlabel or x_col)
    ax.set_ylabel(ylabel or y_col)
    fig.tight_layout(pad=0.5)

    man = save_chart_svg(
        fig, out_svg, panel_id=panel_id, table=table, key_col=x_col, val_cols=[y_col],
        err_col=err_col, marks=marks, overrides_applied=overrides_applied,
    )
    if omissions:
        man["omissions"] = omissions
    plt.close(fig)
    if work_dir is not None:
        append_plot_manifest(work_dir, man)
    return man


def plot_lines(
    table: TableData,
    x_col: str,
    y_cols: Sequence[str],
    out_svg: Union[str, Path],
    *,
    err_cols: Optional[dict[str, str]] = None,
    panel_id: str = "c",
    title: str = "",
    xlabel: str = "",
    ylabel: str = "",
    x_scale: str = "linear",
    y_scale: str = "linear",
    invert_y: bool = False,
    right_y_cols: Optional[Sequence[str]] = None,
    right_ylabel: str = "",
    markers: Optional[Sequence[str]] = None,
    open_markers: Optional[Sequence[str]] = None,
    figsize: tuple[float, float] = (3.4, 2.3),
    callout: Optional[tuple[float, float, str]] = None,
    overrides_applied: Optional[list[dict[str, Any]]] = None,
    work_dir: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Render a publication multi-series line chart with NaN gap breaks, log-X/invert-Y/twinx, error bars, and provenance."""
    y_list = [str(c) for c in y_cols]
    ry_list = [str(c) for c in (right_y_cols or [])]
    all_y_cols = y_list + ry_list
    need_cjk = _has_cjk(title, xlabel, ylabel, right_ylabel, x_col, *all_y_cols, *[r.get(x_col, "") for r in table.rows])
    setup_pub_style(need_cjk=need_cjk, font_size=8.0)
    import matplotlib.pyplot as plt  # type: ignore

    fig, ax = plt.subplots(figsize=figsize)
    ax2 = ax.twinx() if ry_list else None
    if ax2 is not None:
        ax2.spines["top"].set_visible(False)
        ax2.spines["right"].set_visible(True)
    mk_seq = tuple(markers) if markers else ("o", "s", "^", "D", "v", "P")
    open_set = set(open_markers or ())
    err_map = dict(err_cols or {})
    marks: list[dict[str, Any]] = []
    omissions: list[dict[str, Any]] = []
    all_y: list[float] = []

    has_cat_x = False
    cat_labels_map: dict[float, str] = {}

    def _plot_series_group(cols_grp: list[str], target_ax: Any, idx_offset: int) -> None:
        nonlocal has_cat_x
        for local_i, yc in enumerate(cols_grp):
            si = idx_offset + local_i
            ec = err_map.get(yc, "")
            xs_line, ys_line = [], []
            pts_valid: list[tuple[float, float, Optional[float], str, int]] = []
            for i, r in enumerate(table.rows):
                rnum = int(r.get("_row_idx", i + 1))
                xl_s = str(r.get(x_col, "")).strip()
                xv = _parse_float(r.get(x_col, ""))
                if xv is None:
                    has_cat_x = True
                x_num = xv if xv is not None else float(i)
                if x_num not in cat_labels_map:
                    cat_labels_map[x_num] = xl_s
                yv = _parse_float(r.get(yc, ""))
                if yv is None:
                    # Break line cleanly at missing value instead of bridging across gaps!
                    xs_line.append(x_num)
                    ys_line.append(float("nan"))
                    omissions.append({"row": rnum, "key": xl_s, "col": yc, "reason": "missing_or_non_numeric"})
                    continue
                ev = _parse_float(r.get(ec, "")) if ec else None
                if ev is not None and ev < 0:
                    raise ValueError(f"Negative error value {ev} in column {ec!r} for row {xl_s!r}")
                xs_line.append(x_num)
                ys_line.append(yv)
                pts_valid.append((x_num, yv, ev, xl_s, rnum))
                if target_ax is ax:
                    all_y.append(yv + (ev or 0.0))
                    all_y.append(yv - (ev or 0.0))
            if not pts_valid:
                continue
            col = DATA_PALETTE[si % len(DATA_PALETTE)]
            mk = mk_seq[si % len(mk_seq)]
            is_open = yc in open_set
            ls = "--" if is_open else "-"
            mfc = "#FFFFFF" if is_open else col
            target_ax.plot(xs_line, ys_line, color=col, linestyle=ls, linewidth=1.55, marker=mk, markerfacecolor=mfc, markeredgecolor=col, markersize=4.4, label=yc, zorder=3)
            for px, py, pe, xl, rn in pts_valid:
                gid = f"mark-{panel_id}-s{si}-r{rn}"
                sc = target_ax.scatter([px], [py], s=20, facecolor=mfc, edgecolor=col, linewidth=0.9 if is_open else 0.0, marker=mk, zorder=4)
                sc.set_gid(gid)
                if pe is not None and pe > 0:
                    eb = target_ax.errorbar([px], [py], yerr=[pe], fmt="none", ecolor=col, elinewidth=0.85, capsize=2.5, zorder=3)
                    sub_k = 0
                    for ln in eb.lines[1:]:
                        if ln:
                            for seg in (ln if isinstance(ln, (list, tuple)) else [ln]):
                                try:
                                    seg.set_gid(f"err-{panel_id}-s{si}-r{rn}-{sub_k}")
                                    sub_k += 1
                                except Exception:
                                    pass
                marks.append({
                    "gid": gid, "series": yc, "col": yc, "err_col": ec, "key": xl,
                    "row_num": rn, "value": py, "err": pe, "source": f"{table.data_id}:r{rn}",
                })

    _plot_series_group(y_list, ax, 0)
    if ax2 is not None:
        _plot_series_group(ry_list, ax2, len(y_list))
        if right_ylabel:
            ax2.set_ylabel(right_ylabel)

    cat_labels = sorted(cat_labels_map.items(), key=lambda kv: kv[0])
    if has_cat_x and cat_labels:
        ax.set_xticks([p for p, _ in cat_labels])
        ax.set_xticklabels([l for _, l in cat_labels], rotation=18 if len(cat_labels) > 5 else 0)

    if x_scale == "log":
        ax.set_xscale("log")
    if y_scale == "log":
        ax.set_yscale("log")
    elif all_y:
        ymin, ymax = min(all_y), max(all_y)
        span = max(1e-6, ymax - ymin)
        ax.set_ylim(ymin - span * 0.12, ymax + span * 0.18)
    if invert_y:
        ax.invert_yaxis()

    if callout is not None:
        cx, cy, ctxt = callout
        ax.annotate(
            ctxt, xy=(cx, cy), xytext=(-48, 14), textcoords="offset points",
            fontsize=7.2, fontweight="bold", color="#B91C1C",
            arrowprops={"arrowstyle": "->", "color": "#B91C1C", "lw": 0.9},
            bbox={"facecolor": "#FFFFFF", "edgecolor": "none", "alpha": 0.85, "pad": 1.0},
        )

    ax.yaxis.grid(True, zorder=0)
    ax.set_axisbelow(True)
    if len(all_y_cols) > 1:
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels() if ax2 is not None else ([], [])
        ax.legend(h1 + h2, l1 + l2, frameon=False, ncol=min(3, len(all_y_cols)), loc="best")
    if title:
        ax.set_title(title, loc="left", pad=6.0)
    ax.set_xlabel(xlabel or x_col)
    ax.set_ylabel(ylabel or (y_list[0] if y_list else ""))
    fig.tight_layout(pad=0.5)

    first_err = err_map.get(all_y_cols[0], "") if all_y_cols else ""
    man = save_chart_svg(
        fig, out_svg, panel_id=panel_id, table=table, key_col=x_col, val_cols=all_y_cols,
        err_col=first_err, err_cols=err_map, marks=marks, overrides_applied=overrides_applied,
    )
    if omissions:
        man["omissions"] = omissions
    plt.close(fig)
    if work_dir is not None:
        append_plot_manifest(work_dir, man)
    return man


def plot_box_swarm(
    table: TableData,
    group_col: str,
    val_col: str,
    out_svg: Union[str, Path],
    *,
    panel_id: str = "b",
    title: str = "",
    xlabel: str = "",
    ylabel: str = "",
    figsize: tuple[float, float] = (3.2, 2.3),
    sig_pairs: Optional[list[tuple[int, int, str]]] = None,
    overrides_applied: Optional[list[dict[str, Any]]] = None,
    work_dir: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Render a publication boxplot + individual replicate points with generous bottom/top padding."""
    need_cjk = _has_cjk(title, xlabel, ylabel, group_col, val_col, *[r.get(group_col, "") for r in table.rows])
    setup_pub_style(need_cjk=need_cjk, font_size=8.0)
    import matplotlib.pyplot as plt  # type: ignore

    groups: list[str] = []
    by_g: dict[str, list[tuple[int, float]]] = {}
    for i, r in enumerate(table.rows):
        g = str(r.get(group_col, "")).strip()
        v = _parse_float(r.get(val_col, ""))
        if not g or v is None:
            continue
        if g not in by_g:
            groups.append(g)
            by_g[g] = []
        by_g[g].append((int(r.get("_row_idx", i + 1)), v))

    fig, ax = plt.subplots(figsize=figsize)
    marks: list[dict[str, Any]] = []
    all_v: list[float] = []
    if groups:
        data_lists = [[v for _, v in by_g[g]] for g in groups]
        bp = ax.boxplot(
            data_lists, positions=list(range(len(groups))), widths=0.42, patch_artist=True,
            showfliers=False, medianprops={"color": "#0F172A", "linewidth": 1.35},
            whiskerprops={"color": "#334155", "linewidth": 0.9}, capprops={"color": "#334155", "linewidth": 0.9},
        )
        for gi, g in enumerate(groups):
            col = DATA_PALETTE[gi % len(DATA_PALETTE)]
            bp["boxes"][gi].set(facecolor=_blend_white(col, 0.24), edgecolor=col, linewidth=1.05)
            pts = by_g[g]
            n = len(pts)
            for pi, (rnum, val) in enumerate(pts):
                jit = ((pi - (n - 1) * 0.5) / max(1.0, n)) * 0.22
                gid = f"mark-{panel_id}-s{gi}-r{rnum}"
                sc = ax.scatter([gi + jit], [val], s=20, color=col, edgecolor="#FFFFFF", linewidth=0.45, zorder=4)
                sc.set_gid(gid)
                all_v.append(val)
                marks.append({
                    "gid": gid, "series": val_col, "col": val_col, "key": g,
                    "row_num": rnum, "value": val, "err": None, "source": f"{table.data_id}:r{rnum}",
                })

    if all_v:
        lo, hi = min(all_v), max(all_v)
        span = max(1e-6, hi - lo)
        extra_top = 0.16
        if sig_pairs:
            for si, (a_i, b_i, star) in enumerate(sig_pairs):
                by = hi + span * (0.12 + si * 0.12)
                ax.plot([a_i, a_i, b_i, b_i], [by - span * 0.03, by, by, by - span * 0.03], color="#0F172A", linewidth=0.85)
                ax.text((a_i + b_i) * 0.5, by + span * 0.015, star, ha="center", va="bottom", fontsize=7.5, fontweight="bold")
            extra_top = 0.22 + len(sig_pairs) * 0.12
        # Always add bottom margin so lowest replicate dot NEVER collides with X-axis
        ax.set_ylim(lo - span * 0.14, hi + span * extra_top)

    ax.set_xticks(list(range(len(groups))))
    ax.set_xticklabels(groups)
    ax.yaxis.grid(True, zorder=0)
    ax.set_axisbelow(True)
    if title:
        ax.set_title(title, loc="left", pad=6.0)
    ax.set_xlabel(xlabel or group_col)
    ax.set_ylabel(ylabel or val_col)
    fig.tight_layout(pad=0.5)

    man = save_chart_svg(
        fig, out_svg, panel_id=panel_id, table=table, key_col=group_col, val_cols=[val_col],
        err_col="", marks=marks, overrides_applied=overrides_applied,
    )
    plt.close(fig)
    if work_dir is not None:
        append_plot_manifest(work_dir, man)
    return man

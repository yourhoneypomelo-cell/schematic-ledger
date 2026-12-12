"""Compact emergency & compatibility ledger.txt -> svgkit.Canvas (+ optional plotkit) builder."""
from __future__ import annotations

import math
import re
import shlex
from pathlib import Path
from typing import Any, Optional

from . import EDGE_OPERATORS, NODE_STYLES, SIZE_WIDTH_MM, resolve_journal_preset
from .svgkit import Canvas, PT_PER_MM, estimate_text_width_pt, wrap_lines
from .tableio import _parse_float


def _split_sources(line: str) -> tuple[str, list[str]]:
    in_q: Optional[str] = None
    at_idx = -1
    for i, ch in enumerate(line):
        if ch in ('"', "'") and (i == 0 or line[i - 1] != "\\"):
            in_q = ch if in_q is None else (None if in_q == ch else in_q)
        elif ch == "@" and in_q is None:
            at_idx = i
            break
    if at_idx < 0:
        return line.strip(), []
    srcs = [s.strip() for s in re.split(r"[\s,]+", line[at_idx + 1 :].strip()) if s.strip()]
    return line[:at_idx].strip(), srcs


def _parse_kv(tokens: list[str]) -> tuple[list[str], dict[str, str]]:
    pos: list[str] = []
    kv: dict[str, str] = {}
    for tok in tokens:
        if "=" in tok and not tok.startswith("="):
            k, v = tok.split("=", 1)
            kv[k.strip().lower()] = v
        else:
            pos.append(tok)
    return pos, kv


def parse_simple_ledger(text: str) -> dict[str, Any]:
    """Parse minimal/standard ledger.txt into structured figure/groups/nodes/edges/panels/calcs/gaps/edits."""
    doc: dict[str, Any] = {
        "figure": {"kind": "mechanism", "title": "", "size": "double", "journal": "", "scale": "schematic"},
        "groups": [],
        "nodes": [],
        "edges": [],
        "data_defs": {},
        "panels": [],
        "calcs": [],
        "gaps": [],
        "edits": [],
        "caption": "",
        "caption_sources": [],
        "parse_errors": [],
    }

    def _parse_at(at_val: str) -> tuple[Optional[float], Optional[float]]:
        if not at_val or "," not in at_val:
            return None, None
        p1, p2 = at_val.split(",", 1)
        r = _parse_float(p1.split("-", 1)[0])
        c = _parse_float(p2.split("-", 1)[0])
        return (r - 1.0 if r is not None else None), (c - 1.0 if c is not None else None)
    for lineno, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        body, sources = _split_sources(line)
        try:
            toks = shlex.split(body)
        except ValueError as exc:
            doc["parse_errors"].append(f"L{lineno}: {exc}")
            continue
        if not toks:
            continue
        cmd = toks[0].lower()
        rest = toks[1:]
        pos, kv = _parse_kv(rest)

        if cmd == "figure":
            if pos:
                doc["figure"]["kind"] = pos[0].lower()
            elif "kind" in kv:
                doc["figure"]["kind"] = kv["kind"].lower()
            for k in ("title", "subtitle", "size", "journal", "scale", "bg"):
                if k in kv:
                    doc["figure"][k] = kv[k]
        elif cmd == "group" and pos:
            gid = pos[0]
            lbl = pos[1] if len(pos) > 1 else kv.get("label", gid)
            ar, ac = _parse_at(kv.get("at", ""))
            doc["groups"].append({
                "id": gid,
                "label": lbl,
                "style": kv.get("style", "compartment"),
                "parent": kv.get("in", kv.get("parent", "")),
                "row": _parse_float(kv.get("row", "")) if "row" in kv else ar,
                "col": _parse_float(kv.get("col", "")) if "col" in kv else ac,
                "sources": sources,
            })
        elif cmd == "node" and pos:
            nid = pos[0]
            lbl = pos[1] if len(pos) > 1 else kv.get("label", nid)
            ar, ac = _parse_at(kv.get("at", ""))
            doc["nodes"].append({
                "id": nid,
                "label": lbl,
                "kind": kv.get("type", kv.get("kind", "default")).lower(),
                "shape": kv.get("shape", "rect").lower(),
                "subtitle": kv.get("subtitle", kv.get("sub", "")),
                "parent": kv.get("in", kv.get("group", "")),
                "ptm": kv.get("ptm", ""),
                "row": _parse_float(kv.get("row", "")) if "row" in kv else ar,
                "col": _parse_float(kv.get("col", "")) if "col" in kv else ac,
                "sources": sources,
            })
        elif cmd == "edge" and len(pos) >= 3:
            src, op, dst = pos[0], pos[1], pos[2]
            if op not in EDGE_OPERATORS:
                op = "->"
            lbl = pos[3] if len(pos) > 3 else kv.get("label", kv.get("verb", ""))
            doc["edges"].append({
                "id": kv.get("id", f"e{len(doc['edges']) + 1}"),
                "src": src,
                "op": op,
                "dst": dst,
                "label": lbl,
                "basis": kv.get("basis", "hedged" if op == "..>" else "direct"),
                "cond": kv.get("cond", kv.get("condition", "")),
                "why": kv.get("why", kv.get("trigger", "")),
                "sources": sources,
            })
        elif cmd == "data" and pos:
            did = pos[0]
            doc["data_defs"][did] = {
                "id": did,
                "file": kv.get("file", ""),
                "sheet": kv.get("sheet", ""),
                "cols": kv.get("cols", ""),
                "key": kv.get("key", ""),
                "value": kv.get("value", ""),
                "err": kv.get("err", ""),
                "unit": kv.get("unit", ""),
            }
        elif cmd == "panel" and pos:
            pid = pos[0]
            dref = doc["data_defs"].get(kv.get("data", ""), {})
            doc["panels"].append({
                "id": pid,
                "chart": kv.get("chart", kv.get("kind", "bar")).lower(),
                "file": kv.get("file", dref.get("file", "")),
                "sheet": kv.get("sheet", dref.get("sheet", "")),
                "cols": kv.get("cols", dref.get("cols", "")),
                "x": kv.get("x", dref.get("key", "")),
                "y": kv.get("y", dref.get("value", "")),
                "err": kv.get("err", dref.get("err", "")),
                "title": kv.get("title", pos[1] if len(pos) > 1 else ""),
                "xlabel": kv.get("xlabel", kv.get("x", dref.get("key", ""))),
                "ylabel": kv.get("ylabel", kv.get("unit", dref.get("unit", kv.get("y", "")))),
                "sources": sources,
            })
        elif cmd == "calc" and pos:
            cid = pos[0]
            val = _parse_float(kv.get("value", kv.get("val", pos[4] if len(pos) > 4 else "")))
            doc["calcs"].append({
                "id": cid,
                "op": kv.get("op", pos[1] if len(pos) > 1 else "diff"),
                "a": kv.get("a", pos[2] if len(pos) > 2 else ""),
                "b": kv.get("b", pos[3] if len(pos) > 3 else ""),
                "value": val if val is not None else 0.0,
                "sources": sources,
            })
        elif cmd == "gap" and pos:
            doc["gaps"].append({
                "kind": pos[0].lower(),
                "about": pos[1] if len(pos) > 1 else kv.get("about", ""),
                "note": pos[2] if len(pos) > 2 else kv.get("note", ""),
                "sources": sources,
            })
        elif cmd == "edit" and pos:
            doc["edits"].append({
                "kind": pos[0].lower(),
                "target": pos[1] if len(pos) > 1 else kv.get("target", ""),
                "new_value": pos[2] if len(pos) > 2 else kv.get("new", ""),
                "sources": sources,
            })
        elif cmd == "caption":
            doc["caption"] = " ".join(pos) if pos else kv.get("text", "")
            doc["caption_sources"] = sources
    return doc


def _assign_grid_positions(doc: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Assign clean (row, col) grid coordinates respecting explicit hints or topological edge depth."""
    nodes = doc.get("nodes") or []
    edges = doc.get("edges") or []
    coords: dict[str, tuple[int, int]] = {}
    used: set[tuple[int, int]] = set()

    # First place nodes with explicit row/col hints
    for n in nodes:
        if n["row"] is not None and n["col"] is not None:
            rc = (int(round(n["row"])), int(round(n["col"])))
            while rc in used:
                rc = (rc[0], rc[1] + 1)
            coords[n["id"]] = rc
            used.add(rc)

    # Topological layering for remaining nodes
    indeg: dict[str, int] = {n["id"]: 0 for n in nodes}
    adj: dict[str, list[str]] = {n["id"]: [] for n in nodes}
    for e in edges:
        if e["src"] in adj and e["dst"] in indeg and e["src"] != e["dst"]:
            adj[e["src"]].append(e["dst"])
            indeg[e["dst"]] += 1

    depth: dict[str, int] = {}
    q = [nid for nid, d in indeg.items() if d == 0]
    if not q and nodes:
        q = [nodes[0]["id"]]
    for nid in q:
        depth[nid] = 0
    visited: set[str] = set()
    head = 0
    while head < len(q):
        u = q[head]
        head += 1
        if u in visited:
            continue
        visited.add(u)
        for v in adj.get(u, []):
            depth[v] = max(depth.get(v, 0), depth.get(u, 0) + 1)
            if v not in visited:
                q.append(v)

    max_cols = 4 if len(nodes) > 5 else max(1, len(nodes))
    row_next_col: dict[int, int] = {}
    for i, n in enumerate(nodes):
        nid = n["id"]
        if nid in coords:
            continue
        r = int(round(n["row"])) if n["row"] is not None else (depth.get(nid, i) // max_cols)
        c = int(round(n["col"])) if n["col"] is not None else (depth.get(nid, i) % max_cols)
        if n["row"] is None and n["col"] is None:
            # Group nodes by parent if groups exist
            r = row_next_col.get(c, 0)
            while (r, c) in used:
                r += 1
            row_next_col[c] = r + 1
        while (r, c) in used:
            c += 1
        coords[nid] = (r, c)
        used.add((r, c))
    return coords


def build_from_ledger(
    ledger_path: Path,
    out_svg: Path,
    *,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Build an airy editable layered SVG + claims.json from a ledger.txt via svgkit (+ plotkit for panels)."""
    raw = ledger_path.read_text(encoding="utf-8-sig")
    doc = parse_simple_ledger(raw)
    fig = doc["figure"]
    nodes = doc["nodes"]
    groups = doc["groups"]
    edges = doc["edges"]
    panels = doc["panels"]
    # Apply schematic rename/relabel/retype edits cleanly
    node_map = {n["id"]: n for n in nodes}
    for ed in doc["edits"]:
        tgt = node_map.get(ed.get("target", ""))
        if tgt is not None:
            if ed.get("kind") in ("rename", "relabel") and ed.get("new_value"):
                tgt["label"] = ed["new_value"]
            elif ed.get("kind") == "retype" and ed.get("new_value"):
                tgt["kind"] = ed["new_value"].lower()

    preset = resolve_journal_preset(fig.get("journal"), fig.get("size") or "double") or {}
    width_mm = float(preset.get("width_mm") or SIZE_WIDTH_MM.get(str(fig.get("size") or "double").lower(), 180.0))
    canvas_w = width_mm * PT_PER_MM

    coords = _assign_grid_positions(doc)
    max_r = max((r for r, _ in coords.values()), default=0)
    max_c = max((c for _, c in coords.values()), default=0)
    n_cols = max(1, max_c + 1)
    n_rows = max(1, max_r + 1)

    top_margin = 34.0 if fig.get("title") else 18.0
    side_margin = 24.0
    usable_w = max(180.0, canvas_w - 2.0 * side_margin)
    col_step = usable_w / n_cols
    box_w = min(132.0, max(76.0, col_step * 0.64))
    box_h = 34.0
    row_step = 74.0

    # Compute node pixel rects
    node_rects: dict[str, tuple[float, float, float, float]] = {}
    for n in nodes:
        r, c = coords[n["id"]]
        lines = wrap_lines(n["label"], box_w - 14.0, 8.2)
        nh = max(box_h, 14.0 + len(lines) * 10.8 + (10.0 if n.get("subtitle") else 0.0))
        cx = side_margin + (c + 0.5) * col_step
        x = max(side_margin + 4.0, min(canvas_w - side_margin - box_w - 4.0, cx - box_w / 2.0))
        y = top_margin + 18.0 + r * row_step
        node_rects[n["id"]] = (x, y, box_w, nh)

    schem_bottom = max((y + h for _, y, _, h in node_rects.values()), default=top_margin + 40.0) + 24.0
    legend_y = schem_bottom + 10.0
    has_edges = bool(edges)
    leg_reserve = (36.0 if width_mm < 115.0 else 22.0) if has_edges else 4.0
    panel_top = legend_y + leg_reserve
    panel_h = 165.0 if panels else 0.0
    cap_h = 30.0 if doc.get("caption") else 10.0
    total_h_pt = max(115.0, panel_top + panel_h + cap_h + 14.0)
    height_mm = round(total_h_pt / PT_PER_MM, 2)

    cv = Canvas(
        width_mm=width_mm,
        height_mm=height_mm,
        title=fig.get("title") or "",
        subtitle=fig.get("subtitle") or "",
        caption=doc.get("caption") or "",
        caption_sources=doc.get("caption_sources") or [],
        journal=fig.get("journal") or "",
        size=fig.get("size") or "double",
        kind=fig.get("kind") or "mechanism",
        scale=fig.get("scale") or "schematic",
    )

    # Render groups enclosing their member nodes
    group_rects: dict[str, tuple[float, float, float, float]] = {}
    for idx, g in enumerate(groups):
        members = [node_rects[n["id"]] for n in nodes if n.get("parent") == g["id"] and n["id"] in node_rects]
        if members:
            gx1 = min(m[0] for m in members) - 14.0
            gy1 = min(m[1] for m in members) - 22.0
            gx2 = max(m[0] + m[2] for m in members) + 14.0
            gy2 = max(m[1] + m[3] for m in members) + 12.0
        else:
            gx1, gy1, gx2, gy2 = side_margin, top_margin + idx * 55.0, canvas_w - side_margin, top_margin + idx * 55.0 + 46.0
        gx, gy, gw, gh = max(8.0, gx1), max(10.0, gy1), min(canvas_w - 16.0, gx2 - gx1), max(36.0, gy2 - gy1)
        group_rects[g["id"]] = (gx, gy, gw, gh)
        cv.compartment(
            g["id"],
            g["label"],
            gx,
            gy,
            gw,
            gh,
            style=g.get("style") or "compartment",
            parent=g.get("parent") or "",
            sources=g.get("sources") or [],
        )

    # Render nodes
    for n in nodes:
        x, y, w, h = node_rects[n["id"]]
        cv.node(
            n["id"],
            n["label"],
            x,
            y,
            w,
            h,
            kind=n.get("kind") if n.get("kind") in NODE_STYLES else "default",
            shape=n.get("shape") or "rect",
            subtitle=n.get("subtitle") or "",
            parent=n.get("parent") or "",
            ptm=n.get("ptm") or "",
            sources=n.get("sources") or [],
        )

    # Render edges with automatic collision-free label staggering (supports node AND group endpoints)
    endpoint_rects = {**group_rects, **node_rects}
    placed_lbls: list[tuple[float, float, float, float]] = []
    pair_seen: dict[tuple[str, str], int] = {}
    for e in edges:
        if e["src"] in endpoint_rects and e["dst"] in endpoint_rects:
            sx, sy, sw, sh = endpoint_rects[e["src"]]
            dx, dy, dw, dh = endpoint_rects[e["dst"]]
            scx, scy = sx + sw * 0.5, sy + sh * 0.5
            dcx, dcy = dx + dw * 0.5, dy + dh * 0.5
            pk = tuple(sorted((e["src"], e["dst"])))
            p_cnt = pair_seen.get(pk, 0)
            pair_seen[pk] = p_cnt + 1
            curve_v = (18.0 if p_cnt % 2 == 1 else -18.0) if p_cnt > 0 else 0.0
            # Choose non-overlapping (label_pos, label_dy)
            lbl_txt = str(e.get("label") or "")
            if e.get("cond") and e["cond"] not in lbl_txt:
                lbl_txt = f"{lbl_txt} ({e['cond']})".strip()
            lw = estimate_text_width_pt(lbl_txt, 7.4) + 8.0
            lh = 11.5
            best_pos, best_dy = 0.5, 0.0
            for cand_pos, cand_dy in ((0.50, -6.0), (0.50, 10.0), (0.35, -8.0), (0.65, 10.0), (0.35, 12.0), (0.65, -10.0), (0.50, -18.0), (0.50, 20.0)):
                lx = scx + (dcx - scx) * cand_pos
                ly = scy + (dcy - scy) * cand_pos + cand_dy
                box = (lx - lw * 0.5, ly - lh * 0.8, lx + lw * 0.5, ly + lh * 0.3)
                hit = any(not (box[2] < ob[0] or box[0] > ob[2] or box[3] < ob[1] or box[1] > ob[3]) for ob in placed_lbls)
                if not hit:
                    best_pos, best_dy = cand_pos, cand_dy
                    placed_lbls.append(box)
                    break
            cv.arrow(
                e["src"],
                e["dst"],
                op=e["op"],
                label=e.get("label") or "",
                basis=e.get("basis") or "direct",
                cond=e.get("cond") or "",
                why=e.get("why") or "",
                curve=curve_v,
                label_pos=best_pos,
                label_dy=best_dy,
                eid=e.get("id") or "",
                sources=e.get("sources") or [],
            )

    if has_edges:
        cv.legend(side_margin, legend_y)

    # Optional embedded chart panels via plotkit
    if panels:
        from .plotkit import append_plot_manifest, load_plot_table, plot_bar, plot_lines

        pw = (usable_w - 14.0 * max(0, len(panels) - 1)) / max(1, len(panels))
        for pi, p in enumerate(panels):
            if not p.get("file"):
                continue
            try:
                tbl, ovs = load_plot_table(
                    p["file"],
                    sheet=p.get("sheet") or "",
                    cols=p.get("cols") or "",
                    key_col=p.get("x") or "",
                    input_dir=input_dir,
                    work_dir=work_dir,
                    data_id=p["id"],
                )
                xcol = p.get("x") or (tbl.columns[0] if tbl.columns else "")
                ycol = p.get("y") or (tbl.columns[1] if len(tbl.columns) > 1 else "")
                sub_svg = (work_dir or out_svg.parent) / f"_panel_{p['id']}.svg"
                if p.get("chart") == "line":
                    y_list = [y.strip() for y in ycol.split(",") if y.strip()]
                    e_list = [e.strip() for e in str(p.get("err") or "").split(",") if e.strip()]
                    err_map = {y_list[i]: e_list[i] for i in range(min(len(y_list), len(e_list)))} if e_list else None
                    mf = plot_lines(
                        tbl, xcol, y_list, sub_svg,
                        err_cols=err_map,
                        panel_id=p["id"], title=p.get("title") or "",
                        xlabel=p.get("xlabel") or xcol, ylabel=p.get("ylabel") or (y_list[0] if y_list else ""),
                        overrides_applied=ovs, work_dir=work_dir,
                    )
                else:
                    mf = plot_bar(
                        tbl, xcol, ycol, sub_svg,
                        err_col=p.get("err") or "", panel_id=p["id"],
                        title=p.get("title") or "", xlabel=p.get("xlabel") or xcol,
                        ylabel=p.get("ylabel") or ycol,
                        overrides_applied=ovs, work_dir=work_dir,
                    )
                if work_dir:
                    append_plot_manifest(work_dir, mf)
                px = side_margin + pi * (pw + 14.0)
                cv.embed_svg(sub_svg, px, panel_top, pw, panel_h, panel_id=p["id"], title=p.get("title") or "", data_meta=mf)
            except Exception as exc:
                doc["parse_errors"].append(f"panel {p['id']}: {exc}")

    for c in doc["calcs"]:
        cv.add_calc(c["id"], c["op"], c["a"], c["b"], c["value"], c.get("sources"))
    for g in doc["gaps"]:
        cv.add_gap(g["kind"], g["about"], g["note"], g.get("sources"))
    for ed in doc["edits"]:
        cv.add_edit(ed["kind"], ed["target"], ed["new_value"], ed.get("sources"))

    cv.save(out_svg)
    return {"svg_path": str(out_svg), "claims_path": str(out_svg.with_suffix(".claims.json")), "parse_errors": doc["parse_errors"]}

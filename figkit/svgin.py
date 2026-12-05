"""SVG inspection (provided & generated), geometry-based read-back safeguard (DF8, RL3-RL5),
and SVG-to-SVG element diffing (VE1) (W5 / T16 & W7 / T18).

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

from .ledger import Ledger


def _ltag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_float(val: Optional[str], default: float = 0.0) -> float:
    if not val:
        return default
    m = re.match(r"^\s*([-+]?[0-9]*\.?[0-9]+)", val.strip())
    return float(m.group(1)) if m else default


def _parse_style(style_str: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (style_str or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def parse_svg_css_classes(root: Any) -> dict[str, dict[str, str]]:
    """Extract `.classname { prop: val; }` rules from `<style>` blocks (rightmost compound selector only)."""
    rules: dict[str, dict[str, str]] = {}
    for el in root.iter():
        if el.tag.split("}", 1)[-1].lower() != "style":
            continue
        css_txt = re.sub(r"/\*.*?\*/", "", "".join(el.itertext()), flags=re.S)
        for m in re.finditer(r"([^{}]+)\{([^}]*)\}", css_txt):
            sel_block = m.group(1)
            body = m.group(2)
            decls: list[tuple[str, str]] = []
            for decl in body.split(";"):
                if ":" in decl:
                    k, v = decl.split(":", 1)
                    decls.append((k.strip().lower(), v.strip()))
            if not decls:
                continue
            for sel in sel_block.split(","):
                parts_sel = [p for p in re.split(r"[\s>+~]+", sel.strip()) if p]
                if not parts_sel:
                    continue
                if ":" in parts_sel[-1]:
                    continue
                for cm in re.finditer(r"\.([A-Za-z0-9_-]+)", parts_sel[-1]):
                    cls = cm.group(1).strip()
                    d = rules.setdefault(cls, {})
                    for k, v in decls:
                        d[k] = v
    return rules


def _eff_prop(
    el: ET.Element,
    prop: str,
    st: dict[str, str],
    css_classes: dict[str, dict[str, str]],
) -> str:
    """Resolve effective SVG property with CSS precedence: inline `style` > `<style>` class > XML attr."""
    pl = prop.strip().lower()
    v = (st.get(pl) or "").strip()
    if v:
        return v
    cls_str = (el.attrib.get("class") or "").strip()
    if cls_str and css_classes:
        css_v = ""
        for cls in cls_str.split():
            cv = (css_classes.get(cls) or {}).get(pl, "").strip()
            if cv:
                css_v = cv
        if css_v:
            return css_v
    return (el.attrib.get(prop) or el.attrib.get(pl) or "").strip()


_DEFS_CONTAINER_TAGS = frozenset({
    "defs", "marker", "clippath", "mask", "pattern", "symbol",
    "foreignobject", "metadata", "title", "desc", "style", "script",
})


def _parse_path_points(d: str) -> list[tuple[float, float]]:
    """Extract ordered anchor/endpoint coordinates from an SVG path `d` attribute (M/L/H/V/C/Q/Z)."""
    if not d:
        return []
    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d)
    pts: list[tuple[float, float]] = []
    cmd = ""
    i = 0
    cx = cy = 0.0
    start_x = start_y = 0.0

    def _next_num() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in ("Z", "z"):
                pts.append((start_x, start_y))
                cx, cy = start_x, start_y
            continue
        try:
            if cmd == "M":
                cx, cy = _next_num(), _next_num()
                start_x, start_y = cx, cy
                pts.append((cx, cy))
                cmd = "L"
            elif cmd == "m":
                cx += _next_num()
                cy += _next_num()
                start_x, start_y = cx, cy
                pts.append((cx, cy))
                cmd = "l"
            elif cmd == "L":
                cx, cy = _next_num(), _next_num()
                pts.append((cx, cy))
            elif cmd == "l":
                cx += _next_num()
                cy += _next_num()
                pts.append((cx, cy))
            elif cmd == "H":
                cx = _next_num()
                pts.append((cx, cy))
            elif cmd == "h":
                cx += _next_num()
                pts.append((cx, cy))
            elif cmd == "V":
                cy = _next_num()
                pts.append((cx, cy))
            elif cmd == "v":
                cy += _next_num()
                pts.append((cx, cy))
            elif cmd == "C":
                _next_num(); _next_num(); _next_num(); _next_num()
                cx, cy = _next_num(), _next_num()
                pts.append((cx, cy))
            elif cmd == "c":
                _next_num(); _next_num(); _next_num(); _next_num()
                cx += _next_num()
                cy += _next_num()
                pts.append((cx, cy))
            elif cmd in ("S", "Q"):
                _next_num(); _next_num()
                cx, cy = _next_num(), _next_num()
                pts.append((cx, cy))
            elif cmd in ("s", "q"):
                _next_num(); _next_num()
                cx += _next_num()
                cy += _next_num()
                pts.append((cx, cy))
            elif cmd == "A":
                for _ in range(5):
                    _next_num()
                cx, cy = _next_num(), _next_num()
                pts.append((cx, cy))
            elif cmd == "a":
                for _ in range(5):
                    _next_num()
                cx += _next_num()
                cy += _next_num()
                pts.append((cx, cy))
            else:
                i += 1
        except (IndexError, ValueError):
            break
    return pts


# ---------------------------------------------------------------------------
# 1. Provided SVG inventory (`fig.py svg FILE`)
# ---------------------------------------------------------------------------

def inspect_svg(svg_path: Path) -> dict[str, Any]:
    """Inventory IDs, texts, markers, groups, shapes, connectors, and raster status of any SVG."""
    tree = ET.parse(svg_path)
    root = tree.getroot()
    css_classes = parse_svg_css_classes(root)

    texts: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    connectors: list[dict[str, Any]] = []
    shapes: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    all_ids: list[str] = []
    first_el_by_id: dict[str, int] = {}
    group_els: list[tuple[ET.Element, dict[str, Any]]] = []
    grp_text_desc: dict[int, int] = {}
    grp_sole_text: dict[int, dict[str, Any]] = {}

    parent_map = {c: p for p in root.iter() for c in p}

    def _parent_group_id(el: ET.Element) -> str:
        cur = parent_map.get(el)
        while cur is not None:
            if _ltag(cur.tag) == "g" and cur.attrib.get("id"):
                return cur.attrib["id"]
            cur = parent_map.get(cur)
        return ""

    def _in_defs(el: ET.Element) -> bool:
        cur = parent_map.get(el)
        while cur is not None:
            if _ltag(cur.tag).lower() in _DEFS_CONTAINER_TAGS:
                return True
            cur = parent_map.get(cur)
        return False

    def _active_marker(val: str) -> str:
        v = (val or "").strip()
        return "" if v.lower() == "none" else v

    for el in root.iter():
        tag = _ltag(el.tag)
        eid = el.attrib.get("id", "")
        if eid:
            all_ids.append(eid)
            if eid not in first_el_by_id:
                first_el_by_id[eid] = id(el)

        if tag == "marker":
            if eid:
                markers.append({
                    "id": eid,
                    "orient": el.attrib.get("orient", ""),
                    "refX": el.attrib.get("refX", ""),
                    "refY": el.attrib.get("refY", ""),
                })
            continue

        if _in_defs(el):
            continue

        st = _parse_style(el.attrib.get("style", ""))

        if tag == "g" and eid:
            lbl = (
                el.attrib.get("{http://www.inkscape.org/namespaces/inkscape}label")
                or el.attrib.get("data-label")
                or eid
            )
            _grec = {"id": eid, "label": lbl, "children": len(list(el))}
            groups.append(_grec)
            group_els.append((el, _grec))
        elif tag == "text":
            txt = " ".join("".join(el.itertext()).split())
            x = _parse_float(el.attrib.get("x"))
            y = _parse_float(el.attrib.get("y"))
            if x == 0.0 and y == 0.0:
                for ts in el:
                    if _ltag(ts.tag) == "tspan":
                        x = _parse_float(ts.attrib.get("x"), x)
                        y = _parse_float(ts.attrib.get("y"), y)
                        break
            fill = _eff_prop(el, "fill", st, css_classes)
            t_rec = {
                "id": eid, "text": txt, "x": round(x, 2), "y": round(y, 2),
                "fill": fill, "group": _parent_group_id(el),
                "_is_first_dom_id": (bool(eid) and first_el_by_id.get(eid) == id(el)),
            }
            _anc = parent_map.get(el)
            while _anc is not None:
                if _ltag(_anc.tag) == "g" and _anc.attrib.get("id"):
                    _akey = id(_anc)
                    _nc = grp_text_desc.get(_akey, 0) + 1
                    grp_text_desc[_akey] = _nc
                    if _nc == 1:
                        grp_sole_text[_akey] = t_rec
                    else:
                        grp_sole_text.pop(_akey, None)
                _anc = parent_map.get(_anc)
            texts.append(t_rec)
        elif tag == "image":
            images.append({
                "id": eid,
                "w": _parse_float(el.attrib.get("width")),
                "h": _parse_float(el.attrib.get("height")),
            })
        elif tag == "path":
            d = el.attrib.get("d", "")
            pts = _parse_path_points(d)
            m_start = _active_marker(_eff_prop(el, "marker-start", st, css_classes))
            m_end = _active_marker(_eff_prop(el, "marker-end", st, css_classes))
            is_open = not d.strip().endswith(("Z", "z"))
            if len(pts) >= 2 and (m_start or m_end or is_open):
                connectors.append({
                    "id": eid, "tag": "path",
                    "start": [round(pts[0][0], 2), round(pts[0][1], 2)],
                    "end": [round(pts[-1][0], 2), round(pts[-1][1], 2)],
                    "marker_start": m_start,
                    "marker_end": m_end,
                    "stroke": _eff_prop(el, "stroke", st, css_classes),
                    "group": _parent_group_id(el),
                })
        elif tag == "line":
            connectors.append({
                "id": eid, "tag": "line",
                "start": [round(_parse_float(el.attrib.get("x1")), 2), round(_parse_float(el.attrib.get("y1")), 2)],
                "end": [round(_parse_float(el.attrib.get("x2")), 2), round(_parse_float(el.attrib.get("y2")), 2)],
                "marker_start": _active_marker(_eff_prop(el, "marker-start", st, css_classes)),
                "marker_end": _active_marker(_eff_prop(el, "marker-end", st, css_classes)),
                "stroke": _eff_prop(el, "stroke", st, css_classes),
                "group": _parent_group_id(el),
            })
        elif tag == "polyline":
            pts = _parse_polyline_points(el.attrib.get("points", ""))
            if len(pts) >= 2:
                connectors.append({
                    "id": eid, "tag": "polyline",
                    "start": [round(pts[0][0], 2), round(pts[0][1], 2)],
                    "end": [round(pts[-1][0], 2), round(pts[-1][1], 2)],
                    "marker_start": _active_marker(_eff_prop(el, "marker-start", st, css_classes)),
                    "marker_end": _active_marker(_eff_prop(el, "marker-end", st, css_classes)),
                    "stroke": _eff_prop(el, "stroke", st, css_classes),
                    "group": _parent_group_id(el),
                })
        elif tag == "rect" and eid:
            shapes.append({
                "id": eid, "tag": "rect",
                "x": round(_parse_float(el.attrib.get("x")), 2),
                "y": round(_parse_float(el.attrib.get("y")), 2),
                "w": round(_parse_float(el.attrib.get("width")), 2),
                "h": round(_parse_float(el.attrib.get("height")), 2),
                "fill": _eff_prop(el, "fill", st, css_classes),
                "data-value": el.attrib.get("data-value", ""),
                "group": _parent_group_id(el),
            })
        elif tag == "circle" and eid:
            cx = _parse_float(el.attrib.get("cx"))
            cy = _parse_float(el.attrib.get("cy"))
            r = abs(_parse_float(el.attrib.get("r")))
            shapes.append({
                "id": eid, "tag": "circle",
                "x": round(cx - r, 2),
                "y": round(cy - r, 2),
                "w": round(2.0 * r, 2),
                "h": round(2.0 * r, 2),
                "fill": _eff_prop(el, "fill", st, css_classes),
                "data-value": el.attrib.get("data-value", ""),
                "group": _parent_group_id(el),
            })
        elif tag == "ellipse" and eid:
            cx = _parse_float(el.attrib.get("cx"))
            cy = _parse_float(el.attrib.get("cy"))
            rx = abs(_parse_float(el.attrib.get("rx")))
            ry = abs(_parse_float(el.attrib.get("ry")))
            shapes.append({
                "id": eid, "tag": "ellipse",
                "x": round(cx - rx, 2),
                "y": round(cy - ry, 2),
                "w": round(2.0 * rx, 2),
                "h": round(2.0 * ry, 2),
                "fill": _eff_prop(el, "fill", st, css_classes),
                "data-value": el.attrib.get("data-value", ""),
                "group": _parent_group_id(el),
            })

    for _gel, _grec in group_els:
        _gkey = id(_gel)
        _cnt = grp_text_desc.get(_gkey, 0)
        _grec["text_descendants"] = _cnt
        _grec["_is_first_dom_id"] = (first_el_by_id.get(_grec["id"]) == _gkey)
        if _cnt == 1 and _gkey in grp_sole_text:
            _st = grp_sole_text[_gkey]
            if not _st.get("id"):
                _grec["_sole_anon_text"] = {
                    "text": _st["text"], "x": _st["x"], "y": _st["y"], "fill": _st["fill"],
                }

    return {
        "file": str(svg_path),
        "width": root.attrib.get("width", ""),
        "height": root.attrib.get("height", ""),
        "viewBox": root.attrib.get("viewBox", ""),
        "is_raster_only": len(images) > 0 and len(texts) == 0,
        "counts": {
            "ids": len(all_ids),
            "texts": len(texts),
            "markers": len(markers),
            "groups": len(groups),
            "connectors": len(connectors),
            "shapes": len(shapes),
            "images": len(images),
        },
        "markers": markers,
        "groups": groups,
        "texts": texts,
        "connectors": connectors,
        "shapes": shapes,
    }


def format_svg_inventory(inv: dict[str, Any], limit: int = 24) -> str:
    c = inv["counts"]
    n_markers = c.get("markers", len(inv.get("markers") or []))
    n_shapes = c.get("shapes", len(inv.get("shapes") or []))
    lines = [
        f"SVG: {Path(inv['file']).name} ({inv['width']}x{inv['height']} vb={inv['viewBox'] or 'none'})",
        f"Counts: ids={c['ids']} texts={c['texts']} markers={n_markers} groups={c['groups']} connectors={c['connectors']} shapes={n_shapes} images={c['images']} raster_only={inv['is_raster_only']}",
    ]
    markers = inv.get("markers") or []
    groups = inv.get("groups") or []
    conns = inv.get("connectors") or []
    shapes = inv.get("shapes") or []
    has_nontext = bool(markers or groups or conns or shapes)
    txt_lim = min(limit, 12 if has_nontext else 24)

    lines.append("Texts (sample id | text | pos | fill):")
    for t in inv["texts"][:txt_lim]:
        lines.append(f"  {t['id']}: \"{t['text'][:55]}\" @({t['x']},{t['y']}) fill={t['fill'] or 'inherit'}")
    if len(inv["texts"]) > txt_lim:
        lines.append(f"  ... ({len(inv['texts']) - txt_lim} more texts in svg_inventory.json)")

    if markers:
        m_ids = ", ".join(m["id"] for m in markers[:10])
        m_more = f" (+{len(markers) - 10} more)" if len(markers) > 10 else ""
        lines.append(f"Markers ({len(markers)}): {m_ids}{m_more}")
    if groups:
        g_ids = ", ".join(f"{g['id']}({g['children']})" for g in groups[:8])
        g_more = f" (+{len(groups) - 8} more)" if len(groups) > 8 else ""
        lines.append(f"Groups ({len(groups)}): {g_ids}{g_more}")
    if conns:
        c_sorted = sorted(
            conns,
            key=lambda x: (
                0 if (x.get("marker_start") or x.get("marker_end")) else 1,
                0 if x.get("id") else 1,
                x.get("id") or "",
            ),
        )
        lines.append(f"Connectors ({len(conns)}, marked/named first):")
        for cn in c_sorted[:6]:
            ms = f" ms={cn['marker_start']}" if cn.get("marker_start") else ""
            me = f" me={cn['marker_end']}" if cn.get("marker_end") else ""
            st = f" stroke={cn['stroke']}" if cn.get("stroke") else ""
            lines.append(f"  #{cn.get('id') or '(anon)'} ({cn['tag']}) {cn['start']}->{cn['end']}{ms}{me}{st}")
    if shapes:
        s_sorted = sorted(
            shapes,
            key=lambda x: (0 if x.get("data-value") else 1, x.get("id") or ""),
        )
        lines.append(f"Shapes ({len(shapes)}, data-value first):")
        for sh in s_sorted[:6]:
            dv = f" val={sh['data-value']}" if sh.get("data-value") else ""
            fl = f" fill={sh['fill']}" if sh.get("fill") else ""
            lines.append(f"  #{sh['id']} ({sh['tag']}) ({sh['x']},{sh['y']},{sh['w']}x{sh['h']}){fl}{dv}")
    return "\n".join(lines[:36])


# ---------------------------------------------------------------------------
# 2. Geometry-based Read-back Safeguard for generated SVGs (DF8, RL3-RL5)
# ---------------------------------------------------------------------------

def _point_to_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    l2 = vx * vx + vy * vy
    if l2 < 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _point_to_rect_perimeter_dist(px: float, py: float, rx: float, ry: float, rw: float, rh: float) -> float:
    """Minimum Euclidean distance from point (px, py) to the perimeter of rectangle (rx, ry, rw, rh)."""
    x2, y2 = rx + rw, ry + rh
    # Clamp to each of the 4 sides
    d_top = math.hypot(px - max(rx, min(x2, px)), py - ry)
    d_bot = math.hypot(px - max(rx, min(x2, px)), py - y2)
    d_left = math.hypot(px - rx, py - max(ry, min(y2, py)))
    d_right = math.hypot(px - x2, py - max(ry, min(y2, py)))
    return min(d_top, d_bot, d_left, d_right)


def _point_to_shape_perimeter_dist(px: float, py: float, geom: dict[str, Any]) -> float:
    """Exact minimum Euclidean distance from (px, py) to true rendered SVG shape boundary (P23)."""
    kind = geom.get("kind", "rect")
    if kind == "polygon":
        pts = geom.get("pts") or []
        if len(pts) >= 3:
            best = float("inf")
            n = len(pts)
            for i in range(n):
                ax, ay = pts[i]
                bx, by = pts[(i + 1) % n]
                d = _point_to_segment_dist(px, py, ax, ay, bx, by)
                if d < best:
                    best = d
            return best
    elif kind == "ellipse":
        cx, cy = float(geom["cx"]), float(geom["cy"])
        rx, ry = max(0.5, float(geom["rx"])), max(0.5, float(geom["ry"]))
        best = float("inf")
        steps = 64
        prev = (cx + rx, cy)
        for k in range(1, steps + 1):
            ang = (2.0 * math.pi * k) / steps
            cur = (cx + rx * math.cos(ang), cy + ry * math.sin(ang))
            d = _point_to_segment_dist(px, py, prev[0], prev[1], cur[0], cur[1])
            if d < best:
                best = d
            prev = cur
        return best
    elif kind == "rounded_rect":
        x, y, w, h = float(geom["x"]), float(geom["y"]), float(geom["w"]), float(geom["h"])
        rad = min(float(geom.get("rx", 0.0)), w * 0.5, h * 0.5)
        if rad >= 4.0:
            x2, y2 = x + w, y + h
            cands = [
                _point_to_segment_dist(px, py, x + rad, y, x2 - rad, y),
                _point_to_segment_dist(px, py, x + rad, y2, x2 - rad, y2),
                _point_to_segment_dist(px, py, x, y + rad, x, y2 - rad),
                _point_to_segment_dist(px, py, x2, y + rad, x2, y2 - rad),
            ]
            # 4 rounded corner quarter-arcs
            corners = (
                (x + rad, y + rad, math.pi, 1.5 * math.pi),
                (x2 - rad, y + rad, 1.5 * math.pi, 2.0 * math.pi),
                (x2 - rad, y2 - rad, 0.0, 0.5 * math.pi),
                (x + rad, y2 - rad, 0.5 * math.pi, math.pi),
            )
            for ccx, ccy, a0, a1 in corners:
                ang = math.atan2(py - ccy, px - ccx)
                if ang < 0.0:
                    ang += 2.0 * math.pi
                if a0 <= ang <= a1 or (a1 >= 2.0 * math.pi and ang == 0.0):
                    cands.append(abs(math.hypot(px - ccx, py - ccy) - rad))
                else:
                    cands.append(math.hypot(px - (ccx + rad * math.cos(a0)), py - (ccy + rad * math.sin(a0))))
                    cands.append(math.hypot(px - (ccx + rad * math.cos(a1)), py - (ccy + rad * math.sin(a1))))
            return min(cands)
        return _point_to_rect_perimeter_dist(px, py, x, y, w, h)
    return _point_to_rect_perimeter_dist(px, py, float(geom["x"]), float(geom["y"]), float(geom["w"]), float(geom["h"]))


def _parse_polyline_points(points_str: str) -> list[tuple[float, float]]:
    nums = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", points_str or "")
    pts: list[tuple[float, float]] = []
    for i in range(0, len(nums) - 1, 2):
        try:
            pts.append((float(nums[i]), float(nums[i + 1])))
        except ValueError:
            pass
    return pts


def _infer_head_from_rel_group(rel_g: ET.Element) -> str:
    """Infer drawn edge operator strictly from child SVG geometry (never trusting data-op)."""
    polygons: list[ET.Element] = []
    head_lines: list[ET.Element] = []
    circles: list[ET.Element] = []
    dashed = False
    path_stroke = ""

    for child in list(rel_g):
        tag = _ltag(child.tag)
        if tag in ("path", "polyline"):
            if child.attrib.get("stroke-dasharray"):
                dashed = True
            path_stroke = (child.attrib.get("stroke") or "").upper()
        elif tag == "polygon":
            polygons.append(child)
        elif tag == "line":
            head_lines.append(child)
        elif tag == "circle":
            circles.append(child)

    if len(head_lines) >= 1 and not polygons:
        return "-|"
    if len(circles) >= 2 and not polygons:
        return "--"
    if len(polygons) >= 2:
        return "<->"
    if len(polygons) == 1:
        fill = (polygons[0].attrib.get("fill") or "").upper()
        if fill in ("#FFFFFF", "WHITE", "NONE"):
            return "..>"
        # Distinguish conversion (=>, blue #2B5C8F / #1D4ED8 / #2563EB) vs activation (->, teal/green)
        if path_stroke in ("#2B5C8F", "#1D4ED8", "#2563EB"):
            return "=>"
        return "->"
    return "unknown"


def readback_generated_svg(svg_path: Path, ledger: Ledger) -> dict[str, Any]:
    """Parse finished SVG back into nodes, groups, typed directed edges & nesting, then verify against ledger (RL3-RL5)."""
    tree = ET.parse(svg_path)
    root = tree.getroot()

    # Read group outer rects & exact node shape geometries strictly from SVG XML
    group_rects: dict[str, tuple[float, float, float, float]] = {}
    node_rects: dict[str, tuple[float, float, float, float]] = {}
    shape_geoms: dict[str, dict[str, Any]] = {}
    node_texts: dict[str, str] = {}
    rel_groups: dict[str, ET.Element] = {}

    for el in root.iter():
        if _ltag(el.tag) != "g":
            continue
        eid = el.attrib.get("id", "")
        if eid.startswith("group-"):
            gid = eid[len("group-") :]
            for ch in list(el):
                if _ltag(ch.tag) == "rect":
                    w = _parse_float(ch.attrib.get("width"))
                    h = _parse_float(ch.attrib.get("height"))
                    if w > 0 and h > 0:
                        gx, gy = _parse_float(ch.attrib.get("x")), _parse_float(ch.attrib.get("y"))
                        group_rects[gid] = (gx, gy, w, h)
                        shape_geoms[gid] = {"kind": "rect", "x": gx, "y": gy, "w": w, "h": h}
                        break
        elif eid.startswith("node-"):
            nid = eid[len("node-") :]
            rects = [ch for ch in list(el) if _ltag(ch.tag) == "rect"]
            if rects:
                # Choose largest rect in node group (main card box, not narrow accent bar)
                main_r = max(rects, key=lambda r: _parse_float(r.attrib.get("width")) * _parse_float(r.attrib.get("height")))
                nx = _parse_float(main_r.attrib.get("x"))
                ny = _parse_float(main_r.attrib.get("y"))
                nw = _parse_float(main_r.attrib.get("width"))
                nh = _parse_float(main_r.attrib.get("height"))
                nrx = _parse_float(main_r.attrib.get("rx"))
                node_rects[nid] = (nx, ny, nw, nh)
                shape_geoms[nid] = {"kind": "rounded_rect" if nrx >= 4.0 else "rect", "x": nx, "y": ny, "w": nw, "h": nh, "rx": nrx}
            else:
                ell = next((ch for ch in list(el) if _ltag(ch.tag) == "ellipse"), None)
                poly = next((ch for ch in list(el) if _ltag(ch.tag) == "polygon"), None)
                if ell is not None:
                    cx = _parse_float(ell.attrib.get("cx"))
                    cy = _parse_float(ell.attrib.get("cy"))
                    rx = _parse_float(ell.attrib.get("rx"))
                    ry = _parse_float(ell.attrib.get("ry"))
                    node_rects[nid] = (cx - rx, cy - ry, rx * 2.0, ry * 2.0)
                    shape_geoms[nid] = {"kind": "ellipse", "cx": cx, "cy": cy, "rx": rx, "ry": ry}
                elif poly is not None:
                    pts_p = _parse_polyline_points(poly.attrib.get("points", ""))
                    if pts_p:
                        xs = [p[0] for p in pts_p]
                        ys = [p[1] for p in pts_p]
                        node_rects[nid] = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
                        shape_geoms[nid] = {"kind": "polygon", "pts": pts_p}
            txts = ["".join(ch.itertext()).strip() for ch in list(el) if _ltag(ch.tag) == "text"]
            node_texts[nid] = " ".join(txts).strip()
        elif eid.startswith("rel-"):
            rid = eid[len("rel-") :]
            rel_groups[rid] = el

    all_boxes = {**group_rects, **node_rects}
    rl3_fails: list[str] = []
    rl4_fails: list[str] = []
    rl5_fails: list[str] = []
    parsed_edges: list[dict[str, Any]] = []

    # Check RL3 node presence & live label fidelity (catches tampered/unapplied v2 node renames on disk)
    for n in ledger.nodes:
        if n.id not in node_rects:
            rl3_fails.append(f"{n.id}: missing <g id='node-{n.id}'> in SVG")
            continue
        obs_txt = re.sub(r"\s+", " ", node_texts.get(n.id, "")).strip().lower()
        obs_compact = re.sub(r"\s+", "", obs_txt)
        exp_clean = re.sub(r"[_^]\{([^}]*)\}", r"\1", n.label or "").replace("\\n", " ")
        exp_toks = re.findall(r"[a-z0-9\u4e00-\u9fff]+", exp_clean.lower())
        if exp_toks and not all((tok in obs_txt or tok in obs_compact) for tok in exp_toks):
            rl3_fails.append(f"{n.id}: SVG text {node_texts.get(n.id, '')!r} mismatches ledger label {n.label!r}")

    # Check RL3 (endpoints on src & dst perimeter) & RL4 (drawn head matches ledger operator)
    for edge in ledger.edges:
        rg = rel_groups.get(edge.id)
        if rg is None:
            rl3_fails.append(f"{edge.id}: missing <g id='rel-{edge.id}'> in SVG")
            rl4_fails.append(f"{edge.id}: missing <g id='rel-{edge.id}'> in SVG")
            continue

        line_el = next((ch for ch in list(rg) if _ltag(ch.tag) in ("polyline", "path")), None)
        pts: list[tuple[float, float]] = []
        if line_el is not None:
            if _ltag(line_el.tag) == "polyline":
                pts = _parse_polyline_points(line_el.attrib.get("points", ""))
            else:
                pts = _parse_path_points(line_el.attrib.get("d", ""))
        if len(pts) < 2:
            rl3_fails.append(f"{edge.id}: edge path has <2 points")
            continue

        start_pt, end_pt = pts[0], pts[-1]
        src_geom = shape_geoms.get(edge.src)
        dst_geom = shape_geoms.get(edge.dst)
        # Account for explicit head trim (polyline shortened by <=5.5pt so arrow tip sits flush on true shape perimeter, P23)
        d_src = _point_to_shape_perimeter_dist(start_pt[0], start_pt[1], src_geom) if src_geom else 999.0
        d_dst = _point_to_shape_perimeter_dist(end_pt[0], end_pt[1], dst_geom) if dst_geom else 999.0

        # Check explicit head geometry anchor against true dst shape perimeter when present
        polys = [ch for ch in list(rg) if _ltag(ch.tag) == "polygon"]
        head_lines = [ch for ch in list(rg) if _ltag(ch.tag) == "line"]
        if len(polys) == 1 and dst_geom and src_geom:
            pcoords = _parse_polyline_points(polys[0].attrib.get("points", ""))
            if pcoords:
                tip = pcoords[0]
                tip_to_dst = _point_to_shape_perimeter_dist(tip[0], tip[1], dst_geom)
                tip_to_src = _point_to_shape_perimeter_dist(tip[0], tip[1], src_geom)
                if tip_to_dst > 6.5 and tip_to_src < tip_to_dst:
                    rl3_fails.append(f"{edge.id}: arrowhead tip sits on source '{edge.src}' instead of target '{edge.dst}' (reversed)")
                elif tip_to_dst <= 4.0 and d_dst <= 8.0:
                    d_dst = tip_to_dst
        elif len(head_lines) == 1 and dst_geom:
            mx = (_parse_float(head_lines[0].attrib.get("x1")) + _parse_float(head_lines[0].attrib.get("x2"))) * 0.5
            my = (_parse_float(head_lines[0].attrib.get("y1")) + _parse_float(head_lines[0].attrib.get("y2"))) * 0.5
            d_bar = _point_to_shape_perimeter_dist(mx, my, dst_geom)
            if d_bar <= 4.5 and d_dst <= 8.0:
                d_dst = d_bar

        if d_src > 7.5:
            rl3_fails.append(f"{edge.id}: start {start_pt} is {d_src:.1f}pt off source '{edge.src}'")
        if d_dst > 7.5:
            rl3_fails.append(f"{edge.id}: end {end_pt} is {d_dst:.1f}pt off target '{edge.dst}'")

        inferred_op = _infer_head_from_rel_group(rg)
        # Allow -> and => head compatibility ONLY when exact match; fail if inhibition/activation/binding/hedged mismatch!
        op_match = (inferred_op == edge.op) or (edge.op in ("->", "=>") and inferred_op == edge.op)
        if not op_match:
            rl4_fails.append(f"{edge.id}: ledger expects '{edge.op}', SVG geometry draws '{inferred_op}'")

        parsed_edges.append({
            "id": edge.id, "src": edge.src, "dst": edge.dst,
            "expected_op": edge.op, "drawn_op": inferred_op,
            "d_src_pt": round(d_src, 2), "d_dst_pt": round(d_dst, 2),
        })

    # Check RL5: geometric nesting of every node/group with `in=`
    for n in ledger.nodes:
        if not n.group:
            continue
        nb = node_rects.get(n.id)
        gb = group_rects.get(n.group)
        if not nb or not gb:
            rl5_fails.append(f"{n.id}: missing box for member or parent group '{n.group}'")
            continue
        nx, ny, nw, nh = nb
        gx, gy, gw, gh = gb
        eps = 1.5
        if not (nx >= gx - eps and ny >= gy - eps and nx + nw <= gx + gw + eps and ny + nh <= gy + gh + eps):
            rl5_fails.append(f"{n.id} box {nb} not contained inside group '{n.group}' box {gb}")

    nested_cnt = sum(1 for n in ledger.nodes if n.group)
    checks = [
        {
            "id": "RL3", "target": "every drawn edge starts on source and ends on target perimeter",
            "method": "svg_geometry_readback", "expected": "0 endpoint/direction mismatches",
            "observed": (
                f"{len(ledger.nodes)} nodes & {len(ledger.edges)} edge endpoints verified on shape perimeters"
                if not rl3_fails else "; ".join(rl3_fails[:4])
            ),
            "verdict": "pass" if not rl3_fails else "fail",
        },
        {
            "id": "RL4", "target": "every drawn arrowhead geometry matches ledger operator",
            "method": "svg_geometry_readback", "expected": "0 head-type mismatches",
            "observed": (
                f"{len(ledger.edges)} arrowhead geometries match ledger operators"
                if not rl4_fails else "; ".join(rl4_fails[:4])
            ),
            "verdict": "pass" if not rl4_fails else "fail",
        },
        {
            "id": "RL5", "target": "every member node geometrically nested inside its `in=` group box",
            "method": "svg_geometry_readback", "expected": "0 nesting violations",
            "observed": (
                f"{nested_cnt} nested member node(s) verified inside group boxes"
                if not rl5_fails else "; ".join(rl5_fails[:4])
            ),
            "verdict": "pass" if not rl5_fails else "fail",
        },
    ]

    return {
        "nodes_found": len(node_rects),
        "groups_found": len(group_rects),
        "edges_found": len(rel_groups),
        "parsed_edges": parsed_edges,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# 3. SVG-to-SVG element diff for generated figure v1 -> v2 edits (VE1)
# ---------------------------------------------------------------------------

def _index_svg_elements(svg_path: Path) -> dict[str, dict[str, Any]]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    out: dict[str, dict[str, Any]] = {}
    for el in root.iter():
        eid = el.attrib.get("id")
        if not eid:
            continue
        tag = _ltag(el.tag)
        # Skip root/layer wrapper containers so descendant text changes don't pollute top-level layer diffs
        if tag == "svg" or eid.startswith("layer-"):
            continue
        txt = " ".join("".join(el.itertext()).split())
        sig_attrs = {
            k: v for k, v in el.attrib.items()
            if k in ("x", "y", "width", "height", "fill", "stroke", "style", "d", "points", "transform", "data-op")
        }
        out[eid] = {"tag": tag, "text": txt, "attrs": sig_attrs}
    return out


def diff_svgs(svg_v1: Path, svg_v2: Path) -> dict[str, Any]:
    """Compare semantic elements between v1 and v2 SVGs by ID."""
    m1 = _index_svg_elements(svg_v1)
    m2 = _index_svg_elements(svg_v2)
    ids1, ids2 = set(m1.keys()), set(m2.keys())
    added = sorted(ids2 - ids1)
    removed = sorted(ids1 - ids2)
    changed: list[dict[str, Any]] = []
    unchanged = 0
    for eid in sorted(ids1 & ids2):
        if m1[eid] != m2[eid]:
            changed.append({"id": eid, "before": m1[eid], "after": m2[eid]})
        else:
            unchanged += 1
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged,
        "total_v1": len(ids1),
        "total_v2": len(ids2),
    }


def verify_svg_relations_and_legend(
    svg_path: Path,
    ledger: Optional[Ledger] = None,
) -> list[dict[str, Any]]:
    """Live disk audit of visible relation arrows, dashedness, and legend encoding in saved SVG (RL3-RL5 + RL7)."""
    checks: list[dict[str, Any]] = []
    if not svg_path.is_file() or svg_path.stat().st_size == 0:
        return checks
    try:
        root = ET.parse(svg_path).getroot()
    except Exception:
        return checks

    if ledger is not None and (ledger.edges or ledger.nodes):
        rb = readback_generated_svg(svg_path, ledger)
        checks.extend(rb.get("checks") or [])

    # RL7: Visible edge styling (head geometry + stroke-dasharray) matches semantic basis/op AND legend encoding
    rel_groups = [el for el in root.iter() if _ltag(el.tag) == "g" and el.attrib.get("id", "").startswith("rel-")]
    if not rel_groups:
        return checks

    rl7_issues: list[str] = []
    drawn_classes: set[tuple[str, bool]] = set()
    for rg in rel_groups:
        rid = rg.attrib.get("id", "")
        op = rg.attrib.get("data-op", "")
        basis = rg.attrib.get("data-basis", "")
        line_el = next((ch for ch in list(rg) if _ltag(ch.tag) in ("polyline", "path")), None)
        has_dash = bool(line_el is not None and (line_el.attrib.get("stroke-dasharray") or "").strip())
        expects_dash = (basis == "hedged") or (op == "..>")
        if expects_dash and not has_dash:
            rl7_issues.append(f"{rid}: hedged/proposed relation rendered solid instead of dashed")
        elif (not expects_dash) and op in ("->", "-|", "=>", "--", "<->") and has_dash:
            rl7_issues.append(f"{rid}: solid {op} relation rendered dashed without hedged basis")
        inferred_op = _infer_head_from_rel_group(rg)
        if op and inferred_op != op and not (op in ("->", "=>") and inferred_op == op):
            rl7_issues.append(f"{rid}: visible head '{inferred_op}' disagrees with data-op '{op}'")
        if op:
            drawn_classes.add((op, has_dash))

    legend_g = next((el for el in root.iter() if el.attrib.get("id") == "legend-grammar"), None)
    if legend_g is None:
        rl7_issues.append("missing legend-grammar for drawn relation arrows")
    else:
        leg_lines = [ch for ch in legend_g.iter() if _ltag(ch.tag) == "line" and ch.attrib.get("id", "").startswith("legend-line-")]
        leg_classes: set[tuple[str, bool]] = set()
        leg_has_dashed = False
        for ll in leg_lines:
            l_dash = bool((ll.attrib.get("stroke-dasharray") or "").strip())
            if l_dash:
                leg_has_dashed = True
            l_op = ll.attrib.get("data-op", "")
            if l_op:
                leg_classes.add((l_op, l_dash))
        for op_c, dash_c in sorted(drawn_classes):
            if leg_classes:
                if (op_c, dash_c) not in leg_classes:
                    rl7_issues.append(
                        f"drawn edge class ({op_c}, {'dashed' if dash_c else 'solid'}) missing matching swatch in legend"
                    )
            elif dash_c and not leg_has_dashed:
                rl7_issues.append("drawn dashed hedged edge has no dashed swatch in legend")

    checks.append({
        "id": "RL7",
        "target": "visible arrow geometry, dashedness, and legend encoding match relation meaning",
        "method": "live_disk_svg_relation_legend_audit",
        "expected": "all drawn edge styles consistent with data-op/data-basis and legend",
        "observed": (
            f"{len(rel_groups)} drawn edge(s) across {len(drawn_classes)} style class(es) match legend"
            if not rl7_issues else "; ".join(rl7_issues)
        ),
        "verdict": "pass" if not rl7_issues else "fail",
    })
    return checks

"""SVG inspection (provided & generated), geometry-based read-back safeguard (DF8, RL3-RL5),
and SVG-to-SVG element diffing (VE1) (W5 / T16 & W7 / T18).

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation, Overflow, ROUND_HALF_UP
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


_XML_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]{1,15});")


def _split_css_decls(style_str: str) -> list[str]:
    """Split CSS `prop:val;...` declarations without slicing XML entities like `&quot;` or `&#34;`."""
    if not style_str:
        return []
    ents: list[str] = []

    def _mask(m: re.Match[str]) -> str:
        ents.append(m.group(0))
        return f"\x00ENT{len(ents) - 1}\x00"

    masked = _XML_ENTITY_RE.sub(_mask, style_str)
    parts = masked.split(";")
    if not ents:
        return parts
    return [re.sub(r"\x00ENT(\d+)\x00", lambda mm: ents[int(mm.group(1))], p) for p in parts]


def _parse_style(style_str: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in _split_css_decls(style_str or ""):
        if ":" in part:
            k, v = part.split(":", 1)
            v_clean = re.sub(r"\s*!important\s*$", "", v.strip(), flags=re.I)
            out[k.strip().lower()] = v_clean
    return out


_CSS_SIMPLE_CLASS_RE = re.compile(r"^\.([A-Za-z_][\w-]*)$")
_STYLE_PRESENTATION_KEYS = (
    "fill", "stroke", "stroke-width", "stroke-dasharray", "marker-end", "marker-start",
    "opacity", "fill-opacity", "stroke-opacity", "font-size", "font-weight", "font-family",
)
_DEFS_CONTAINERS = {
    "defs", "marker", "clipPath", "mask", "pattern", "symbol",
    "linearGradient", "radialGradient", "filter",
}


def _strip_css_at_rules(css_text: str) -> str:
    """Strip top-level `@charset`/`@import` statements and nested `@media`/`@keyframes`/`@supports` blocks."""
    s = re.sub(r"@(?:charset|import|namespace)\b[^;]*;", "", css_text, flags=re.I)
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        if s[i] == "@":
            # Skip @rule until matching nested '}' or ';'
            j = i + 1
            while j < n and s[j] not in "{;":
                j += 1
            if j < n and s[j] == ";":
                i = j + 1
                continue
            if j < n and s[j] == "{":
                depth = 1
                j += 1
                while j < n and depth > 0:
                    if s[j] == "{":
                        depth += 1
                    elif s[j] == "}":
                        depth -= 1
                    j += 1
                i = j
                continue
        out.append(s[i])
        i += 1
    return "".join(out)


def parse_svg_css_classes(root: ET.Element) -> dict[str, dict[str, str]]:
    """Parse top-level strict `.class { ... }` CSS rules from `<style>` blocks (ignoring comments, `@media`, pseudo-classes)."""
    css_map: dict[str, dict[str, str]] = {}
    for el in root.iter():
        if _ltag(el.tag) != "style":
            continue
        raw = "".join(el.itertext())
        if not raw.strip():
            continue
        cleaned = _strip_css_at_rules(re.sub(r"/\*.*?\*/", "", raw, flags=re.S))
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", cleaned, flags=re.S):
            sels_raw, body = m.group(1), m.group(2)
            props = _parse_style(body)
            if not props:
                continue
            for sel in sels_raw.split(","):
                mc = _CSS_SIMPLE_CLASS_RE.match(sel.strip())
                if mc:
                    css_map.setdefault(mc.group(1), {}).update(props)
    return css_map


def _resolve_el_style(el: ET.Element, css_classes: dict[str, dict[str, str]]) -> dict[str, str]:
    """Resolve effective style in SVG/CSS cascade order: XML presentation attrs < CSS classes < inline style=."""
    resolved: dict[str, str] = {}
    for ak, av in el.attrib.items():
        al = ak.lower()
        if al in _STYLE_PRESENTATION_KEYS and av.strip():
            resolved[al] = av.strip()
    for cls in (el.attrib.get("class") or "").split():
        if cls in css_classes:
            resolved.update(css_classes[cls])
    st_inline = _parse_style(el.attrib.get("style", ""))
    resolved.update(st_inline)
    return resolved


_INLINE_STYLE_ATTRS = {"dx", "font-weight", "font-style", "font-size", "fill", "class", "style", "letter-spacing", "text-decoration"}


def _tspan_line_kind(el: ET.Element) -> str:
    """Classify `<tspan>` as `'line'` (explicit new line), `'script'` (inline sub/sup), `'inline'` (inline span), or `'bare'`."""
    l_attrs = {ak.split("}", 1)[-1].lower(): av for ak, av in el.attrib.items()}
    if "x" in l_attrs or "y" in l_attrs or l_attrs.get("role", "").lower() == "line":
        return "line"
    st = _parse_style(el.attrib.get("style", ""))
    if "baseline-shift" in st or "baseline-shift" in l_attrs:
        return "script"
    dy_raw = (l_attrs.get("dy") or "").strip()
    if dy_raw:
        m = re.match(r"^([-+]?[0-9]*\.?[0-9]+)(em|ex|px|pt|%)?$", dy_raw, flags=re.I)
        if m:
            v = abs(float(m.group(1)))
            u = (m.group(2) or "").lower()
            is_small = (v < 0.75) if u in ("em", "ex") else ((v < 75.0) if u == "%" else (v < 5.0))
            return "script" if is_small else "line"
    if any(k in _INLINE_STYLE_ATTRS for k in l_attrs):
        return "inline"
    return "bare"


_NON_TEXT_CHILD_TAGS = {"title", "desc", "metadata", "script", "style"}


def extract_svg_element_text(el: ET.Element) -> str:
    """Extract visible text inserting spaces between multiline `<tspan>` siblings while preserving inline sub/sup/styled spans."""
    parts: list[str] = []

    def _walk(node: ET.Element) -> None:
        if node.text:
            parts.append(node.text)
        prev_kind = ""
        for ch in list(node):
            ctag = _ltag(ch.tag)
            if ctag.lower() in _NON_TEXT_CHILD_TAGS:
                if ch.tail:
                    parts.append(ch.tail)
                    if ch.tail.strip():
                        prev_kind = "text"
                continue
            if ctag == "tspan":
                cur_kind = _tspan_line_kind(ch)
                prev_txt = "".join(parts)
                has_prev_txt = bool(prev_txt.strip())
                prev_ends_hyphen_or_ws = bool(prev_txt) and (prev_txt[-1].isspace() or prev_txt[-1] in "-/([")
                need_space = False
                if has_prev_txt and not prev_ends_hyphen_or_ws:
                    if cur_kind == "line":
                        need_space = True
                    elif cur_kind == "bare" and prev_kind == "bare":
                        need_space = True
                if need_space:
                    parts.append(" ")
                _walk(ch)
                prev_kind = cur_kind
            else:
                _walk(ch)
                prev_kind = ""
            if ch.tail:
                parts.append(ch.tail)
                if ch.tail.strip():
                    prev_kind = "text"

    _walk(el)
    return " ".join("".join(parts).split())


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
    """Inventory IDs, texts, groups, shapes, connectors, and raster status of any SVG."""
    tree = ET.parse(svg_path)
    root = tree.getroot()

    texts: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    connectors: list[dict[str, Any]] = []
    shapes: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    all_ids: list[str] = []

    css_classes = parse_svg_css_classes(root)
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
            if _ltag(cur.tag) in _DEFS_CONTAINERS:
                return True
            cur = parent_map.get(cur)
        return False

    def _norm_marker(val: str) -> str:
        v = (val or "").strip()
        return "" if v.lower() == "none" else v

    for el in root.iter():
        tag = _ltag(el.tag)
        eid = el.attrib.get("id", "")
        if eid:
            all_ids.append(eid)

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

        resolved = _resolve_el_style(el, css_classes)

        if tag == "g" and eid:
            lbl = (
                el.attrib.get("{http://www.inkscape.org/namespaces/inkscape}label")
                or el.attrib.get("data-label")
                or eid
            )
            groups.append({"id": eid, "label": lbl, "children": len(list(el))})
        elif tag == "text":
            txt = extract_svg_element_text(el)
            x = _parse_float(el.attrib.get("x"))
            y = _parse_float(el.attrib.get("y"))
            if x == 0.0 and y == 0.0:
                for ts in el:
                    if _ltag(ts.tag) == "tspan":
                        x = _parse_float(ts.attrib.get("x"), x)
                        y = _parse_float(ts.attrib.get("y"), y)
                        break
            fill = resolved.get("fill", "")
            texts.append({
                "id": eid, "text": txt, "x": round(x, 2), "y": round(y, 2),
                "fill": fill, "group": _parent_group_id(el),
            })
        elif tag == "image":
            images.append({
                "id": eid,
                "w": _parse_float(el.attrib.get("width")),
                "h": _parse_float(el.attrib.get("height")),
            })
        elif tag == "path":
            d = el.attrib.get("d", "")
            pts = _parse_path_points(d)
            m_end = _norm_marker(resolved.get("marker-end", ""))
            m_start = _norm_marker(resolved.get("marker-start", ""))
            is_open = not d.strip().endswith(("Z", "z"))
            if len(pts) >= 2 and (m_end or m_start or is_open):
                connectors.append({
                    "id": eid, "tag": "path",
                    "start": [round(pts[0][0], 2), round(pts[0][1], 2)],
                    "end": [round(pts[-1][0], 2), round(pts[-1][1], 2)],
                    "marker_start": m_start,
                    "marker_end": m_end,
                    "stroke": resolved.get("stroke", ""),
                    "group": _parent_group_id(el),
                })
            elif eid and len(pts) >= 2 and not is_open:
                xs_p = [p[0] for p in pts]
                ys_p = [p[1] for p in pts]
                sx, sy = min(xs_p), min(ys_p)
                sh_rec: dict[str, Any] = {
                    "id": eid, "tag": "path",
                    "x": round(sx, 2), "y": round(sy, 2),
                    "w": round(max(xs_p) - sx, 2), "h": round(max(ys_p) - sy, 2),
                    "fill": resolved.get("fill", ""),
                    "stroke": resolved.get("stroke", ""),
                    "group": _parent_group_id(el),
                }
                if "data-value" in el.attrib:
                    sh_rec["data-value"] = el.attrib["data-value"]
                shapes.append(sh_rec)
        elif tag == "line":
            connectors.append({
                "id": eid, "tag": "line",
                "start": [round(_parse_float(el.attrib.get("x1")), 2), round(_parse_float(el.attrib.get("y1")), 2)],
                "end": [round(_parse_float(el.attrib.get("x2")), 2), round(_parse_float(el.attrib.get("y2")), 2)],
                "marker_start": _norm_marker(resolved.get("marker-start", "")),
                "marker_end": _norm_marker(resolved.get("marker-end", "")),
                "stroke": resolved.get("stroke", ""),
                "group": _parent_group_id(el),
            })
        elif tag == "polyline":
            pts = _parse_polyline_points(el.attrib.get("points", ""))
            if len(pts) >= 2:
                connectors.append({
                    "id": eid, "tag": "polyline",
                    "start": [round(pts[0][0], 2), round(pts[0][1], 2)],
                    "end": [round(pts[-1][0], 2), round(pts[-1][1], 2)],
                    "marker_start": _norm_marker(resolved.get("marker-start", "")),
                    "marker_end": _norm_marker(resolved.get("marker-end", "")),
                    "stroke": resolved.get("stroke", ""),
                    "group": _parent_group_id(el),
                })
        elif tag in ("rect", "circle", "ellipse", "polygon") and eid:
            if tag == "rect":
                sx = _parse_float(el.attrib.get("x"))
                sy = _parse_float(el.attrib.get("y"))
                sw = _parse_float(el.attrib.get("width"))
                sh = _parse_float(el.attrib.get("height"))
            elif tag == "circle":
                cx = _parse_float(el.attrib.get("cx"))
                cy = _parse_float(el.attrib.get("cy"))
                rr = _parse_float(el.attrib.get("r"))
                sx, sy, sw, sh = cx - rr, cy - rr, 2.0 * rr, 2.0 * rr
            elif tag == "ellipse":
                cx = _parse_float(el.attrib.get("cx"))
                cy = _parse_float(el.attrib.get("cy"))
                rx = _parse_float(el.attrib.get("rx"))
                ry = _parse_float(el.attrib.get("ry"))
                sx, sy, sw, sh = cx - rx, cy - ry, 2.0 * rx, 2.0 * ry
            else:
                ppts = _parse_polyline_points(el.attrib.get("points", ""))
                if ppts:
                    xs_p = [p[0] for p in ppts]
                    ys_p = [p[1] for p in ppts]
                    sx, sy = min(xs_p), min(ys_p)
                    sw, sh = max(xs_p) - sx, max(ys_p) - sy
                else:
                    sx = sy = sw = sh = 0.0
            sh_rec: dict[str, Any] = {
                "id": eid, "tag": tag,
                "x": round(sx, 2), "y": round(sy, 2),
                "w": round(sw, 2), "h": round(sh, 2),
                "fill": resolved.get("fill", ""),
                "stroke": resolved.get("stroke", ""),
                "group": _parent_group_id(el),
            }
            if "data-value" in el.attrib:
                sh_rec["data-value"] = el.attrib["data-value"]
            shapes.append(sh_rec)

    return {
        "file": str(svg_path),
        "width": root.attrib.get("width", ""),
        "height": root.attrib.get("height", ""),
        "viewBox": root.attrib.get("viewBox", ""),
        "is_raster_only": len(images) > 0 and len(texts) == 0,
        "counts": {
            "ids": len(all_ids),
            "texts": len(texts),
            "groups": len(groups),
            "connectors": len(connectors),
            "shapes": len(shapes),
            "markers": len(markers),
            "images": len(images),
        },
        "groups": groups,
        "texts": texts,
        "connectors": connectors,
        "shapes": shapes,
        "markers": markers,
    }


def format_svg_inventory(inv: dict[str, Any], limit: int = 24) -> str:
    c = inv["counts"]
    ls = [f"SVG: {Path(inv['file']).name} ({inv['width']}x{inv['height']} vb={inv['viewBox'] or 'none'})", f"Counts: ids={c['ids']} texts={c['texts']} groups={c['groups']} connectors={c['connectors']} shapes={c['shapes']} markers={c.get('markers', 0)} images={c['images']} raster_only={inv['is_raster_only']}"]
    for lbl, seq, k in (("Markers", inv.get("markers") or [], 12), ("Groups", inv.get("groups") or [], 10)):
        if seq: ls.append(f"{lbl} ({len(seq)}): {', '.join(x['id'] for x in seq[:k])}{f', ... (+{len(seq) - k})' if len(seq) > k else ''}")
    txts = [t for t in (inv.get("texts") or []) if t.get("id")] + [t for t in (inv.get("texts") or []) if not t.get("id")]
    tc = min(limit, 14)
    ls.append("Texts (sample id | text | pos | fill):")
    ls.extend(f"  {('#' + t['id']) if t.get('id') else '(anon)'}: \"{t['text'][:55]}\" @({t['x']},{t['y']}) fill={t['fill'] or 'inherit'}" for t in txts[:tc])
    if len(txts) > tc: ls.append(f"  ... ({len(txts) - tc} more texts in svg_inventory.json)")
    cns = [x for x in (inv.get("connectors") or []) if x.get("id")]
    if cns:
        ls.append("Connectors (sample):")
        ls.extend(f"  #{x['id']} ({x['tag']}): ({x['start'][0]},{x['start'][1]})->({x['end'][0]},{x['end'][1]}) stroke={x.get('stroke') or 'inherit'} marker={x.get('marker_end') or x.get('marker_start') or 'none'}" for x in cns[:6])
    shs = inv.get("shapes") or []
    if shs:
        ls.append("Shapes (sample):")
        ls.extend(f"  #{x['id']} ({x['tag']}): @({x['x']},{x['y']}) {x['w']}x{x['h']} fill={x.get('fill') or 'inherit'}" + (f" val={x['data-value']}" if "data-value" in x else "") for x in shs[:6])
    return "\n".join(ls[:36])


# ---------------------------------------------------------------------------
# 2. Geometry-based Read-back Safeguard for generated SVGs (DF8, RL3-RL5)
# ---------------------------------------------------------------------------

def _point_to_rect_perimeter_dist(px: float, py: float, rx: float, ry: float, rw: float, rh: float) -> float:
    """Minimum Euclidean distance from point (px, py) to the perimeter of rectangle (rx, ry, rw, rh)."""
    x2, y2 = rx + rw, ry + rh
    # Clamp to each of the 4 sides
    d_top = math.hypot(px - max(rx, min(x2, px)), py - ry)
    d_bot = math.hypot(px - max(rx, min(x2, px)), py - y2)
    d_left = math.hypot(px - rx, py - max(ry, min(y2, py)))
    d_right = math.hypot(px - x2, py - max(ry, min(y2, py)))
    return min(d_top, d_bot, d_left, d_right)


def _parse_polyline_points(points_str: str) -> list[tuple[float, float]]:
    nums = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", points_str or "")
    pts: list[tuple[float, float]] = []
    for i in range(0, len(nums) - 1, 2):
        try:
            pts.append((float(nums[i]), float(nums[i + 1])))
        except ValueError:
            pass
    return pts


def _parse_translate_xy(transform: str) -> tuple[float, float]:
    """Extract cumulative (tx, ty) translation from SVG transform attr (translate / matrix)."""
    if not transform: return 0.0, 0.0
    tx = ty = 0.0
    num = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
    for m in re.finditer(rf"translate\(\s*({num})(?:[\s,]+({num}))?\s*\)", transform):
        tx += float(m.group(1)); ty += float(m.group(2)) if m.group(2) is not None else 0.0
    for m in re.finditer(r"matrix\(\s*([^)]+)\)", transform):
        ns = [float(v) for v in re.findall(num, m.group(1))]
        if len(ns) == 6: tx += ns[4]; ty += ns[5]
    return tx, ty


def _has_real_dash(val: str) -> bool:
    s = (val or "").strip().lower()
    return bool(s and s != "none" and any(float(v) > 0.0 for v in re.findall(r"[0-9]+(?:\.[0-9]+)?", s)))


def _extract_el_shape(el: ET.Element, ox: float = 0.0, oy: float = 0.0) -> Optional[dict[str, Any]]:
    tag, (tx, ty) = _ltag(el.tag), _parse_translate_xy(el.attrib.get("transform", ""))
    dx, dy = ox + tx, oy + ty
    if tag == "rect":
        w, h = _parse_float(el.attrib.get("width")), _parse_float(el.attrib.get("height"))
        if w <= 0 or h <= 0: return None
        return {"kind": "rect", "bbox": (_parse_float(el.attrib.get("x")) + dx, _parse_float(el.attrib.get("y")) + dy, w, h), "area": w * h}
    if tag == "circle":
        r = _parse_float(el.attrib.get("r"))
        if r <= 0: return None
        cx, cy = _parse_float(el.attrib.get("cx")) + dx, _parse_float(el.attrib.get("cy")) + dy
        return {"kind": "circle", "cx": cx, "cy": cy, "r": r, "bbox": (cx - r, cy - r, 2 * r, 2 * r), "area": math.pi * r * r}
    if tag == "ellipse":
        rx, ry = _parse_float(el.attrib.get("rx")), _parse_float(el.attrib.get("ry"))
        if rx <= 0 or ry <= 0: return None
        cx, cy = _parse_float(el.attrib.get("cx")) + dx, _parse_float(el.attrib.get("cy")) + dy
        return {"kind": "ellipse", "cx": cx, "cy": cy, "rx": rx, "ry": ry, "bbox": (cx - rx, cy - ry, 2 * rx, 2 * ry), "area": math.pi * rx * ry}
    if tag in ("polygon", "path"):
        raw = _parse_polyline_points(el.attrib.get("points", "")) if tag == "polygon" else _parse_path_points(el.attrib.get("d", ""))
        pts = [(px + dx, py + dy) for px, py in raw]
        if len(pts) < (3 if tag == "polygon" else 2): return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        bw, bh = max(xs) - min(xs), max(ys) - min(ys)
        if (bw <= 0 and bh <= 0) or (tag == "path" and (bw <= 0 or bh <= 0)): return None
        return {"kind": "polygon" if tag == "polygon" else "rect", "pts": pts, "bbox": (min(xs), min(ys), bw, bh), "area": bw * bh}
    return None


def _extract_group_main_shape(g: ET.Element, ox: float = 0.0, oy: float = 0.0) -> Optional[dict[str, Any]]:
    gx, gy = _parse_translate_xy(g.attrib.get("transform", ""))
    tx, ty, cands = ox + gx, oy + gy, []
    for ch in list(g):
        sh = _extract_el_shape(ch, tx, ty)
        if sh is not None: cands.append((not ch.attrib.get("id", "").startswith(("accent-", "header-", "fill-group-")), sh["area"], sh))
        elif _ltag(ch.tag) == "g":
            sub = _extract_group_main_shape(ch, tx, ty)
            if sub is not None: cands.append((True, sub["area"], sub))
    if not cands: return None
    pool = [c for c in cands if c[0]] or cands
    return max(pool, key=lambda x: x[1])[2]


def _point_to_seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12: return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _point_to_shape_dist(px: float, py: float, shape: dict[str, Any]) -> float:
    k = shape.get("kind", "rect")
    if k == "circle": return abs(math.hypot(px - shape["cx"], py - shape["cy"]) - shape["r"])
    if k == "ellipse":
        cx, cy, rx, ry = shape["cx"], shape["cy"], shape["rx"], shape["ry"]
        return min(math.hypot(px - (cx + rx * math.cos(2 * math.pi * i / 36)), py - (cy + ry * math.sin(2 * math.pi * i / 36))) for i in range(36))
    if k == "polygon":
        pts = shape["pts"]
        return min(_point_to_seg_dist(px, py, pts[i][0], pts[i][1], pts[(i + 1) % len(pts)][0], pts[(i + 1) % len(pts)][1]) for i in range(len(pts)))
    return _point_to_rect_perimeter_dist(px, py, *shape["bbox"])


def _svg_u_to_pt(root: ET.Element, target_width_mm: Optional[float] = None) -> float:
    vb = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", root.attrib.get("viewBox", ""))
    vw = float(vb[2]) if len(vb) == 4 and float(vb[2]) > 0 else 0.0
    wm = float(target_width_mm) if (target_width_mm is not None and target_width_mm > 10.0) else 0.0
    if wm <= 0.0:
        mw = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(mm|cm|in|pt|px)?", root.attrib.get("width", ""), flags=re.I)
        if mw:
            v, u = float(mw.group(1)), (mw.group(2) or "px").lower()
            wm = {"mm": v, "cm": v * 10.0, "in": v * 25.4, "pt": v * (25.4 / 72.0), "px": v * (25.4 / 96.0)}.get(u, v * (25.4 / 96.0))
    return (wm * (72.0 / 25.4)) / vw if (vw > 0.0 and wm > 0.0) else 1.0


def _parse_marker_kinds(root: ET.Element, css_classes: Optional[dict[str, dict[str, str]]] = None) -> dict[str, str]:
    css, out = (css_classes if css_classes is not None else parse_svg_css_classes(root)), {}
    for el in root.iter():
        if _ltag(el.tag) != "marker" or not el.attrib.get("id"): continue
        mid = el.attrib["id"]
        ml = mid.lower()
        if any(k in ml for k in ("tbar", "inhib", "blunt", "flat")): out[mid] = "-|"; continue
        if any(k in ml for k in ("dot", "circle", "bind")): out[mid] = "--"; continue
        if any(k in ml for k in ("hedg", "hollow", "open-tri", "proposed")): out[mid] = "..>"; continue
        chs = list(el)
        tags = [_ltag(c.tag) for c in chs]
        if "line" in tags and "path" not in tags and "polygon" not in tags: out[mid] = "-|"
        elif "circle" in tags and "path" not in tags and "polygon" not in tags: out[mid] = "--"
        elif "polygon" in tags or "path" in tags:
            gm = next(c for c in chs if _ltag(c.tag) in ("polygon", "path"))
            st = _resolve_el_style(gm, css)
            fl, sk = (st.get("fill") or "").strip().lower(), (st.get("stroke") or "").strip().lower()
            closed = (_ltag(gm.tag) == "polygon") or bool(re.search(r"[Zz]\s*$", gm.attrib.get("d", "")))
            out[mid] = "->" if ((not closed) and fl == "none" and sk and sk != "none") else ("..>" if (closed and fl in ("#ffffff", "#fff", "white", "none")) else "->")
        else: out[mid] = "->"
    return out


def _extract_marker_id(ref: str) -> str:
    m = re.search(r"url\(\s*(?:&quot;|&#34;|&#39;|[\"'])?#([^)\"'&;\s]+)", ref or "", flags=re.I)
    return m.group(1).strip() if m else ""


def _infer_head_from_rel_group(rel_g: ET.Element, marker_kinds: Optional[dict[str, str]] = None, css_classes: Optional[dict[str, dict[str, str]]] = None) -> str:
    css, mk, dop = css_classes or {}, marker_kinds or {}, (rel_g.attrib.get("data-op") or "").strip()
    polys, lines, shafts, circs, psk = [], [], [], [], ""
    for ch in list(rel_g):
        tg = _ltag(ch.tag)
        if tg in ("path", "polyline"):
            shafts.append(ch); psk = (_resolve_el_style(ch, css).get("stroke") or ch.attrib.get("stroke") or "").upper()
        elif tg == "polygon": polys.append(ch)
        elif tg == "line": lines.append(ch)
        elif tg == "circle": circs.append(ch)
    pri = shafts[0] if shafts else (lines[0] if len(lines) == 1 else None)
    if pri is not None and not polys:
        st = _resolve_el_style(pri, css)
        ke, ks = mk.get(_extract_marker_id(st.get("marker-end", "")), ""), mk.get(_extract_marker_id(st.get("marker-start", "")), "")
        if ke and ks:
            if ke == "--" and ks == "--": return "--"
            if ke == "->" and ks == "->": return "<->"
        if ke: return dop if (ke == "->" and dop in ("->", "=>")) else ke
    hlines = lines if shafts else (lines[1:] if len(lines) >= 2 else [])
    if hlines and not polys: return "-|"
    if len(circs) >= 2 and not polys: return "--"
    if len(polys) >= 2: return "<->"
    if len(polys) == 1:
        fl = (_resolve_el_style(polys[0], css).get("fill") or "").strip().upper()
        if fl in ("#FFFFFF", "#FFF", "WHITE", "NONE"): return "..>"
        return dop if dop in ("->", "=>") else ("=>" if psk in ("#1D4ED8", "#2563EB") else "->")
    return "--" if (not shafts and len(lines) == 1 and dop == "--") else "unknown"


def _tf_anc(el: Optional[ET.Element], pm: dict[ET.Element, ET.Element]) -> tuple[float, float]:
    tx = ty = 0.0
    while el is not None: dx, dy = _parse_translate_xy(el.attrib.get("transform", "")); tx, ty, el = tx + dx, ty + dy, pm.get(el)
    return tx, ty


def readback_generated_svg(svg_path: Path, ledger: Ledger, *, dom_port_gaps: Optional[dict[str, dict[str, Any]]] = None, target_width_mm: Optional[float] = None) -> dict[str, Any]:
    root = ET.parse(svg_path).getroot()
    css, pm = parse_svg_css_classes(root), {c: p for p in root.iter() for c in p}
    mk, u2p = _parse_marker_kinds(root, css), _svg_u_to_pt(root, target_width_mm)
    gsh, nsh, rgs = {}, {}, {}
    for el in root.iter():
        if _ltag(el.tag) != "g": continue
        eid = el.attrib.get("id", "")
        if eid.startswith("group-"):
            s = _extract_group_main_shape(el, *_tf_anc(pm.get(el), pm))
            if s: gsh[eid[6:]] = s
        elif eid.startswith("node-"):
            s = _extract_group_main_shape(el, *_tf_anc(pm.get(el), pm))
            if s: nsh[eid[5:]] = s
        elif eid.startswith("rel-"): rgs[eid[4:]] = el
    shapes, f3, f4, f5, pe = {**gsh, **nsh}, [], [], [], []
    for e in ledger.edges:
        rg = rgs.get(e.id)
        if rg is None: f3.append(f"{e.id}: missing <g id='rel-{e.id}'>"); f4.append(f"{e.id}: missing <g id='rel-{e.id}'>"); continue
        rx, ry = _tf_anc(rg, pm)
        le = next((c for c in list(rg) if _ltag(c.tag) in ("polyline", "path")), None)
        if le is None: le = next((c for c in list(rg) if _ltag(c.tag) == "line"), None)
        pts = []
        if le is not None:
            lx, ly = _parse_translate_xy(le.attrib.get("transform", ""))
            ox, oy, lt = rx + lx, ry + ly, _ltag(le.tag)
            if lt == "polyline": pts = [(x + ox, y + oy) for x, y in _parse_polyline_points(le.attrib.get("points", ""))]
            elif lt == "path": pts = [(x + ox, y + oy) for x, y in _parse_path_points(le.attrib.get("d", ""))]
            elif lt == "line": pts = [(_parse_float(le.attrib.get("x1")) + ox, _parse_float(le.attrib.get("y1")) + oy), (_parse_float(le.attrib.get("x2")) + ox, _parse_float(le.attrib.get("y2")) + oy)]
        if len(pts) < 2: f3.append(f"{e.id}: <2 points"); continue
        ss, ds_sh = shapes.get(e.src), shapes.get(e.dst)
        ds = (_point_to_shape_dist(pts[0][0], pts[0][1], ss) * u2p) if ss else 999.0
        dd = (_point_to_shape_dist(pts[-1][0], pts[-1][1], ds_sh) * u2p) if ds_sh else 999.0
        polys = [c for c in list(rg) if _ltag(c.tag) == "polygon"]
        hlines = [c for c in list(rg) if _ltag(c.tag) == "line" and c is not le]
        if len(polys) == 1 and ds_sh and ss:
            px, py = _parse_translate_xy(polys[0].attrib.get("transform", ""))
            pc = [(x + rx + px, y + ry + py) for x, y in _parse_polyline_points(polys[0].attrib.get("points", ""))]
            if pc:
                td, ts = _point_to_shape_dist(pc[0][0], pc[0][1], ds_sh) * u2p, _point_to_shape_dist(pc[0][0], pc[0][1], ss) * u2p
                if td > 6.5 and ts < td: f3.append(f"{e.id}: arrowhead tip sits on source '{e.src}' instead of target '{e.dst}' (reversed)")
                elif td <= 4.0 and dd <= 8.0: dd = td
        elif len(hlines) == 1 and ds_sh:
            hx, hy = _parse_translate_xy(hlines[0].attrib.get("transform", ""))
            db = _point_to_shape_dist((_parse_float(hlines[0].attrib.get("x1")) + _parse_float(hlines[0].attrib.get("x2"))) * 0.5 + rx + hx, (_parse_float(hlines[0].attrib.get("y1")) + _parse_float(hlines[0].attrib.get("y2"))) * 0.5 + ry + hy, ds_sh) * u2p
            if db <= 4.5 and dd <= 8.0: dd = db
        dg = (dom_port_gaps or {}).get(e.id)
        if isinstance(dg, dict):
            if dg.get("reversed_marker"): f3.append(f"{e.id}: arrowhead marker reversed on '{e.src}'")
            if dg.get("d_src_pt") is not None: ds = float(dg["d_src_pt"]) if (ss is None or ss.get("kind") == "rect") else min(ds, float(dg["d_src_pt"]))
            if dg.get("d_dst_pt") is not None: dd = float(dg["d_dst_pt"]) if (ds_sh is None or ds_sh.get("kind") == "rect") else min(dd, float(dg["d_dst_pt"]))
        if ds > 7.5: f3.append(f"{e.id}: start {pts[0]} is {ds:.1f}pt off '{e.src}'")
        if dd > 7.5: f3.append(f"{e.id}: end {pts[-1]} is {dd:.1f}pt off '{e.dst}'")
        inf = _infer_head_from_rel_group(rg, marker_kinds=mk, css_classes=css)
        if inf != e.op: f4.append(f"{e.id}: ledger expects '{e.op}', SVG draws '{inf}'")
        pe.append({"id": e.id, "src": e.src, "dst": e.dst, "expected_op": e.op, "drawn_op": inf, "d_src_pt": round(ds, 2), "d_dst_pt": round(dd, 2)})
    nn, eps = 0, 1.5 / max(1e-6, u2p)
    for n in ledger.nodes:
        if not n.group: continue
        nn += 1
        ns, gs = nsh.get(n.id), gsh.get(n.group)
        if not ns or not gs: f5.append(f"{n.id}: missing box or group '{n.group}'"); continue
        nx, ny, nw, nh = ns["bbox"]; gx, gy, gw, gh = gs["bbox"]
        if not (nx >= gx - eps and ny >= gy - eps and nx + nw <= gx + gw + eps and ny + nh <= gy + gh + eps):
            f5.append(f"{n.id} box not inside group '{n.group}'")
    checks = [
        {"id": "RL3", "target": "edges anchored on src/dst perimeter", "method": "svg_geometry_readback", "expected": "0 mismatches", "observed": f"{len(pe)}/{len(ledger.edges)} anchored" if not f3 else "; ".join(f3[:4]), "verdict": "pass" if not f3 else "fail"},
        {"id": "RL4", "target": "arrowheads match ledger operators", "method": "svg_geometry_readback", "expected": "0 mismatches", "observed": f"{len(pe)}/{len(ledger.edges)} matched" if not f4 else "; ".join(f4[:4]), "verdict": "pass" if not f4 else "fail"},
        {"id": "RL5", "target": "member nodes nested inside groups", "method": "svg_geometry_readback", "expected": "0 violations", "observed": f"{nn}/{nn} nested" if not f5 else "; ".join(f5[:4]), "verdict": "pass" if not f5 else "fail"},
    ]
    return {"nodes_found": len(nsh), "groups_found": len(gsh), "edges_found": len(rgs), "parsed_edges": pe, "checks": checks}


def _index_svg_elements(svg_path: Path) -> dict[str, dict[str, Any]]:
    out = {}
    for el in ET.parse(svg_path).getroot().iter():
        eid, tg = el.attrib.get("id"), _ltag(el.tag)
        if not eid or tg == "svg" or eid.startswith("layer-"): continue
        out[eid] = {"tag": tg, "text": " ".join("".join(el.itertext()).split()), "attrs": {k: v for k, v in el.attrib.items() if k in ("x", "y", "width", "height", "fill", "stroke", "style", "d", "points", "transform", "data-op")}}
    return out


def diff_svgs(svg_v1: Path, svg_v2: Path) -> dict[str, Any]:
    m1, m2 = _index_svg_elements(svg_v1), _index_svg_elements(svg_v2)
    i1, i2 = set(m1), set(m2)
    ch = [{"id": e, "before": m1[e], "after": m2[e]} for e in sorted(i1 & i2) if m1[e] != m2[e]]
    return {"added": sorted(i2 - i1), "removed": sorted(i1 - i2), "changed": ch, "unchanged_count": len(i1 & i2) - len(ch), "total_v1": len(i1), "total_v2": len(i2)}


def verify_svg_relations_and_legend(svg_path: Path, ledger: Optional[Ledger] = None, *, dom_port_gaps: Optional[dict[str, dict[str, Any]]] = None, target_width_mm: Optional[float] = None) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    if not svg_path.is_file() or svg_path.stat().st_size == 0: return checks
    try: root = ET.parse(svg_path).getroot()
    except Exception: return checks
    css = parse_svg_css_classes(root)
    mk = _parse_marker_kinds(root, css)
    if ledger is not None and (ledger.edges or any(n.group for n in ledger.nodes)):
        checks.extend(readback_generated_svg(svg_path, ledger, dom_port_gaps=dom_port_gaps, target_width_mm=target_width_mm).get("checks") or [])
    rgs = [el for el in root.iter() if _ltag(el.tag) == "g" and el.attrib.get("id", "").startswith("rel-")]
    if not rgs: return checks
    iss, dcls = [], set()
    for rg in rgs:
        rid, op, bas = rg.attrib.get("id", ""), rg.attrib.get("data-op", ""), rg.attrib.get("data-basis", "")
        le = next((c for c in list(rg) if _ltag(c.tag) in ("polyline", "path")), None)
        if le is None: le = next((c for c in list(rg) if _ltag(c.tag) == "line"), None)
        hd = _has_real_dash(_resolve_el_style(le, css).get("stroke-dasharray", "")) if le is not None else False
        ed = (bas == "hedged") or (op == "..>")
        if ed and not hd: iss.append(f"{rid}: hedged/proposed relation rendered solid instead of dashed")
        elif (not ed) and op in ("->", "-|", "=>", "--", "<->") and hd: iss.append(f"{rid}: solid {op} relation rendered dashed without hedged basis")
        inf = _infer_head_from_rel_group(rg, marker_kinds=mk, css_classes=css)
        if op and inf != op: iss.append(f"{rid}: visible head '{inf}' disagrees with data-op '{op}'")
        if op: dcls.add((op, hd))
    lg = next((el for el in root.iter() if el.attrib.get("id") == "legend-grammar"), None)
    if lg is None: iss.append("missing legend-grammar for drawn relation arrows")
    else:
        lcls, lhd = set(), False
        for ll in (c for c in lg.iter() if _ltag(c.tag) in ("line", "path") and c.attrib.get("id", "").startswith("legend-line-")):
            ld = _has_real_dash(_resolve_el_style(ll, css).get("stroke-dasharray", ""))
            lhd = lhd or ld
            if ll.attrib.get("data-op"): lcls.add((ll.attrib["data-op"], ld))
        for oc, dc in sorted(dcls):
            if lcls and (oc, dc) not in lcls: iss.append(f"drawn edge class ({oc}, {'dashed' if dc else 'solid'}) missing in legend")
            elif not lcls and dc and not lhd: iss.append("drawn dashed hedged edge has no dashed swatch in legend")
    checks.append({"id": "RL7", "target": "visible arrow geometry, dashedness, and legend encoding match relation meaning", "method": "live_disk_svg_relation_legend_audit", "expected": "all drawn edge styles consistent with data-op/data-basis and legend", "observed": f"{len(rgs)} drawn edge(s) match data-op/basis & legend ({len(dcls)} class(es))" if not iss else "; ".join(iss), "verdict": "pass" if not iss else "fail"})
    return checks


_SV1_STOP = set("THE AND FOR WITH FROM INTO NOT SCALE FIG PANEL LEGEND DATA ERROR MEAN CTRL CONTROL MODEL VALUE RATIO GROUP LEVEL RATE TIME TEMP STEP CYTOSOL CYTOPLASM NUCLEUS NUCLEAR MEMBRANE BILAYER RECEPTOR LIGAND CHANNEL EXTRACELLULAR INTRACELLULAR MITOCHONDRIA PLASMA MATRIX COMPLEX VESICLE STROMA LUMEN SURFACE INTERFACE CATALYST ELECTRODE ANODE CATHODE SUBSTRATE PRODUCT INTERMEDIATE PATHWAY SIGNAL SIGNALING ACTIVATION INHIBITION CONVERSION BINDING PROPOSED HEDGED DIRECT PERTURBATION SCHEMATIC WORKFLOW MECHANISM STRUCTURE PROMOTION REPRESSION ASSOCIATION NEXT INPUT OUTPUT PROCESS STAGE PHASE LAYER CORE SHELL BULK ACTIVE SITE SITES LOF GOF WT KO KD SD SEM STD AVG MAX MIN REF NA NS VS H2O CO2 O2 N2 NH3 CH4 ATP ADP AMP GTP GDP NAD NADH FAD FADH2 DNA RNA MRNA SIRNA SHRNA MIRNA ROS PBS RHE SHE NHE SCE EDTA DMSO BSA DAPI III IV VI VII VIII".split())
_SV1_CJK = ("示意图", "机制图", "流程图", "结构图", "非按比例", "未按比例", "不按比例", "图例", "细胞膜", "细胞质", "细胞核", "细胞外", "细胞内", "线粒体", "双分子层", "活性位点", "催化界面", "反应路径", "激活", "促进", "抑制", "阻遏", "结合", "转化", "下一步", "推测", "待验证", "扰动推断", "数据面板")


def _strip_commas_nums(s: str) -> str: return re.sub(r"(?<=\d),(?=\d{3}\b)", "", s or "")


def _parse_dec(s: str) -> Optional[Decimal]:
    try: return Decimal(s.replace("−", "-").strip())
    except (InvalidOperation, ValueError): return None


def _visible_svg_texts(root: ET.Element) -> list[tuple[ET.Element, str]]:
    pm, out = {c: p for p in root.iter() for c in p}, []
    for el in root.iter():
        if _ltag(el.tag) != "text": continue
        cur, skip = pm.get(el), False
        while cur is not None:
            if _ltag(cur.tag) in _DEFS_CONTAINERS: skip = True; break
            cur = pm.get(cur)
        if not skip:
            t = extract_svg_element_text(el)
            if t: out.append((el, t))
    return out


def extract_svg_structure_summary(svg_path: Path, *, ledger: Optional[Ledger] = None, base_svg_path: Optional[Path] = None, unit_map: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    root = ET.parse(svg_path).getroot()
    pm, vis = {c: p for p in root.iter() for c in p}, _visible_svg_texts(root)
    at, nt, cp, pl, dp, mc, hl, cap_cand, nids, gids, eids = [], [], [], [], [], 0, False, [], [], [], []
    for el in root.iter():
        eid, cls, lt = el.attrib.get("id", ""), el.attrib.get("class", ""), _ltag(el.tag)
        if eid == "legend-grammar" or "legend" in eid.lower(): hl = True
        if lt == "g":
            if el.attrib.get("data-kind") == "panel" and eid: dp.append(eid)
            elif eid.startswith("node-"): nids.append(eid[5:])
            elif eid.startswith("group-"): gids.append(eid[6:])
            elif eid.startswith("rel-"): eids.append(eid[4:])
        if eid.startswith("mark-") or "data-mark" in cls: mc += 1
    for el, txt in vis:
        eid, cls = el.attrib.get("id", ""), el.attrib.get("class", "")
        at.append(txt)
        is_tk = eid.startswith(("xtick-", "ytick-", "tick-")) or "tick" in cls.lower()
        if not is_tk: nt.append(txt)
        is_cp = "caption" in eid.lower() or "caption" in cls.lower()
        if is_cp: cp.append(txt)
        if eid.startswith(("panel-letter-", "letter-panel-")) or "panel-letter" in cls.lower(): pl.append(txt.strip())
        if not is_tk and not is_cp:
            cur, in_blk = el, False
            while cur is not None:
                if cur.attrib.get("id", "").startswith(("node-", "group-", "rel-", "panel-")): in_blk = True; break
                cur = pm.get(cur)
            if not in_blk: cap_cand.append(txt)
    cap = " ".join(cp).strip() or next((c for c in reversed(cap_cand) if "scale" in c.lower() or "比例" in c or len(c) >= 24), "")
    cap_set = set(cp) | ({cap} if cap else set())
    drawn_texts = [t for t in at if t not in cap_set]
    gc: list[str] = []
    if base_svg_path and base_svg_path.is_file():
        try: gc.extend(t for _, t in _visible_svg_texts(ET.parse(base_svg_path).getroot()))
        except Exception: pass
    if ledger is not None:
        gc.append(f"{ledger.figure.title} {ledger.caption_text()}")
        gc.extend(f"{g.id} {g.label}" for g in ledger.groups)
        gc.extend(f"{n.id} {n.label} {n.aka} {n.qty} {n.unit}" for n in ledger.nodes)
        gc.extend(f"{e.verb} {e.cond} {e.why}" for e in ledger.edges)
        gc.extend(f"{c.a} {c.b} {c.value}" for c in ledger.calcs)
        gc.extend(f"{p.title} {p.x} {p.y} {p.err} {p.unit} {(p.extra or {}).get('xlabel', '')} {(p.extra or {}).get('ylabel', '')}" for p in ledger.panels)
        gc.extend(f"{d.key} {d.value} {d.err} {d.unit} {d.legend}" for d in ledger.data)
    if unit_map: gc.extend(getattr(u, "text", str(u)) for u in unit_map.values())
    gr = _strip_commas_nums(" ".join(gc))
    gl = gr.lower()
    nre = r"(?<![A-Za-z0-9.\u0370-\u03ff)])([-−+]?\d+(?:\.\d+)?(?:[eE][-−+]?\d+)?)"
    gns = [dv for m in re.finditer(nre, gr) if (dv := _parse_dec(m.group(1))) is not None and dv.is_finite() and abs(dv.adjusted()) < 300]
    ung, seen = [], set()
    for txt in nt:
        cl = _strip_commas_nums(txt)
        for m in re.finditer(nre + r"(%?)", cl):
            rn, pct = m.group(1), m.group(2)
            dig = rn.lstrip("+-−")
            if not pct and "." not in dig and "e" not in dig.lower() and len(dig) < 2 and rn[0] not in "-−": continue
            dv = _parse_dec(rn)
            if dv is not None and dv.is_finite() and abs(dv.adjusted()) < 300 and not any(dv == gn for gn in gns) and (rn + pct) not in seen:
                seen.add(rn + pct); ung.append(f"num:{rn}{pct}")
        for m in re.finditer(r"\b([A-Za-z][A-Za-z0-9]{2,})\b", cl):
            tk = m.group(1)
            if tk.upper() in _SV1_STOP or tk.lower() in gl or tk in seen: continue
            if re.match(r"^[A-Z][a-z]+[A-Z0-9]\w*$", tk) or (re.search(r"[A-Za-z]", tk) and re.search(r"\d", tk)) or (tk.isupper() and len(tk) >= 3):
                seen.add(tk); ung.append(f"id:{tk}")
        for sg in re.findall(r"[\u4e00-\u9fff]{3,}", cl):
            if sg in gr or sg in _SV1_CJK or sg in seen: continue
            bgs = [sg[i:i + 2] for i in range(len(sg) - 1)]
            if sum(1 for bg in bgs if bg in gr or any(bg in st for st in _SV1_CJK)) * 2 >= len(bgs): continue
            seen.add(sg); ung.append(f"cjk:{sg[:12]}")
    sv1 = {"id": "SV1", "target": "no ungrounded numbers/entities", "method": "svg_text_vs_corpus", "expected": "0 ungrounded", "observed": f"{len(nt)} grounded" if not ung else f"ungrounded({len(ung)}): {', '.join(ung[:6])}", "verdict": "pass" if not ung else "fail"}
    return {"all_texts": at, "drawn_texts": drawn_texts, "node_ids": nids, "group_ids": gids, "edge_ids": eids, "caption_text": cap, "has_legend": hl, "panel_letters": pl, "data_panel_ids": dp, "rendered_marks": mc, "ungrounded": ung, "sv1_check": sv1}


def _norm_c14n(el: ET.Element, in_t: bool = False) -> None:
    el.tag = _ltag(el.tag)
    na = {(_ltag(k) if "}" in k else k): v for k, v in el.attrib.items()}
    el.attrib.clear(); el.attrib.update(na)
    ct = in_t or el.tag in ("text", "tspan", "textPath", "title", "desc")
    if not ct and el.text is not None and not el.text.strip(): el.text = None
    for ch in list(el):
        _norm_c14n(ch, ct)
        if not ct and ch.tail is not None and not ch.tail.strip(): ch.tail = None


def canonical_element_sha256(root: ET.Element, elem_id: str) -> Optional[str]:
    pm = {c: p for p in root.iter() for c in p}
    tgt = next((el for el in root.iter() if el.attrib.get("id") == elem_id), None)
    if tgt is None: return None
    anc, acls, cur = [], set(tgt.attrib.get("class", "").split()), pm.get(tgt)
    while cur is not None:
        ct = _ltag(cur.tag)
        if ct in _DEFS_CONTAINERS or ct.lower() in ("switch", "foreignobject"): return None
        av = tuple((k, cur.attrib[k].strip()) for k in ("transform", "display", "visibility", "opacity", "fill-opacity", "stroke-opacity", "clip-path", "mask", "filter", "class", "style") if cur.attrib.get(k, "").strip())
        if cur.attrib.get("class"): acls.update(cur.attrib["class"].split())
        if av: anc.append(av)
        cur = pm.get(cur)
    sty = ""
    stxt = re.sub(r"\s+", " ", " ".join(e.text or "" for e in root.iter() if _ltag(e.tag) == "style")).strip()
    if stxt and (f"#{elem_id}" in stxt or any(f".{c}" in stxt for c in acls)): sty = stxt
    cl = copy.deepcopy(tgt); cl.tail = None
    _norm_c14n(cl)
    pay = (repr(anc) + "\n" if anc else "") + (sty + "\n" if sty else "") + ET.canonicalize(ET.tostring(cl, encoding="unicode"), strip_text=False)
    return hashlib.sha256(pay.encode("utf-8")).hexdigest()


def extract_data_panel_hashes(svg_path: Path) -> dict[str, str]:
    if not svg_path.is_file(): return {}
    root = ET.parse(svg_path).getroot()
    return {el.attrib["id"]: h for el in root.iter() if _ltag(el.tag) == "g" and el.attrib.get("data-kind") == "panel" and el.attrib.get("id") and (h := canonical_element_sha256(root, el.attrib["id"]))}


def audit_protected_c14n_hashes(orig_svg: Path, new_svg: Path, protected_ids: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    hs, mis = {}, []
    if not protected_ids or not orig_svg.is_file() or not new_svg.is_file(): return hs, mis
    r0, r1 = ET.parse(orig_svg).getroot(), ET.parse(new_svg).getroot()
    for pid in dict.fromkeys(str(p).strip() for p in protected_ids if str(p).strip()):
        h0, h1 = canonical_element_sha256(r0, pid), canonical_element_sha256(r1, pid)
        if h0 is None: continue
        ok = (h1 is not None) and (h0 == h1)
        hs[pid] = {"before_sha256": h0, "after_sha256": h1 or "", "unchanged": ok}
        if not ok: mis.append(f"#{pid} ({'removed' if h1 is None else 'c14n_sha256_changed'})")
    return hs, mis


def verify_rendered_calc_decimal(ledger: Ledger, unit_map: dict[str, Any], tables: dict[str, Any], *, svg_text: Optional[str] = None) -> tuple[dict[str, Any], set[str]]:
    from .data import _resolve_calc_operand
    ver: set[str] = set()
    if not ledger.calcs:
        return ({"id": "DT6", "target": "derived calc arithmetic (Decimal)", "method": "decimal_audit", "expected": "n/a", "observed": "no calc entries", "verdict": "not_run", "reason": "no derived values"}, ver)
    vds: list[Decimal] = []
    if svg_text is not None:
        try: vc = _strip_commas_nums(" ".join(t for _, t in _visible_svg_texts(ET.fromstring(svg_text))))
        except Exception: vc = _strip_commas_nums(svg_text)
        vds = [dv for m in re.finditer(r"(?<![A-Za-z0-9.])[-−+]?\d+(?:\.\d+)?(?:[eE][-−+]?\d+)?", vc) if (dv := _parse_dec(m.group(0))) is not None and dv.is_finite() and abs(dv.adjusted()) < 300]
    iss, mvis, okn = [], [], 0
    for c in ledger.calcs:
        cit = " ".join(getattr(unit_map[s], "text", "") for s in c.sources if s in unit_map)
        af, ae = _resolve_calc_operand(c.a, tables, cit)
        bf, be = _resolve_calc_operand(c.b, tables, cit)
        if af is None or bf is None: iss.append(f"{c.id}: {ae or be}"); continue
        ad, bd, cl = _parse_dec(str(af)), _parse_dec(str(bf)), _parse_dec(str(c.value))
        if ad is None or bd is None or cl is None or not (ad.is_finite() and bd.is_finite() and cl.is_finite() and max(abs(ad.adjusted()), abs(bd.adjusted()), abs(cl.adjusted())) < 300):
            iss.append(f"{c.id}: non-finite operand/value"); continue
        try:
            if c.op in ("diff", "pp"): cp = ad - bd
            elif c.op in ("ratio", "fold", "pct_change", "pct_decrease"):
                if abs(bd) < Decimal("1e-12"): iss.append(f"{c.id}: div0"); continue
                cp = (ad / bd) if c.op in ("ratio", "fold") else ((((ad - bd) / bd) if c.op == "pct_change" else ((bd - ad) / bd)) * Decimal("100"))
            else: iss.append(f"{c.id}: unsupported op {c.op}"); continue
            ex = cl.as_tuple().exponent
            q = Decimal("10") ** (-max(0, -ex) if isinstance(ex, int) else 0)
            try: q_ok = (cp.quantize(q, rounding=ROUND_HALF_UP) == cl) or (cl == cl.to_integral_value() and cp.quantize(Decimal("1"), rounding=ROUND_HALF_UP) == cl)
            except (InvalidOperation, Overflow): q_ok = False
            ok_v = q_ok or abs(cp - cl) <= max(Decimal("1e-9"), Decimal("0.015") * abs(cp))
        except (InvalidOperation, Overflow):
            iss.append(f"{c.id}: arithmetic overflow"); continue
        if not ok_v: iss.append(f"{c.id}: claimed={cl} != computed={cp.normalize()}"); continue
        okn += 1; ver.add(f"{cl:f}")
        try: cf = float(cl); ver.update((f"{cf:g}", f"{cf:.2f}", f"{cf:.1f}"))
        except OverflowError: pass
        if svg_text is not None and not any(vd == cl or abs(vd - cl) <= max(Decimal("1e-9"), Decimal("0.015") * abs(cl)) for vd in vds): mvis.append(f"{c.id}={cl}")
    vd = "fail" if iss else ("warn" if mvis else "pass")
    obs = "; ".join(iss[:4]) if iss else (f"{okn}/{len(ledger.calcs)} verified; not in SVG: {', '.join(mvis[:4])}" if mvis else f"{okn}/{len(ledger.calcs)} verified" + (" in SVG" if svg_text is not None else ""))
    return ({"id": "DT6", "target": "derived calc arithmetic (Decimal)", "method": "decimal_svg_audit" if svg_text is not None else "decimal_audit", "expected": f"{len(ledger.calcs)}/{len(ledger.calcs)} verified", "observed": obs, "verdict": vd}, ver)

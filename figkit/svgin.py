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


_CSS_SIMPLE_CLASS_RE = re.compile(r"^\.([^\s.,#:>+~\[\\()\"']+)$")
_STYLE_PRESENTATION_KEYS = (
    "fill", "stroke", "stroke-width", "stroke-dasharray", "marker-end", "marker-start",
    "opacity", "fill-opacity", "stroke-opacity", "font-size", "font-weight", "font-family",
    "display", "visibility",
)
_DEFS_CONTAINERS = {
    "defs", "marker", "clipPath", "mask", "pattern", "symbol",
    "linearGradient", "radialGradient", "filter",
}


def _strip_css_at_rules(css_text: str, collect: Optional[list[str]] = None) -> str:
    """Strip top-level `@charset`/`@import` statements and nested `@media`/`@keyframes`/`@supports` blocks."""
    s, out, i, n = css_text, [], 0, len(css_text)
    while i < n:
        if s[i] in ("'", '"'):
            q, j = s[i], i + 1
            while j < n and s[j] != q: j += 2 if s[j] == "\\" else 1
            j = min(n, j + 1); out.append(s[i:j]); i = j; continue
        if s[i] == "@":
            j = i + 1
            while j < n and s[j] not in "{;":
                if s[j] in ("'", '"'):
                    q = s[j]; j += 1
                    while j < n and s[j] != q: j += 2 if s[j] == "\\" else 1
                j += 1
            if j < n and s[j] == ";":
                if collect is not None: collect.append(s[i:j+1].strip())
                i = j + 1; continue
            if j < n and s[j] == "{":
                depth, j = 1, j + 1
                while j < n and depth > 0:
                    if s[j] in ("'", '"'):
                        q = s[j]; j += 1
                        while j < n and s[j] != q: j += 2 if s[j] == "\\" else 1
                    elif s[j] == "{": depth += 1
                    elif s[j] == "}": depth -= 1
                    j += 1
                if collect is not None: collect.append(s[i:j].strip())
                i = j; continue
        out.append(s[i]); i += 1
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


def _tspan_line_kind(el: ET.Element, prev_y: Optional[float] = None, font_sz: float = 10.0) -> tuple[str, Optional[float]]:
    """Classify `<tspan>` as `'line'` (explicit new line), `'script'` (inline sub/sup), `'inline'` (inline span), or `'bare'`."""
    l_attrs = {ak.split("}", 1)[-1].lower(): av for ak, av in el.attrib.items()}
    cur_y = _parse_float(l_attrs["y"]) if "y" in l_attrs else None
    if l_attrs.get("role", "").lower() == "line":
        return "line", cur_y if cur_y is not None else prev_y
    if "y" in l_attrs and cur_y is not None:
        # P1-1: Illustrator/PDF-to-SVG kerning runs share identical y; only treat as new line when y advances!
        if prev_y is not None and abs(cur_y - prev_y) <= max(1.0, 0.35 * font_sz):
            return "inline", cur_y
        return "line", cur_y
    if "x" in l_attrs:
        # x-only <tspan> with no y/dy inside same baseline is kerning if prev_y exists and no role=line
        if prev_y is not None and "dy" not in l_attrs:
            return "inline", prev_y
        return "line", prev_y
    st = _parse_style(el.attrib.get("style", ""))
    if "baseline-shift" in st or "baseline-shift" in l_attrs:
        return "script", prev_y
    dy_raw = (l_attrs.get("dy") or "").strip()
    if dy_raw:
        m = re.match(r"^([-+]?[0-9]*\.?[0-9]+)(em|ex|px|pt|%)?$", dy_raw, flags=re.I)
        if m:
            v = abs(float(m.group(1)))
            u = (m.group(2) or "").lower()
            is_small = (v < 0.75) if u in ("em", "ex") else ((v < 75.0) if u == "%" else (v < 5.0))
            return ("script" if is_small else "line"), prev_y
    if any(k in _INLINE_STYLE_ATTRS for k in l_attrs):
        return "inline", prev_y
    return "bare", prev_y


_NON_TEXT_CHILD_TAGS = {"title", "desc", "metadata", "script", "style"}


def extract_svg_element_text(el: ET.Element) -> str:
    """Extract visible text inserting spaces between multiline `<tspan>` siblings while preserving inline kerning & sub/sup."""
    parts: list[str] = []
    fs_base = _parse_float(_parse_style(el.attrib.get("style", "")).get("font-size") or el.attrib.get("font-size"), 10.0)
    init_y = _parse_float(el.attrib["y"]) if "y" in el.attrib else None

    def _walk(node: ET.Element, py_ref: Optional[float]) -> Optional[float]:
        if node.text:
            parts.append(node.text)
        prev_kind = ""
        cur_py = py_ref
        for ch in list(node):
            ctag = _ltag(ch.tag)
            if ctag.lower() in _NON_TEXT_CHILD_TAGS:
                if ch.tail:
                    parts.append(ch.tail)
                    if ch.tail.strip():
                        prev_kind = "text"
                continue
            if ctag == "tspan":
                cur_kind, nxt_py = _tspan_line_kind(ch, prev_y=cur_py, font_sz=fs_base)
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
                cur_py = _walk(ch, nxt_py)
                prev_kind = cur_kind
            else:
                cur_py = _walk(ch, cur_py)
                prev_kind = ""
            if ch.tail:
                parts.append(ch.tail)
                if ch.tail.strip():
                    prev_kind = "text"
        return cur_py

    _walk(el, init_y)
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
            elif cmd in ("L", "T"):
                cx, cy = _next_num(), _next_num()
                pts.append((cx, cy))
            elif cmd in ("l", "t"):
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
        # P2-1: Skip inactive <switch> branches (e.g. non-English Wikimedia translations)
        cur_sw = el
        in_inactive_sw = False
        while cur_sw is not None:
            p_sw = parent_map.get(cur_sw)
            if p_sw is not None and _ltag(p_sw.tag) == "switch":
                kids_sw = [c for c in list(p_sw) if _ltag(c.tag) not in _DEFS_CONTAINERS]
                act_sw = next((c for c in kids_sw if not c.attrib.get("requiredExtensions") and (not c.attrib.get("systemLanguage", "").strip() or any(t.strip().lower().split("-")[0] == "en" for t in c.attrib.get("systemLanguage", "").split(",")))), kids_sw[0] if kids_sw else None)
                if act_sw is not None and cur_sw is not act_sw:
                    in_inactive_sw = True
                    break
            cur_sw = p_sw
        if in_inactive_sw:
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
            # P1-1: Apply ancestor matrix()/translate() transforms so positioned <text> doesn't report @(0, 0)
            tx_acc, ty_acc = x, y
            cur_tf: Optional[ET.Element] = el
            tchain: list[str] = []
            while cur_tf is not None:
                tfs = cur_tf.attrib.get("transform", "")
                if tfs: tchain.append(tfs)
                cur_tf = parent_map.get(cur_tf)
            for tfs in tchain:
                for tk, tbd in reversed(re.findall(r"(matrix|translate|scale|rotate)\s*\(([^)]*)\)", tfs, re.I)):
                    vs = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", tbd)]
                    tkl = tk.lower()
                    if tkl == "matrix" and len(vs) >= 6:
                        tx_acc, ty_acc = vs[0]*tx_acc + vs[2]*ty_acc + vs[4], vs[1]*tx_acc + vs[3]*ty_acc + vs[5]
                    elif tkl == "translate" and vs:
                        tx_acc, ty_acc = tx_acc + vs[0], ty_acc + (vs[1] if len(vs) > 1 else 0.0)
                    elif tkl == "scale" and vs:
                        tx_acc, ty_acc = tx_acc * vs[0], ty_acc * (vs[1] if len(vs) > 1 else vs[0])
                    elif tkl == "rotate" and vs:
                        rad = math.radians(vs[0]); cx_r, cy_r = (vs[1], vs[2]) if len(vs) >= 3 else (0.0, 0.0)
                        dx_r, dy_r = tx_acc - cx_r, ty_acc - cy_r
                        tx_acc, ty_acc = cx_r + dx_r*math.cos(rad) - dy_r*math.sin(rad), cy_r + dx_r*math.sin(rad) + dy_r*math.cos(rad)
            fill = resolved.get("fill", "")
            texts.append({
                "id": eid, "text": txt, "x": round(tx_acc, 2), "y": round(ty_acc, 2),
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

    n_paths = sum(1 for el in root.iter() if _ltag(el.tag) == "path" and not _in_defs(el))
    return {
        "file": str(svg_path),
        "width": root.attrib.get("width", ""),
        "height": root.attrib.get("height", ""),
        "viewBox": root.attrib.get("viewBox", ""),
        "is_raster_only": (len(images) > 0 and len(texts) == 0),
        "counts": {
            "ids": len(all_ids),
            "texts": len(texts),
            "groups": len(groups),
            "connectors": len(connectors),
            "shapes": len(shapes),
            "markers": len(markers),
            "images": len(images),
            "paths": n_paths,
            "outlined_text": bool(len(texts) == 0 and len(images) == 0 and n_paths > 10),
        },
        "groups": groups,
        "texts": texts,
        "connectors": connectors,
        "shapes": shapes,
        "markers": markers,
    }


def format_svg_inventory(inv: dict[str, Any], limit: int = 24) -> str:
    c = inv["counts"]
    lines = [
        f"SVG: {Path(inv['file']).name} ({inv['width']}x{inv['height']} vb={inv['viewBox'] or 'none'})",
        f"Counts: ids={c['ids']} texts={c['texts']} groups={c['groups']} connectors={c['connectors']} shapes={c['shapes']} markers={c.get('markers', 0)} images={c['images']} raster_only={inv['is_raster_only']}",
    ]
    markers = inv.get("markers") or []
    if markers:
        m_ids = ", ".join(m["id"] for m in markers[:12])
        more = f", ... (+{len(markers) - 12})" if len(markers) > 12 else ""
        lines.append(f"Markers ({len(markers)}): {m_ids}{more}")
    css_c: dict[str, dict[str, str]] = {}
    if Path(inv["file"]).is_file():
        try: css_c = parse_svg_css_classes(ET.parse(Path(inv["file"])).getroot())
        except Exception: css_c = {}
    if css_c:
        c_s = ", ".join(f".{k}" for k in list(css_c.keys())[:10])
        more = f", ... (+{len(css_c) - 10})" if len(css_c) > 10 else ""
        lines.append(f"CSS classes ({len(css_c)}): {c_s}{more}")
    groups = inv.get("groups") or []
    if groups:
        g_ids = ", ".join(g["id"] for g in groups[:10])
        more = f", ... (+{len(groups) - 10})" if len(groups) > 10 else ""
        lines.append(f"Groups ({len(groups)}): {g_ids}{more}")
    named_texts = [t for t in (inv.get("texts") or []) if t.get("id")]
    anon_texts = [t for t in (inv.get("texts") or []) if not t.get("id")]
    ordered_texts = named_texts + anon_texts
    t_cap = min(limit, 14)
    lines.append("Texts (sample id | text | pos | fill):")
    for t in ordered_texts[:t_cap]:
        tid = f"#{t['id']}" if t.get("id") else "(anon)"
        lines.append(f"  {tid}: \"{t['text'][:55]}\" @({t['x']},{t['y']}) fill={t['fill'] or 'inherit'}")
    if len(ordered_texts) > t_cap:
        lines.append(f"  ... ({len(ordered_texts) - t_cap} more texts in svg_inventory.json)")
    named_conns = [cn for cn in (inv.get("connectors") or []) if cn.get("id")]
    if named_conns:
        lines.append("Connectors (sample):")
        for cn in named_conns[:6]:
            mk = cn.get("marker_end") or cn.get("marker_start") or "none"
            lines.append(
                f"  #{cn['id']} ({cn['tag']}): ({cn['start'][0]},{cn['start'][1]})->({cn['end'][0]},{cn['end'][1]}) "
                f"stroke={cn.get('stroke') or 'inherit'} marker={mk}"
            )
    shapes = inv.get("shapes") or []
    if shapes:
        lines.append("Shapes (sample):")
        for sh in shapes[:6]:
            dv = f" val={sh['data-value']}" if "data-value" in sh else ""
            lines.append(
                f"  #{sh['id']} ({sh['tag']}): @({sh['x']},{sh['y']}) {sh['w']}x{sh['h']} fill={sh.get('fill') or 'inherit'}{dv}"
            )
    return "\n".join(lines[:36])


# ---------------------------------------------------------------------------
# 2. Geometry-based Read-back Safeguard for generated SVGs (DF8, RL3-RL5)
# ---------------------------------------------------------------------------

def _point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    vx, vy = x2 - x1, y2 - y1; l2 = vx * vx + vy * vy
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2)) if l2 > 1e-9 else 0.0
    return math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))

def _point_to_shape_perimeter_dist(px: float, py: float, geom: Optional[dict[str, Any]], box: tuple[float, float, float, float]) -> float:
    rx, ry, rw, rh = box
    kind = geom.get("kind") if geom else "rect"
    if kind == "rounded_rect":
        r = min(float(geom.get("rx", 0.0) or 0.0), rw * 0.5, rh * 0.5)
        if r <= 1.0: return _point_to_rect_perimeter_dist(px, py, rx, ry, rw, rh)
        x2, y2 = rx + rw, ry + rh
        best = min(_point_to_segment_dist(px, py, rx+r, ry, x2-r, ry), _point_to_segment_dist(px, py, rx+r, y2, x2-r, y2), _point_to_segment_dist(px, py, rx, ry+r, rx, y2-r), _point_to_segment_dist(px, py, x2, ry+r, x2, y2-r))
        for cx, cy, a0, a1 in ((rx+r, ry+r, math.pi, 1.5*math.pi), (x2-r, ry+r, 1.5*math.pi, 2.0*math.pi), (x2-r, y2-r, 0.0, 0.5*math.pi), (rx+r, y2-r, 0.5*math.pi, math.pi)):
            ang = math.atan2(py - cy, px - cx); ang += 2.0*math.pi if ang < 0.0 else 0.0
            for a in (max(a0, min(a1, ang)), a0, a1): best = min(best, math.hypot(px-(cx+r*math.cos(a)), py-(cy+r*math.sin(a))))
        return best
    if kind == "ellipse":
        cx, cy = float(geom.get("cx", rx+rw*0.5)), float(geom.get("cy", ry+rh*0.5))
        erx, ery = max(1e-3, float(geom.get("rx", rw*0.5))), max(1e-3, float(geom.get("ry", rh*0.5)))
        ep = [(cx+erx*math.cos(2.0*math.pi*k/64.0), cy+ery*math.sin(2.0*math.pi*k/64.0)) for k in range(64)]
        return min(_point_to_segment_dist(px, py, a[0], a[1], b[0], b[1]) for a, b in zip(ep, ep[1:]+ep[:1]))
    if kind == "polygon" and len(pts := (geom.get("pts") or [])) >= 3:
        return min(_point_to_segment_dist(px, py, float(a[0]), float(a[1]), float(b[0]), float(b[1])) for a, b in zip(pts, pts[1:]+pts[:1]))
    return _point_to_rect_perimeter_dist(px, py, rx, ry, rw, rh)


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
        # Distinguish conversion (=>, steel/blue) vs activation (->, teal/green)
        if path_stroke in ("#1D4ED8", "#2563EB", "#265999"):
            return "=>"
        return "->"
    return "unknown"


def readback_generated_svg(svg_path: Path, ledger: Ledger) -> dict[str, Any]:
    """Parse finished SVG back into nodes, groups, typed directed edges & nesting, then verify against ledger (RL3-RL5)."""
    tree = ET.parse(svg_path)
    root = tree.getroot()

    # Read group outer rects & node box rects strictly from SVG XML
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
                        group_rects[gid] = (
                            _parse_float(ch.attrib.get("x")),
                            _parse_float(ch.attrib.get("y")),
                            w,
                            h,
                        )
                        break
        elif eid.startswith("node-"):
            nid = eid[5:]; cands = []
            for ch in list(el):
                if ch.attrib.get("id", "").startswith(("accent-", "ptm-")): continue
                ct = _ltag(ch.tag)
                if ct == "rect":
                    x, y, w, h = _parse_float(ch.attrib.get("x")), _parse_float(ch.attrib.get("y")), _parse_float(ch.attrib.get("width")), _parse_float(ch.attrib.get("height"))
                    if w > 0 and h > 0: rr = _parse_float(ch.attrib.get("rx")); cands.append((w*h, (x, y, w, h), {"kind": "rounded_rect", "rx": rr} if rr >= 4.0 else {"kind": "rect"}))
                elif ct == "ellipse":
                    cx, cy, ex, ey = _parse_float(ch.attrib.get("cx")), _parse_float(ch.attrib.get("cy")), _parse_float(ch.attrib.get("rx")), _parse_float(ch.attrib.get("ry"))
                    if ex > 0 and ey > 0: cands.append((4.0*ex*ey, (cx-ex, cy-ey, 2.0*ex, 2.0*ey), {"kind": "ellipse", "cx": cx, "cy": cy, "rx": ex, "ry": ey}))
                elif ct == "polygon" and len(ppts := _parse_polyline_points(ch.attrib.get("points", ""))) >= 3:
                    xs, ys = [p[0] for p in ppts], [p[1] for p in ppts]; w, h = max(xs)-min(xs), max(ys)-min(ys)
                    if w > 0 and h > 0: cands.append((w*h, (min(xs), min(ys), w, h), {"kind": "polygon", "pts": ppts}))
            if cands: _, node_rects[nid], shape_geoms[nid] = max(cands, key=lambda t: t[0])
            node_texts[nid] = " ".join("".join(ch.itertext()).strip() for ch in list(el) if _ltag(ch.tag) == "text").strip()
        elif eid.startswith("rel-"):
            rid = eid[len("rel-") :]
            rel_groups[rid] = el

    all_boxes = {**group_rects, **node_rects}
    rl3_fails: list[str] = []
    rl4_fails: list[str] = []
    rl5_fails: list[str] = []
    parsed_edges: list[dict[str, Any]] = []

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
        src_box = all_boxes.get(edge.src)
        dst_box = all_boxes.get(edge.dst)
        src_geom = shape_geoms.get(edge.src)
        dst_geom = shape_geoms.get(edge.dst)
        # Account for explicit head trim (polyline shortened by <=5.5pt so arrow tip sits flush on perimeter)
        d_src = _point_to_shape_perimeter_dist(start_pt[0], start_pt[1], src_geom, src_box) if src_box else 999.0
        d_dst = _point_to_shape_perimeter_dist(end_pt[0], end_pt[1], dst_geom, dst_box) if dst_box else 999.0

        # Check explicit head geometry anchor against dst_box when present
        polys = [ch for ch in list(rg) if _ltag(ch.tag) == "polygon"]
        head_lines = [ch for ch in list(rg) if _ltag(ch.tag) == "line"]
        if len(polys) == 1 and dst_box and src_box:
            pcoords = _parse_polyline_points(polys[0].attrib.get("points", ""))
            if pcoords:
                tip = pcoords[0]
                tip_to_dst = _point_to_shape_perimeter_dist(tip[0], tip[1], dst_geom, dst_box)
                tip_to_src = _point_to_shape_perimeter_dist(tip[0], tip[1], src_geom, src_box)
                if tip_to_dst > 6.5 and tip_to_src < tip_to_dst:
                    rl3_fails.append(f"{edge.id}: arrowhead tip sits on source '{edge.src}' instead of target '{edge.dst}' (reversed)")
                elif tip_to_dst <= 4.0 and d_dst <= 8.0:
                    d_dst = tip_to_dst
        elif len(head_lines) == 1 and dst_box:
            mx = (_parse_float(head_lines[0].attrib.get("x1")) + _parse_float(head_lines[0].attrib.get("x2"))) * 0.5
            my = (_parse_float(head_lines[0].attrib.get("y1")) + _parse_float(head_lines[0].attrib.get("y2"))) * 0.5
            d_bar = _point_to_shape_perimeter_dist(mx, my, dst_geom, dst_box)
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
    n_nested = 0
    for n in ledger.nodes:
        if not n.group:
            continue
        n_nested += 1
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

    checks = [
        {
            "id": "RL3", "target": "every drawn edge starts on source and ends on target perimeter",
            "method": "svg_geometry_readback", "expected": "0 endpoint/direction mismatches",
            "observed": (
                f"{len(parsed_edges)}/{len(ledger.edges)} edges anchored on src/dst perimeter"
                if not rl3_fails
                else "; ".join(rl3_fails[:4])
            ),
            "verdict": "pass" if not rl3_fails else "fail",
        },
        {
            "id": "RL4", "target": "every drawn arrowhead geometry matches ledger operator",
            "method": "svg_geometry_readback", "expected": "0 head-type mismatches",
            "observed": (
                f"{len(parsed_edges)}/{len(ledger.edges)} arrowheads match ledger operators"
                if not rl4_fails
                else "; ".join(rl4_fails[:4])
            ),
            "verdict": "pass" if not rl4_fails else "fail",
        },
        {
            "id": "RL5", "target": "every member node geometrically nested inside its `in=` group box",
            "method": "svg_geometry_readback", "expected": "0 nesting violations",
            "observed": (
                f"{n_nested}/{n_nested} member nodes nested inside groups"
                if not rl5_fails
                else "; ".join(rl5_fails[:4])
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

def canonical_subtree_sha256(el: ET.Element, anc_ctx: str = "") -> str:
    import hashlib
    raw = ET.tostring(el, encoding="unicode")
    try: raw = ET.canonicalize(raw, strip_text=False)
    except Exception: pass
    return hashlib.sha256(f"{anc_ctx}\n{raw}".encode("utf-8")).hexdigest()

def audit_protected_c14n(orig_svg: Any, patched_svg: Any, protected_ids: list[str]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    hs: dict[str, dict[str, Any]] = {}
    mk = lambda v, o: {"id": "VE2b", "target": "protected subtrees c14n SHA-256 unchanged", "method": "stdlib_c14n_sha256", "expected": "0 altered", "observed": o, "verdict": v}
    if not protected_ids: return mk("pass", "0 protected IDs"), hs
    _NA = ("transform", "opacity", "clip-path", "display", "visibility", "mask", "filter", "class")
    _INH = ("fill", "stroke", "fill-opacity", "stroke-opacity", "stroke-width", "stroke-dasharray", "font-size", "font-weight", "font-family", "text-anchor", "color", "marker-start", "marker-end")
    _RND = {"rect", "circle", "ellipse", "polygon", "polyline", "line", "path", "text"}
    def _mp(src: Any) -> dict[str, tuple[ET.Element, str]]:
        rt = ET.parse(src).getroot() if isinstance(src, Path) else ET.fromstring(str(src))
        pm, css = {c: pr for pr in rt.iter() for c in pr}, parse_svg_css_classes(rt)
        rules, at_blobs = [], []
        for s in rt.iter():
            if _ltag(s.tag) != "style": continue
            rc = re.sub(r"/\*.*?\*/", "", "".join(s.itertext()), flags=re.S).strip()
            if not rc: continue
            for rm in re.finditer(r"([^{}]+)\{([^{}]*)\}", _strip_css_at_rules(rc, at_blobs), flags=re.S):
                bd = ";".join(f"{k}:{v}" for k, v in sorted(_parse_style(rm.group(2)).items()))
                if bd: rules.extend((x.strip(), bd) for x in rm.group(1).split(",") if x.strip())
        def _sel_applies(sel: str, cls_s: set[str], id_s: set[str], tg_s: set[str]) -> bool:
            if any(ch in sel for ch in "*[:+~\\|"): return True
            cl, ids = set(re.findall(r"\.([^\s.,#:>+~\[\\()\"']+)", sel)), set(re.findall(r"#([^\s.,#:>+~\[\\()\"']+)", sel))
            if (cl and not (cl & cls_s)) or (ids and not (ids & id_s)): return False
            if cl or ids: return True
            tgs = {t.lower() for t in re.findall(r"\b([A-Za-z][\w-]*)\b", re.sub(r"[.#][^\s.,#:>+~\[\\()\"']+", "", sel))}
            return not tgs or bool(tgs & tg_s)
        out: dict[str, tuple[ET.Element, str]] = {}
        for el in rt.iter():
            eid = el.attrib.get("id", "")
            if not eid or eid in out: continue
            own_s = _resolve_el_style(el, css)
            leaves = [d for d in el.iter() if _ltag(d.tag) in _RND] if _ltag(el.tag) == "g" else [el]
            ow = set(own_s) | {k.lower() for k in el.attrib}
            if _ltag(el.tag) == "g" and leaves:
                ow |= {k for k in _INH if all(k in _resolve_el_style(d, css) or k in {a.lower() for a in d.attrib} for d in leaves)}
            ap, rel_nodes, cur = [], list(el.iter()), pm.get(el)
            while cur is not None:
                rel_nodes.append(cur)
                ps = [f"{k}={cur.attrib[k]}" for k in _NA if k in cur.attrib]
                cs = _resolve_el_style(cur, css)
                ea = ";".join(f"{k}:{v}" for k, v in sorted(cs.items()) if k in _NA or (k in _INH and k not in ow))
                if ea: ps.append("st=" + ea)
                if ps: ap.append(";".join(ps))
                cur = pm.get(cur)
            cls_s = {c for nd in rel_nodes for c in (nd.attrib.get("class") or "").split() if c}
            id_s = {nd.attrib["id"] for nd in rel_nodes if nd.attrib.get("id")}
            tg_s = {_ltag(nd.tag).lower() for nd in rel_nodes}
            rel_css = "|".join(f"{st}{{{bd}}}" for st, bd in rules if _sel_applies(st, cls_s, id_s, tg_s))
            sb = "|".join([rel_css] + at_blobs) if at_blobs else rel_css
            out[eid] = (el, "|".join(ap) + "||" + sb)
        return out
    try: mo, mp = _mp(orig_svg), _mp(patched_svg)
    except Exception as exc: return mk("fail", f"parse error: {exc}"), hs
    bad = []
    for pid in sorted(dict.fromkeys(protected_ids)):
        if pid not in mo: continue
        ho, hp = canonical_subtree_sha256(*mo[pid]), (canonical_subtree_sha256(*mp[pid]) if pid in mp else "")
        ok = bool(hp and ho == hp); hs[pid] = {"before_sha256": ho[:16], "after_sha256": hp[:16], "unchanged": ok}
        if not ok: bad.append(pid)
    return mk("fail" if bad else "pass", f"c14n altered={bad}" if bad else f"{len(hs)}/{len(hs)} c14n identical"), hs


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

    if ledger is not None and ledger.edges:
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
            f"{len(rel_groups)} drawn edge(s) match data-op/basis & legend ({len(drawn_classes)} class(es))"
            if not rl7_issues
            else "; ".join(rl7_issues)
        ),
        "verdict": "pass" if not rl7_issues else "fail",
    })
    return checks

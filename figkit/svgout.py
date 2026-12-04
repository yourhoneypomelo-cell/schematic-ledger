"""Deterministic layered SVG writer for figkit (W1, AC3, P2, P3, D3/jgwy explicit geometry).

Guarantees:
- Byte-identical SVG output across runs (no timestamps, fixed formatting, stable order).
- Explicit layers: background, groups, nodes, edges, panels, annotations.
- Group borders drawn ON TOP of header fills so all four rounded corners stay crisp (P3).
- Real typographic subscripts & superscripts for chemical formulas, physical symbols,
  unit exponents, and explicit `_{...}`/`^{...}` markup while preserving verbatim itertext (P2).
- One live `<text>` element per label (multi-line via `<tspan>`).
- Unique element IDs across the document.
- One `<g id="rel-...">` group per relation holding line, explicit head geometry, and label.
- Zero `<marker>` definitions and zero `<image>` raster elements.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from .layout import FigureLayout, LegendItem, PlacedEdge, PlacedGroup, PlacedNode, PlacedPanel

# Valid IUPAC element symbols (two-letter first so greedy matching prefers e.g. Sn, Ti, Pb over S, T, P)
_ELEMENTS_2 = (
    "He|Li|Be|Ne|Na|Mg|Al|Si|Cl|Ar|Ca|Sc|Ti|Cr|Mn|Fe|Co|Ni|Cu|Zn|Ga|Ge|As|Se|Br|Kr|"
    "Rb|Sr|Zr|Nb|Mo|Tc|Ru|Rh|Pd|Ag|Cd|In|Sn|Sb|Te|Xe|Cs|Ba|La|Ce|Pr|Nd|Pm|Sm|Eu|Gd|"
    "Tb|Dy|Ho|Er|Tm|Yb|Lu|Hf|Ta|Re|Os|Ir|Pt|Au|Hg|Tl|Pb|Bi|Po|At|Rn|Fr|Ra|Ac|Th|Pa|Np|Pu"
)
_ELEMENTS_1 = "H|B|C|N|O|F|P|S|K|V|Y|I|W|U"
_CHEM_UNIT_RE = re.compile(rf"(?:{_ELEMENTS_2}|{_ELEMENTS_1})(\d{{1,2}}|x)?")

# Common unambiguous 1-digit-group inorganic/organic formulas (excludes gene acronyms like CDH1, PHF2, STAT3)
_KNOWN_CHEM_FORMULAS = {
    "H2", "O2", "N2", "F2", "Cl2", "Br2", "I2",
    "CO2", "H2O", "NH3", "CH4", "NO2", "SO2", "SO3", "NO3", "PO4",
    "SnO2", "TiO2", "SiO2", "ZnO2", "ZrO2", "MnO2", "RuO2", "IrO2",
    "PbI2", "PbI3", "MAPbI3", "FAPbI3", "CsPbI3", "CsPbBr3",
    "Cu2O", "Ag2O", "MoS2", "WS2", "MoSe2", "WSe2", "Cu2S", "FeS2",
    "CaCO3", "NaHCO3", "KHCO3", "Na2CO3", "K2CO3", "Na2SO4", "H2SO4", "HNO3", "H3PO4",
    "CHx", "CH2", "CH3", "NH2", "NH4", "OH2",
}

_UNIT_EXP_RE = re.compile(
    r"^(cm|mm|nm|μm|um|m|s|min|h|L|mL|mol|mmol|K|g|mg|kg)((?:[-−]?\d+))$"
)
_EXPLICIT_SCRIPT_RE = re.compile(r"([_^])\{([^}]+)\}")


def _f(v: float) -> str:
    if abs(v) < 0.005:
        v = 0.0
    return f"{v:.2f}"


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def _font_stack(primary: str) -> str:
    p = (primary or "Arial").strip()
    if p.lower() in ("arial", "helvetica", "liberation sans", "dejavu sans", "sans-serif"):
        return "Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif"
    return f"{p}, Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif"


def _is_chemical_formula_part(part: str) -> bool:
    """Return True only when `part` is a real chemical formula, never a gene/protein ID."""
    if not part or len(part) < 2:
        return False
    # Strip optional leading/trailing adsorption asterisk (*CHx, COH*)
    core = part.strip("*")
    if not core:
        return False
    # Reject all-caps 3+ letter acronyms with trailing digits (CDH1, PHF2, STAT3, PI3K, DUSP3, AMPK, LUAD)
    if re.match(r"^[A-Z]{3,}\d+[A-Z]?$", core):
        return False
    # Reject site codes like S655, T172, K9
    if re.match(r"^[A-Z]\d{2,}$", core):
        return False

    # Check exact coverage by IUPAC element+count tokens
    pos = 0
    elem_count = 0
    sub_count = 0
    while pos < len(core):
        m = _CHEM_UNIT_RE.match(core, pos)
        if not m or m.end() == pos:
            return False
        elem_count += 1
        if m.group(1):
            # Reject numbers > 20 as chemical stoichiometry in short labels (e.g., 30Ag)
            if m.group(1).isdigit() and int(m.group(1)) > 20:
                return False
            sub_count += 1
        pos = m.end()

    if sub_count == 0:
        return False
    # Multi-stoichiometry formulas (CH3NH3PbI3, Ti3C2, C2H4, H2O2, Fe2O3, Al2O3, H2SO4)
    if sub_count >= 2:
        return True
    # Single-stoichiometry formulas must be in the curated chemical whitelist
    return core in _KNOWN_CHEM_FORMULAS


def _split_chemical_part(part: str) -> list[tuple[str, str]]:
    """Split a verified chemical formula (with optional * adsorption site) into styled runs."""
    runs: list[tuple[str, str]] = []
    if part.startswith("*"):
        runs.append(("*", "sup"))
        part = part[1:]
    trailing_star = part.endswith("*")
    if trailing_star:
        part = part[:-1]

    pos = 0
    while pos < len(part):
        m = _CHEM_UNIT_RE.match(part, pos)
        if not m:
            runs.append((part[pos:], ""))
            break
        full = m.group(0)
        sub = m.group(1) or ""
        elem = full[: len(full) - len(sub)] if sub else full
        if elem:
            runs.append((elem, ""))
        if sub:
            runs.append((sub, "sub"))
        pos = m.end()

    if trailing_star:
        runs.append(("*", "sup"))
    return runs


def _tokenize_sci_scripts(text: str) -> list[tuple[str, str]]:
    """Split a line of text into (substring, script) runs ('', 'sub', or 'sup').

    Preserves all characters verbatim for plain-text inputs (so itertext() equals the
    original label) while rendering chemical formulas, physical symbols (Eg), unit
    exponents (cm-2, min-1), adsorption stars (COH*, *CHx), carrier charges (e-, h+),
    and explicit `_{...}`/`^{...}` markup as real typographic sub/superscripts.
    """
    if not text:
        return [("", "")]

    # 1. Handle explicit _{...} / ^{...} segments first
    if "_{" in text or "^{" in text:
        out: list[tuple[str, str]] = []
        last = 0
        for m in _EXPLICIT_SCRIPT_RE.finditer(text):
            if m.start() > last:
                out.extend(_tokenize_plain_sci(text[last : m.start()]))
            out.append((m.group(2), "sub" if m.group(1) == "_" else "sup"))
            last = m.end()
        if last < len(text):
            out.extend(_tokenize_plain_sci(text[last:]))
        return _merge_runs(out)

    return _merge_runs(_tokenize_plain_sci(text))


def _tokenize_plain_sci(text: str) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    # Split preserving exact whitespace so joining runs recovers `text` identically
    for chunk in re.split(r"(\s+)", text):
        if not chunk:
            continue
        if chunk.isspace():
            runs.append((chunk, ""))
            continue

        # Strip outer punctuation while preserving it verbatim
        m_wrap = re.match(r"^([(\[{]*)(.*?)([)\]},;:.]*)$", chunk)
        assert m_wrap is not None
        lead, body, trail = m_wrap.group(1), m_wrap.group(2), m_wrap.group(3)
        if lead:
            runs.append((lead, ""))

        if not body:
            if trail:
                runs.append((trail, ""))
            continue

        # Unit exponent e.g. cm-2, cm−2, min-1, s-1, cm-3, m2
        m_unit = _UNIT_EXP_RE.match(body)
        if m_unit:
            runs.append((m_unit.group(1), ""))
            runs.append((m_unit.group(2), "sup"))
        # Carrier charge e- / h+
        elif body in ("e-", "e−"):
            runs.append(("e", ""))
            runs.append((body[1:], "sup"))
        elif body == "h+":
            runs.append(("h", ""))
            runs.append(("+", "sup"))
        # Bandgap Eg=2.7 or Eg
        elif re.match(r"^Eg(=.*)?$", body):
            runs.append(("E", ""))
            runs.append(("g", "sub"))
            if len(body) > 2:
                runs.append((body[2:], ""))
        # Adsorbed intermediate ending with '*' (e.g. COH*, *CO)
        elif body.endswith("*") and len(body) >= 2 and body[:-1].isalpha():
            runs.append((body[:-1], ""))
            runs.append(("*", "sup"))
        elif body.startswith("*") and len(body) >= 2 and _is_chemical_formula_part(body):
            runs.extend(_split_chemical_part(body))
        # Hyphenated or slash-separated chemical composites e.g. SnO2-Ti3C2, ITO/SnO2-Ti3C2/CH3NH3PbI3/...
        elif any(sep in body for sep in ("-", "/", "–")):
            subparts = re.split(r"([-–/])", body)
            for sp in subparts:
                if not sp:
                    continue
                if sp in ("-", "–", "/"):
                    runs.append((sp, ""))
                elif _is_chemical_formula_part(sp):
                    runs.extend(_split_chemical_part(sp))
                else:
                    runs.append((sp, ""))
        elif _is_chemical_formula_part(body):
            runs.extend(_split_chemical_part(body))
        else:
            runs.append((body, ""))

        if trail:
            runs.append((trail, ""))
    return runs


def _merge_runs(runs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    merged: list[tuple[str, str]] = []
    for txt, sc in runs:
        if not txt:
            continue
        if merged and merged[-1][1] == sc:
            merged[-1] = (merged[-1][0] + txt, sc)
        else:
            merged.append((txt, sc))
    return merged or [("", "")]


def _unit_vec(p_from: tuple[float, float], p_to: tuple[float, float]) -> tuple[float, float]:
    dx = p_to[0] - p_from[0]
    dy = p_to[1] - p_from[1]
    mag = math.hypot(dx, dy)
    if mag < 1e-6:
        return (1.0, 0.0)
    return (dx / mag, dy / mag)


def _arrow_polygon_points(
    tip: tuple[float, float],
    direction: tuple[float, float],
    length: float = 6.8,
    half_width: float = 3.1,
) -> str:
    """Compute triangle points for an arrowhead whose apex sits exactly at `tip`."""
    ux, uy = direction
    px, py = -uy, ux
    bx = tip[0] - ux * length
    by = tip[1] - uy * length
    p1 = (bx + px * half_width, by + py * half_width)
    p2 = (bx - px * half_width, by - py * half_width)
    return f"{_f(tip[0])},{_f(tip[1])} {_f(p1[0])},{_f(p1[1])} {_f(p2[0])},{_f(p2[1])}"


def _tbar_endpoints(
    tip: tuple[float, float],
    direction: tuple[float, float],
    offset: float = 1.6,
    half_width: float = 4.6,
) -> tuple[tuple[float, float], tuple[float, float]]:
    ux, uy = direction
    px, py = -uy, ux
    cx = tip[0] - ux * offset
    cy = tip[1] - uy * offset
    return (
        (cx + px * half_width, cy + py * half_width),
        (cx - px * half_width, cy - py * half_width),
    )


def _shorten_polyline_ends(
    pts: list[tuple[float, float]],
    trim_start: float,
    trim_end: float,
) -> list[tuple[float, float]]:
    if len(pts) < 2:
        return list(pts)
    out = list(pts)
    if trim_start > 0:
        ux, uy = _unit_vec(out[0], out[1])
        seg_len = math.hypot(out[1][0] - out[0][0], out[1][1] - out[0][1])
        d = min(trim_start, max(0.0, seg_len - 1.0))
        out[0] = (out[0][0] + ux * d, out[0][1] + uy * d)
    if trim_end > 0:
        ux, uy = _unit_vec(out[-2], out[-1])
        seg_len = math.hypot(out[-1][0] - out[-2][0], out[-1][1] - out[-2][1])
        d = min(trim_end, max(0.0, seg_len - 1.0))
        out[-1] = (out[-1][0] - ux * d, out[-1][1] - uy * d)
    return out


def _render_multiline_text(
    elem_id: str,
    lines: list[str],
    x: float,
    y_first_baseline: float,
    line_height: float,
    font_family: str,
    font_size: float,
    fill: str,
    *,
    anchor: str = "middle",
    first_bold: bool = False,
    all_bold: bool = False,
    detail_font_size: Optional[float] = None,
    css_class: str = "",
    data_attrs: Optional[dict[str, str]] = None,
) -> str:
    """Render one live <text> element with multi-line <tspan>s and true sub/superscripts."""
    extra = ""
    if css_class:
        extra += f' class="{_esc(css_class)}"'
    if data_attrs:
        for k, v in data_attrs.items():
            extra += f' data-{k}="{_esc(v)}"'

    base_weight = "700" if all_bold else "400"
    parts = [
        f'<text id="{_esc(elem_id)}"{extra} x="{_f(x)}" y="{_f(y_first_baseline)}" '
        f'text-anchor="{anchor}" font-family="{_esc(font_family)}" '
        f'font-size="{_f(font_size)}" font-weight="{base_weight}" fill="{_esc(fill)}">'
    ]
    for idx, ln in enumerate(lines):
        ly = y_first_baseline + idx * line_height
        line_sz = detail_font_size if (first_bold and not all_bold and idx > 0 and detail_font_size is not None) else font_size
        line_weight = "700" if (all_bold or (first_bold and idx == 0)) else "400"
        line_fill = "#374151" if (first_bold and not all_bold and idx > 0 and detail_font_size is not None) else fill

        # Keep trailing space on non-final lines so PDF/SVG text concatenation preserves word separation
        txt = ln + (" " if idx < len(lines) - 1 else "")
        runs = _tokenize_sci_scripts(txt)
        sub_sz = max(4.4, line_sz * 0.72)
        sub_dy = line_sz * 0.27
        sup_dy = line_sz * 0.34

        cur_shift = 0.0
        for r_idx, (seg, script) in enumerate(runs):
            target_shift = sub_dy if script == "sub" else (-sup_dy if script == "sup" else 0.0)
            t_attrs: list[str] = []
            if r_idx == 0:
                # Only the first tspan of a line sets absolute x/y so the entire line stays ONE
                # SVG text chunk (required for text-anchor="middle" to center sub/superscripts cleanly).
                t_attrs.append(f'x="{_f(x)}"')
                t_attrs.append(f'y="{_f(ly + target_shift)}"')
            else:
                delta = target_shift - cur_shift
                if abs(delta) >= 0.01:
                    t_attrs.append(f'dy="{_f(delta)}"')
            cur_shift = target_shift

            if script in ("sub", "sup"):
                t_attrs.append(f'font-size="{_f(sub_sz)}"')
            elif line_sz != font_size:
                t_attrs.append(f'font-size="{_f(line_sz)}"')
            if first_bold and not all_bold:
                t_attrs.append(f'font-weight="{line_weight}"')
                if line_fill != fill:
                    t_attrs.append(f'fill="{_esc(line_fill)}"')
            attr_str = (" " + " ".join(t_attrs)) if t_attrs else ""
            parts.append(f"<tspan{attr_str}>{_esc(seg)}</tspan>")

    parts.append("</text>")
    return "".join(parts)


def _top_rounded_rect_path(x: float, y: float, w: float, h: float, r: float) -> str:
    """SVG path for a rectangle rounded on top-left and top-right corners only."""
    rr = min(r, w * 0.5, h)
    x2 = x + w
    y2 = y + h
    return (
        f"M {_f(x + rr)},{_f(y)} "
        f"H {_f(x2 - rr)} "
        f"A {_f(rr)},{_f(rr)} 0 0 1 {_f(x2)},{_f(y + rr)} "
        f"V {_f(y2)} "
        f"H {_f(x)} "
        f"V {_f(y + rr)} "
        f"A {_f(rr)},{_f(rr)} 0 0 1 {_f(x + rr)},{_f(y)} Z"
    )


def _render_group(g: PlacedGroup, font_stack: str) -> list[str]:
    gid = g.spec.id
    r = g.rect
    hr = g.header_rect
    src_attr = ",".join(g.spec.sources)
    parent_attr = g.spec.parent or ""
    is_membrane = g.spec.style in ("membrane", "bilayer")
    dash_attr = "" if is_membrane else (' stroke-dasharray="5,3"' if g.spec.gtype == "compartment" else "")
    # Inset header fill by 0.5 pt inside outer box and draw dashed/solid border LAST so
    # top-left and top-right rounded corners are completely crisp and never covered (P3).
    inset = 2.60 if is_membrane else 0.55
    hdr_path = _top_rounded_rect_path(hr.x + inset, hr.y + inset, max(2.0, hr.w - 2.0 * inset), max(2.0, hr.h - inset), 5.0 if is_membrane else 6.5)
    style_attr = f' data-style="{_esc(g.spec.style)}"' if g.spec.style else ""
    out = [
        f'    <g id="group-{_esc(gid)}" class="group" data-kind="group" '
        f'data-group-id="{_esc(gid)}" data-parent="{_esc(parent_attr)}" '
        f'data-label="{_esc(g.spec.label)}" data-sources="{_esc(src_attr)}"{style_attr}>',
        f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" rx="7.00" ry="7.00" '
        f'fill="{_esc(g.fill)}" fill-opacity="0.72" stroke="none"/>',
        f'      <path id="header-group-{_esc(gid)}" d="{hdr_path}" '
        f'fill="{_esc(g.header_bg)}" stroke="none"/>',
        f'      <rect id="box-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" rx="7.00" ry="7.00" '
        f'fill="none" stroke="{_esc(g.stroke)}" stroke-width="{"1.15" if is_membrane else "1.00"}"{dash_attr}/>',
    ]
    if is_membrane and r.w > 8.0 and r.h > 8.0:
        out.append(
            f'      <rect id="bilayer-group-{_esc(gid)}" class="membrane-inner" '
            f'x="{_f(r.x + 2.6)}" y="{_f(r.y + 2.6)}" '
            f'width="{_f(r.w - 5.2)}" height="{_f(r.h - 5.2)}" rx="4.80" ry="4.80" '
            f'fill="none" stroke="{_esc(g.stroke)}" stroke-width="0.80" stroke-opacity="0.85"/>'
        )
    lh = g.font_size * 1.25
    y0 = hr.y + (hr.h - len(g.label_lines) * lh) * 0.5 + g.font_size * 0.85
    if g.header_align == "end":
        hx, h_anchor = hr.x2 - 8.0, "end"
    elif g.header_align == "middle":
        hx, h_anchor = hr.cx, "middle"
    else:
        hx, h_anchor = hr.x + 8.0, "start"
    out.append(
        "      "
        + _render_multiline_text(
            f"label-group-{gid}",
            g.label_lines,
            hx,
            y0,
            lh,
            font_stack,
            g.font_size,
            g.header_text,
            anchor=h_anchor,
            all_bold=True,
            css_class="group-label",
        )
    )
    out.append("    </g>")
    return out


_PTM_BADGE_STYLES: dict[str, tuple[str, str, str]] = {
    "p": ("#FEF3C7", "#D97706", "#92400E"),
    "phos": ("#FEF3C7", "#D97706", "#92400E"),
    "palm": ("#CCFBF1", "#0D9488", "#115E59"),
    "s-palm": ("#CCFBF1", "#0D9488", "#115E59"),
    "ub": ("#EDE9FE", "#7C3AED", "#5B21B6"),
    "ac": ("#DBEAFE", "#2563EB", "#1E40AF"),
    "me": ("#D1FAE5", "#059669", "#065F46"),
    "sumo": ("#FCE7F3", "#DB2777", "#9D174D"),
    "oh": ("#E0F2FE", "#0284C7", "#075985"),
}


def _resolve_node_shape(n: PlacedNode) -> str:
    explicit = (n.spec.shape or "").strip().lower()
    if explicit in ("rect", "pill", "capsule", "hexagon", "diamond", "ellipse"):
        return explicit
    nt = (n.spec.ntype or "").strip().lower()
    if nt == "metabolite":
        return "pill"
    if nt in ("checkpoint", "decision"):
        return "diamond"
    if nt == "complex":
        return "hexagon"
    return "rect"


def _render_node(n: PlacedNode, font_stack: str) -> list[str]:
    nid = n.spec.id
    r = n.rect
    src_attr = ",".join(n.spec.sources)
    grp_attr = n.spec.group or ""
    qty_attr = f' data-qty="{_f(n.spec.qty)}"' if n.spec.qty is not None else ""
    shape_kind = _resolve_node_shape(n)
    shape_attr = f' data-shape="{_esc(shape_kind)}"' if shape_kind != "rect" else ""
    ptm_attr = f' data-ptm="{_esc(n.spec.ptm)}"' if n.spec.ptm else ""
    out = [
        f'    <g id="node-{_esc(nid)}" class="node" data-kind="node" '
        f'data-node-id="{_esc(nid)}" data-type="{_esc(n.spec.ntype)}" '
        f'data-in="{_esc(grp_attr)}" data-label="{_esc(n.spec.label)}" '
        f'data-sources="{_esc(src_attr)}"{qty_attr}{shape_attr}{ptm_attr}>',
    ]

    if shape_kind in ("pill", "capsule"):
        pill_r = min(r.h * 0.5, r.w * 0.45)
        out.append(
            f'      <rect id="shape-node-{_esc(nid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(pill_r)}" ry="{_f(pill_r)}" '
            f'fill="{_esc(n.fill)}" stroke="{_esc(n.stroke)}" stroke-width="1.05"/>'
        )
    elif shape_kind == "ellipse":
        out.append(
            f'      <ellipse id="shape-node-{_esc(nid)}" cx="{_f(r.cx)}" cy="{_f(r.cy)}" '
            f'rx="{_f(r.w * 0.5)}" ry="{_f(r.h * 0.5)}" '
            f'fill="{_esc(n.fill)}" stroke="{_esc(n.stroke)}" stroke-width="1.05"/>'
        )
    elif shape_kind == "hexagon":
        ch = min(9.5, r.w * 0.16, r.h * 0.46)
        pts_hex = (
            f"{_f(r.x + ch)},{_f(r.y)} {_f(r.x2 - ch)},{_f(r.y)} "
            f"{_f(r.x2)},{_f(r.cy)} {_f(r.x2 - ch)},{_f(r.y2)} "
            f"{_f(r.x + ch)},{_f(r.y2)} {_f(r.x)},{_f(r.cy)}"
        )
        out.append(
            f'      <polygon id="shape-node-{_esc(nid)}" points="{pts_hex}" '
            f'fill="{_esc(n.fill)}" stroke="{_esc(n.stroke)}" stroke-width="1.05" stroke-linejoin="round"/>'
        )
    elif shape_kind == "diamond":
        pts_dia = (
            f"{_f(r.cx)},{_f(r.y)} {_f(r.x2)},{_f(r.cy)} "
            f"{_f(r.cx)},{_f(r.y2)} {_f(r.x)},{_f(r.cy)}"
        )
        out.append(
            f'      <polygon id="shape-node-{_esc(nid)}" points="{pts_dia}" '
            f'fill="{_esc(n.fill)}" stroke="{_esc(n.stroke)}" stroke-width="1.05" stroke-linejoin="round"/>'
        )
    else:
        out.append(
            f'      <rect id="shape-node-{_esc(nid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(n.rx)}" ry="{_f(n.rx)}" '
            f'fill="{_esc(n.fill)}" stroke="{_esc(n.stroke)}" stroke-width="1.05"/>'
        )

    show_bar = n.show_accent_bar and shape_kind == "rect"
    if show_bar:
        out.append(
            f'      <rect id="accent-node-{_esc(nid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="3.20" height="{_f(r.h)}" rx="1.50" ry="1.50" fill="{_esc(n.accent)}" stroke="none"/>'
        )
    total_text_h = len(n.lines) * n.line_height
    y0 = r.y + (r.h - total_text_h) * 0.5 + n.font_size * 0.85
    cx = r.cx + (1.4 if show_bar else 0.0)
    out.append(
        "      "
        + _render_multiline_text(
            f"label-node-{nid}",
            n.lines,
            cx,
            y0,
            n.line_height,
            font_stack,
            n.font_size,
            n.text_color,
            anchor="middle",
            first_bold=True,
            detail_font_size=n.detail_font_size,
            css_class="node-label",
        )
    )

    # Optional PTM badges anchored cleanly along the top-right corner of the node
    if n.spec.ptm:
        badges = [b.strip() for b in n.spec.ptm.split(",") if b.strip()]
        bx_right = r.x2 - 2.0
        by_top = r.y - 5.5
        bh = 10.6
        for b_i, b_txt in enumerate(badges):
            key_l = b_txt.lower()
            b_fill, b_stroke, b_col = _PTM_BADGE_STYLES.get(key_l, ("#F1F5F9", "#475569", "#1E293B"))
            bw = max(11.0, len(b_txt) * 3.8 + 6.0)
            bx = bx_right - bw
            out.append(
                f'      <g id="ptm-badge-{_esc(nid)}-{b_i}" class="ptm-badge" data-ptm="{_esc(b_txt)}">'
            )
            out.append(
                f'        <rect x="{_f(bx)}" y="{_f(by_top)}" width="{_f(bw)}" height="{_f(bh)}" '
                f'rx="5.30" ry="5.30" fill="{_esc(b_fill)}" stroke="{_esc(b_stroke)}" stroke-width="0.80"/>'
            )
            out.append(
                "        "
                + _render_multiline_text(
                    f"ptm-lbl-{nid}-{b_i}",
                    [b_txt],
                    bx + bw * 0.5,
                    by_top + bh * 0.5 + 1.9,
                    7.0,
                    font_stack,
                    5.6,
                    b_col,
                    anchor="middle",
                    all_bold=True,
                    css_class="ptm-label",
                )
            )
            out.append("      </g>")
            bx_right = bx - 2.5

    out.append("    </g>")
    return out


def _render_edge(e: PlacedEdge, font_stack: str) -> list[str]:
    eid = e.spec.id
    op = e.spec.op
    pts = e.points
    src_attr = ",".join(e.spec.sources)
    p_start = pts[0]
    p_end = pts[-1]

    # Trim polyline ends so stroke doesn't bleed past sharp arrowhead tips
    trim_start = 5.2 if op == "<->" else (2.2 if op == "--" else 0.0)
    trim_end = 5.2 if op in ("->", "=>", "..>", "<->") else (1.8 if op == "-|" else (2.2 if op == "--" else 0.0))
    line_pts = _shorten_polyline_ends(pts, trim_start, trim_end)
    pts_str = " ".join(f"{_f(x)},{_f(y)}" for x, y in line_pts)
    dash_attr = f' stroke-dasharray="{_esc(e.dash)}"' if e.dash else ""

    out = [
        f'    <g id="rel-{_esc(eid)}" class="relation" data-kind="edge" '
        f'data-edge-id="{_esc(eid)}" data-from="{_esc(e.spec.src)}" '
        f'data-to="{_esc(e.spec.dst)}" data-op="{_esc(op)}" '
        f'data-basis="{_esc(e.spec.basis)}" data-verb="{_esc(e.spec.verb)}" '
        f'data-start="{_f(p_start[0])},{_f(p_start[1])}" data-end="{_f(p_end[0])},{_f(p_end[1])}" '
        f'data-sources="{_esc(src_attr)}">',
        f'      <polyline id="line-rel-{_esc(eid)}" class="edge-line" points="{pts_str}" '
        f'fill="none" stroke="{_esc(e.stroke)}" stroke-width="{_f(e.stroke_width)}"'
        f'{dash_attr} stroke-linecap="round" stroke-linejoin="round"/>',
    ]

    # Explicit head geometry (zero <marker>)
    end_dir = _unit_vec(pts[-2], pts[-1])
    start_dir = _unit_vec(pts[1], pts[0])

    if op in ("->", "=>"):
        head_cls = "head-flow" if op == "=>" else "head-arrow"
        head_type = "flow" if op == "=>" else "arrow"
        poly = _arrow_polygon_points(p_end, end_dir, length=6.8 if op == "->" else 7.2, half_width=3.0 if op == "->" else 3.3)
        out.append(
            f'      <polygon id="head-rel-{_esc(eid)}" class="edge-head {head_cls}" '
            f'data-head="{head_type}" points="{poly}" fill="{_esc(e.stroke)}" stroke="none"/>'
        )
    elif op == "-|":
        t1, t2 = _tbar_endpoints(p_end, end_dir, offset=1.6, half_width=4.6)
        out.append(
            f'      <line id="head-rel-{_esc(eid)}" class="edge-head head-tbar" '
            f'data-head="tbar" x1="{_f(t1[0])}" y1="{_f(t1[1])}" x2="{_f(t2[0])}" y2="{_f(t2[1])}" '
            f'stroke="{_esc(e.stroke)}" stroke-width="2.10" stroke-linecap="round"/>'
        )
    elif op == "--":
        out.append(
            f'      <circle id="head-rel-{_esc(eid)}-a" class="edge-head head-bind" '
            f'data-head="bind" cx="{_f(p_start[0])}" cy="{_f(p_start[1])}" r="2.20" '
            f'fill="{_esc(e.stroke)}" stroke="none"/>'
        )
        out.append(
            f'      <circle id="head-rel-{_esc(eid)}-b" class="edge-head head-bind" '
            f'data-head="bind" cx="{_f(p_end[0])}" cy="{_f(p_end[1])}" r="2.20" '
            f'fill="{_esc(e.stroke)}" stroke="none"/>'
        )
    elif op == "..>":
        poly = _arrow_polygon_points(p_end, end_dir, length=6.8, half_width=3.1)
        out.append(
            f'      <polygon id="head-rel-{_esc(eid)}" class="edge-head head-hedged" '
            f'data-head="hedged" points="{poly}" fill="#FFFFFF" stroke="{_esc(e.stroke)}" stroke-width="1.15"/>'
        )
    elif op == "<->":
        poly_s = _arrow_polygon_points(p_start, start_dir, length=6.5, half_width=2.9)
        poly_e = _arrow_polygon_points(p_end, end_dir, length=6.5, half_width=2.9)
        out.append(
            f'      <polygon id="head-rel-{_esc(eid)}-start" class="edge-head head-mutual" '
            f'data-head="mutual" points="{poly_s}" fill="{_esc(e.stroke)}" stroke="none"/>'
        )
        out.append(
            f'      <polygon id="head-rel-{_esc(eid)}-end" class="edge-head head-mutual" '
            f'data-head="mutual" points="{poly_e}" fill="{_esc(e.stroke)}" stroke="none"/>'
        )

    out.append("    </g>")
    return out


def _nearest_rect_border_pt(lr: "Rect", target: tuple[float, float]) -> tuple[float, float]:
    """Return the point on rectangle `lr`'s perimeter closest to `target`."""
    tx, ty = target
    px = min(max(tx, lr.x), lr.x2)
    py = min(max(ty, lr.y), lr.y2)
    # If inside rect (shouldn't happen when drift > 0), snap to closest side
    if lr.x < tx < lr.x2 and lr.y < ty < lr.y2:
        dists = [(abs(tx - lr.x), (lr.x, ty)), (abs(lr.x2 - tx), (lr.x2, ty)),
                 (abs(ty - lr.y), (tx, lr.y)), (abs(lr.y2 - ty), (tx, lr.y2))]
        return min(dists, key=lambda it: it[0])[1]
    return (px, py)


def _render_edge_label(e: PlacedEdge, font_stack: str) -> list[str]:
    """Render one color/dash-coded edge-label pill above all edge wires with optional micro-leader (P13)."""
    if not e.label_lines or e.label_rect is None:
        return []
    eid = e.spec.id
    lr = e.label_rect
    pill_dash = ' stroke-dasharray="2.6,1.8"' if e.dash else ""
    out = [
        f'      <g id="labelwrap-rel-{_esc(eid)}" class="edge-label-group" '
        f'data-for-edge="{_esc(eid)}" data-op="{_esc(e.spec.op)}">',
    ]
    # Draw a subtle leader ONLY when layout flagged true offset ambiguity (never on clean adjacent labels — P14)
    if e.label_needs_leader and e.label_anchor is not None and e.label_drift_pt > 10.5:
        ax, ay = e.label_anchor
        bx, by = _nearest_rect_border_pt(lr, (ax, ay))
        if math.hypot(ax - bx, ay - by) >= 3.0:
            out.append(
                f'        <line id="leader-rel-{_esc(eid)}" class="edge-label-leader" '
                f'x1="{_f(bx)}" y1="{_f(by)}" x2="{_f(ax)}" y2="{_f(ay)}" '
                f'stroke="{_esc(e.stroke)}" stroke-width="0.65" stroke-opacity="0.68"{pill_dash} '
                f'stroke-linecap="round"/>'
            )
            out.append(
                f'        <circle id="anchor-rel-{_esc(eid)}" class="edge-label-anchor" '
                f'cx="{_f(ax)}" cy="{_f(ay)}" r="1.30" fill="{_esc(e.stroke)}" '
                f'stroke="#FFFFFF" stroke-width="0.40"/>'
            )
    lh = e.label_font_size * 1.22
    if e.label_vertical:
        # Rotate pill +90 deg clockwise around (lr.cx, lr.cy) so vertical text reads top-to-bottom (P15/P16)
        rx0 = lr.cx - lr.h * 0.5
        ry0 = lr.cy - lr.w * 0.5
        y0 = ry0 + (lr.w - len(e.label_lines) * lh) * 0.5 + e.label_font_size * 0.85
        out.append(f'        <g transform="rotate(90 {_f(lr.cx)} {_f(lr.cy)})">')
        out.append(
            f'          <rect id="labelbg-rel-{_esc(eid)}" x="{_f(rx0)}" y="{_f(ry0)}" '
            f'width="{_f(lr.h)}" height="{_f(lr.w)}" rx="2.60" ry="2.60" '
            f'fill="#FFFFFF" fill-opacity="0.97" stroke="{_esc(e.stroke)}" '
            f'stroke-opacity="0.68" stroke-width="0.78"{pill_dash}/>'
        )
        out.append(
            "          "
            + _render_multiline_text(
                f"label-rel-{eid}",
                e.label_lines,
                lr.cx,
                y0,
                lh,
                font_stack,
                e.label_font_size,
                "#1F2937",
                anchor="middle",
                css_class="edge-label",
            )
        )
        out.append("        </g>")
    else:
        out.append(
            f'        <rect id="labelbg-rel-{_esc(eid)}" x="{_f(lr.x)}" y="{_f(lr.y)}" '
            f'width="{_f(lr.w)}" height="{_f(lr.h)}" rx="2.60" ry="2.60" '
            f'fill="#FFFFFF" fill-opacity="0.97" stroke="{_esc(e.stroke)}" '
            f'stroke-opacity="0.68" stroke-width="0.78"{pill_dash}/>'
        )
        y0 = lr.y + (lr.h - len(e.label_lines) * lh) * 0.5 + e.label_font_size * 0.85
        out.append(
            "        "
            + _render_multiline_text(
                f"label-rel-{eid}",
                e.label_lines,
                lr.cx,
                y0,
                lh,
                font_stack,
                e.label_font_size,
                "#1F2937",
                anchor="middle",
                css_class="edge-label",
            )
        )
    out.append("      </g>")
    return out


def _render_legend(layout: FigureLayout, font_stack: str) -> list[str]:
    if layout.legend_rect is None or not layout.legend_items:
        return []
    lr = layout.legend_rect
    font_sz = 6.6 if layout.width_mm <= 105.0 else 7.2
    out = [
        '    <g id="legend-grammar" class="legend" data-kind="legend">',
        f'      <rect id="box-legend-grammar" x="{_f(lr.x)}" y="{_f(lr.y)}" '
        f'width="{_f(lr.w)}" height="{_f(lr.h)}" rx="4.00" ry="4.00" '
        f'fill="#F8FAFC" stroke="#CBD5E1" stroke-width="0.75"/>',
    ]
    for idx, item in enumerate(layout.legend_items):
        r = item.rect
        ym = r.cy
        if item.kind == "edge":
            x1 = r.x + 2.0
            x2 = r.x + 20.0
            dash_attr = f' stroke-dasharray="{_esc(item.dash)}"' if item.dash else ""
            out.append(
                f'      <line id="legend-line-{idx}" data-op="{_esc(item.op)}" '
                f'data-dashed="{"1" if item.dash else "0"}" x1="{_f(x1)}" y1="{_f(ym)}" '
                f'x2="{_f(x2 - 2.0)}" y2="{_f(ym)}" stroke="{_esc(item.stroke)}" '
                f'stroke-width="1.30"{dash_attr} stroke-linecap="round"/>'
            )
            if item.op in ("->", "=>"):
                poly = _arrow_polygon_points((x2, ym), (1.0, 0.0), length=5.2, half_width=2.5)
                out.append(f'      <polygon id="legend-head-{idx}" points="{poly}" fill="{_esc(item.stroke)}"/>')
            elif item.op == "-|":
                t1, t2 = _tbar_endpoints((x2, ym), (1.0, 0.0), offset=1.2, half_width=3.6)
                out.append(
                    f'      <line id="legend-head-{idx}" x1="{_f(t1[0])}" y1="{_f(t1[1])}" '
                    f'x2="{_f(t2[0])}" y2="{_f(t2[1])}" stroke="{_esc(item.stroke)}" stroke-width="1.90" stroke-linecap="round"/>'
                )
            elif item.op == "--":
                out.append(f'      <circle id="legend-head-{idx}a" cx="{_f(x1)}" cy="{_f(ym)}" r="1.80" fill="{_esc(item.stroke)}"/>')
                out.append(f'      <circle id="legend-head-{idx}b" cx="{_f(x2 - 2.0)}" cy="{_f(ym)}" r="1.80" fill="{_esc(item.stroke)}"/>')
            elif item.op == "..>":
                poly = _arrow_polygon_points((x2, ym), (1.0, 0.0), length=5.2, half_width=2.5)
                out.append(
                    f'      <polygon id="legend-head-{idx}" points="{poly}" fill="#FFFFFF" stroke="{_esc(item.stroke)}" stroke-width="1.05"/>'
                )
            elif item.op == "<->":
                p_l = _arrow_polygon_points((x1, ym), (-1.0, 0.0), length=4.6, half_width=2.2)
                p_r = _arrow_polygon_points((x2, ym), (1.0, 0.0), length=4.6, half_width=2.2)
                out.append(f'      <polygon id="legend-head-{idx}a" points="{p_l}" fill="{_esc(item.stroke)}"/>')
                out.append(f'      <polygon id="legend-head-{idx}b" points="{p_r}" fill="{_esc(item.stroke)}"/>')
            tx = r.x + 24.0
        else:
            out.append(
                f'      <circle id="legend-dot-{idx}" cx="{_f(r.x + 4.0)}" cy="{_f(ym)}" r="2.20" fill="{_esc(item.stroke)}"/>'
            )
            tx = r.x + 10.0

        out.append(
            "      "
            + _render_multiline_text(
                f"legend-label-{idx}",
                [item.label],
                tx,
                ym + font_sz * 0.34,
                font_sz * 1.2,
                font_stack,
                font_sz,
                "#334155",
                anchor="start",
                css_class="legend-label",
            )
        )
    out.append("    </g>")
    return out


def _render_panel_placeholder(p: PlacedPanel, font_stack: str) -> list[str]:
    r = p.rect
    return [
        f'    <g id="panel-{_esc(p.letter)}" class="data-panel" data-kind="panel" data-panel-id="{_esc(p.spec.id)}">',
        f'      <rect id="box-panel-{_esc(p.letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" rx="4.00" ry="4.00" '
        f'fill="#FAFAFA" stroke="#CBD5E1" stroke-width="0.80"/>',
        "      "
        + _render_multiline_text(
            f"letter-panel-{p.letter}",
            [p.letter],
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
            f"title-panel-{p.letter}",
            [p.title],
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
        "    </g>",
    ]


def render_svg(
    layout: FigureLayout,
    extra_panel_svgs: Optional[dict[str, str]] = None,
) -> str:
    """Render FigureLayout into a deterministic, editable, layered UTF-8 SVG string."""
    font_stack = _font_stack(layout.font_family)
    w_pt = layout.width_pt
    h_pt = layout.height_pt
    w_mm = layout.width_mm
    h_mm = layout.height_mm

    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" id="figure-root" '
        f'width="{_f(w_mm)}mm" height="{_f(h_mm)}mm" '
        f'viewBox="0 0 {_f(w_pt)} {_f(h_pt)}" '
        f'data-kind="{_esc(layout.ledger.figure.kind)}" '
        f'data-scale="{_esc(layout.ledger.figure.scale)}">',
    ]

    # Layer 1: Background
    lines.append('  <g id="layer-background">')
    lines.append(
        f'    <rect id="canvas-bg" x="0.00" y="0.00" width="{_f(w_pt)}" height="{_f(h_pt)}" fill="#FFFFFF" stroke="none"/>'
    )
    if layout.schematic_letter:
        sr = layout.schematic_rect
        lines.append(
            f'    <rect id="box-panel-a" x="{_f(sr.x)}" y="{_f(sr.y)}" '
            f'width="{_f(sr.w)}" height="{_f(sr.h)}" rx="4.00" ry="4.00" '
            f'fill="#FFFFFF" stroke="#E2E8F0" stroke-width="0.75"/>'
        )
    lines.append("  </g>")

    # Layer 2: Groups (compartments / stages)
    lines.append('  <g id="layer-groups">')
    for g in layout.groups:
        lines.extend(_render_group(g, font_stack))
    lines.append("  </g>")

    # Layer 3: Nodes (drawn before edges so arrowheads and edge labels stay crisp on top)
    lines.append('  <g id="layer-nodes">')
    for n in layout.nodes:
        lines.extend(_render_node(n, font_stack))
    lines.append("  </g>")

    # Layer 4: Edges (one group per relation holding line + explicit head; labels drawn above all wires in overlay)
    lines.append('  <g id="layer-edges">')
    for e in layout.edges:
        lines.extend(_render_edge(e, font_stack))
    if any(e.label_lines and e.label_rect is not None for e in layout.edges):
        lines.append('    <g id="layer-edge-labels" class="edge-labels">')
        for e in layout.edges:
            lines.extend(_render_edge_label(e, font_stack))
        lines.append("    </g>")
    lines.append("  </g>")

    # Layer 5: Data Panels
    lines.append('  <g id="layer-panels">')
    for p in layout.panels:
        if extra_panel_svgs and p.spec.id in extra_panel_svgs:
            lines.append(extra_panel_svgs[p.spec.id])
        else:
            lines.extend(_render_panel_placeholder(p, font_stack))
    lines.append("  </g>")

    # Layer 6: Annotations (title, panel letter a, legend, caption)
    lines.append('  <g id="layer-annotations">')
    if layout.title_rect is not None and layout.title_lines:
        tr = layout.title_rect
        lh = layout.title_font_size * 1.28
        lines.append(
            "    "
            + _render_multiline_text(
                "figure-title",
                layout.title_lines,
                tr.x,
                tr.y + layout.title_font_size * 0.90,
                lh,
                font_stack,
                layout.title_font_size,
                "#0F172A",
                anchor="start",
                all_bold=True,
                css_class="figure-title",
            )
        )
    if layout.schematic_letter:
        sr = layout.schematic_rect
        lines.append(
            "    "
            + _render_multiline_text(
                "letter-panel-a",
                [layout.schematic_letter],
                sr.x + 8.0,
                sr.y + 13.0,
                12.0,
                font_stack,
                10.5,
                "#0F172A",
                anchor="start",
                all_bold=True,
                css_class="panel-letter",
            )
        )
    lines.extend(_render_legend(layout, font_stack))
    if layout.caption_rect is not None and layout.caption_lines:
        cr = layout.caption_rect
        lh = layout.caption_font_size * 1.32
        lines.append(
            "    "
            + _render_multiline_text(
                "figure-caption",
                layout.caption_lines,
                cr.x,
                cr.y + layout.caption_font_size * 0.90,
                lh,
                font_stack,
                layout.caption_font_size,
                "#334155",
                anchor="start",
                css_class="figure-caption",
            )
        )
    lines.append("  </g>")
    lines.append("</svg>\n")
    return "\n".join(lines)


def write_svg(
    layout: FigureLayout,
    out_path: Path,
    extra_panel_svgs: Optional[dict[str, str]] = None,
) -> Path:
    """Write deterministic UTF-8 SVG with LF line endings."""
    svg_text = render_svg(layout, extra_panel_svgs=extra_panel_svgs)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(svg_text.encode("utf-8"))
    return out_path

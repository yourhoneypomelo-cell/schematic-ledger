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
    "Cu2O", "Ag2O", "Ag2Se", "Cu2Se", "MoS2", "WS2", "MoSe2", "WSe2", "Cu2S", "FeS2", "SnS2",
    "FeSO4", "CuSO4", "ZnSO4", "MgSO4", "CaCl2", "MgCl2", "FeCl3", "FeCl2", "AlCl3", "LiPF6", "LiBF4",
    "KMnO4", "AgNO3", "NaNO3", "KNO3", "Na2S", "K2S",
    "CaCO3", "NaHCO3", "KHCO3", "Na2CO3", "K2CO3", "Na2SO4", "H2SO4", "HNO3", "H3PO4",
    "LiFePO4", "LiCoO2", "LaNiO3", "BaTiO3", "SrTiO3", "CH3OH", "NH2OH", "C60", "O3", "CF4", "SF6",
    "CHx", "CH2", "CH3", "NH2", "NH4", "OH2",
}

_UNIT_EXP_RE = re.compile(
    r"^(?:(cm|mm|nm|μm|um|Å|min|mL|mol|mmol|mg|kg)([-−]?\d)|(m)([-−]\d|[23])|(s|h|L|K|g|V)([-−]\d))$"
)
_EXPLICIT_SCRIPT_RE = re.compile(r"([_^])\{([^}]+)\}")
_CJK_ASCII_SPLIT_RE = re.compile(r"([\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+)")
_CHEM_REACTION_ABBR_RE = re.compile(r"^(CO|O|N|H)(\d)(RR|ER|OR)$")
_SIMPLE_ION_RE = re.compile(
    rf"^({_ELEMENTS_2}|H|K|F|I|O|S)(\d?[+\-−]|δ[+\-−])$"
)
_CARBON_ION_RE = re.compile(r"^(C)(\d[+\-−]|δ[+\-−])$")
_POLY_ION_RE = re.compile(
    r"^(OH|NO3|NO2|SO4|SO3|CO3|HCO3|PO4|NH4|ClO4|MnO4|Cr2O7|CH3COO|PF6|BF4|I3)(\d?[+\-−])$"
)
_PAREN_CHEM_RE = re.compile(
    rf"^({_ELEMENTS_2}|H|C|N|O|P|S|K)\(([A-Za-z0-9]+)\)(\d{{1,2}}|x)$"
)


def _f(v: float) -> str:
    if abs(v) < 0.005:
        v = 0.0
    return f"{v:.2f}"


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"}).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def _font_stack(primary: str) -> str:
    p = (primary or "Arial").strip()
    base = (
        "Arial, Liberation Sans, Helvetica, DejaVu Sans, "
        "WenQuanYi Zen Hei, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif"
    )
    if p.lower() in ("arial", "liberation sans", "helvetica", "dejavu sans", "sans-serif"):
        return base
    return f"{p}, {base}"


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


def _tokenize_ascii_token(body: str) -> list[tuple[str, str]]:
    """Tokenize a single non-CJK scientific body into (text, script) runs without false protein/site subscripts."""
    runs: list[tuple[str, str]] = []
    if not body:
        return runs

    if body in ("->", "=>", "<->"):
        runs.append(({"->": "\u2192", "=>": "\u2192", "<->": "\u2194"}[body], ""))
        return runs
    # Inline arrows without surrounding spaces e.g. CO2->CO, A->B
    if any(ar in body for ar in ("<->", "->", "=>")):
        for ap in re.split(r"(<->|->|=>)", body):
            if ap:
                runs.extend(_tokenize_ascii_token(ap))
        return runs
    # Unbraced scientific superscripts e.g. 10^-5, 10^+3, Fe^2+, R^2, SCF^TRCP
    m_caret = re.match(r"^([A-Za-z0-9]+)\^([+\-−]?\d+[+\-−]?|[A-Za-z][A-Za-z0-9]{1,10})$", body)
    if m_caret:
        runs.append((m_caret.group(1), ""))
        runs.append((m_caret.group(2), "sup"))
        return runs
    # Unit exponent e.g. cm-2, cm−2, min-1, s-1, cm-3, m2 (protects K63/S655/H3)
    m_unit = _UNIT_EXP_RE.match(body)
    if m_unit:
        u_base = m_unit.group(1) or m_unit.group(3) or m_unit.group(5) or ""
        u_exp = m_unit.group(2) or m_unit.group(4) or m_unit.group(6) or ""
        runs.append((u_base, ""))
        runs.append((u_exp, "sup"))
        return runs
    # Electrocatalysis reaction abbreviations: CO2RR, O2RR, N2RR, H2ER
    m_rr = _CHEM_REACTION_ABBR_RE.match(body)
    if m_rr:
        runs.append((m_rr.group(1), ""))
        runs.append((m_rr.group(2), "sub"))
        runs.append((m_rr.group(3), ""))
        return runs
    # Parenthesized inorganic formulas e.g. Ni(OH)2, Ni(OH)x, Ca(OH)2, Fe(OH)3, Mg(OH)2
    m_pchem = _PAREN_CHEM_RE.match(body)
    if m_pchem:
        runs.append((f"{m_pchem.group(1)}({m_pchem.group(2)})", ""))
        runs.append((m_pchem.group(3), "sub"))
        return runs
    # Polyatomic ions e.g. NO3-, SO42-, NH4+, OH-, HCO3-, CO32-
    m_pion = _POLY_ION_RE.match(body)
    if m_pion:
        runs.extend(_split_chemical_part(m_pion.group(1)))
        runs.append((m_pion.group(2), "sup"))
        return runs
    # Simple monatomic ions e.g. Fe2+, Cu2+, Ca2+, H+, Na+, Cl-, O2-, I-, Auδ+, C2+
    m_ion = _SIMPLE_ION_RE.match(body) or _CARBON_ION_RE.match(body)
    if m_ion:
        runs.append((m_ion.group(1), ""))
        runs.append((m_ion.group(2), "sup"))
        return runs
    # Carrier charge e- / h+
    if body in ("e-", "e−"):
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
    # Slash-separated chemical composites first so ions like Ag/I- or H+/OH- stay intact before splitting '-'
    elif "/" in body:
        for sp in re.split(r"(/)", body):
            if not sp: continue
            if sp == "/": runs.append(("/", ""))
            else: runs.extend(_tokenize_ascii_token(sp))
    # Hyphenated chemical composites e.g. SnO2-Ti3C2 (guard p-Kinase(S655) and K63-linked)
    elif any(sep in body for sep in ("-", "–")):
        subparts = re.split(r"([-–])", body)
        for sp in subparts:
            if not sp:
                continue
            if sp in ("-", "–"):
                runs.append((sp, ""))
            elif (
                _UNIT_EXP_RE.match(sp)
                or _CHEM_REACTION_ABBR_RE.match(sp)
                or _PAREN_CHEM_RE.match(sp)
                or _POLY_ION_RE.match(sp)
                or _SIMPLE_ION_RE.match(sp)
                or _CARBON_ION_RE.match(sp)
            ):
                runs.extend(_tokenize_ascii_token(sp))
            elif _is_chemical_formula_part(sp):
                runs.extend(_split_chemical_part(sp))
            else:
                runs.append((sp, ""))
    elif _is_chemical_formula_part(body):
        runs.extend(_split_chemical_part(body))
    else:
        runs.append((body, ""))
    return runs


def _tokenize_plain_sci(text: str) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    # Split preserving exact whitespace so joining runs recovers `text` identically
    for chunk in re.split(r"(\s+)", text):
        if not chunk:
            continue
        if chunk.isspace():
            runs.append((chunk, ""))
            continue

        # Split CJK/fullwidth spans from adjacent ASCII chemical formulas (e.g. CO2气体原料, C2H4产物, Fe2+位点)
        sub_chunks = _CJK_ASCII_SPLIT_RE.split(chunk) if _CJK_ASCII_SPLIT_RE.search(chunk) else [chunk]
        for sub in sub_chunks:
            if not sub:
                continue
            if _CJK_ASCII_SPLIT_RE.fullmatch(sub):
                runs.append((sub, ""))
                continue
            # Strip outer punctuation while preserving it verbatim
            m_wrap = re.match(r"^([(\[{]*)(.*?)([)\]},;:.]*)$", sub)
            assert m_wrap is not None
            lead, body, trail = m_wrap.group(1), m_wrap.group(2), m_wrap.group(3)
            if lead:
                runs.append((lead, ""))
            if body:
                runs.extend(_tokenize_ascii_token(body))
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
    bold_lines: int = 1,
    min_sub_pt: float = 4.4,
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
        is_title_ln = (all_bold or (first_bold and idx < bold_lines))
        line_sz = detail_font_size if (first_bold and not all_bold and not is_title_ln and detail_font_size is not None) else font_size
        line_weight = "700" if is_title_ln else "400"
        line_fill = "#374151" if (first_bold and not all_bold and not is_title_ln and detail_font_size is not None) else fill

        # Keep trailing space on non-final lines so PDF/SVG text concatenation preserves word separation
        txt = ln + (" " if idx < len(lines) - 1 else "")
        runs = _tokenize_sci_scripts(txt)
        sub_sz = max(min_sub_pt, line_sz * 0.72)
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
            disp_seg = seg.replace("-", "\u2212") if script == "sup" else seg
            parts.append(f"<tspan{attr_str}>{_esc(disp_seg)}</tspan>")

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


def _bot_rounded_rect_path(x: float, y: float, w: float, h: float, r: float) -> str:
    rr = max(0.0, min(r, w * 0.5, h))
    return f"M {_f(x)},{_f(y)} L {_f(x+w)},{_f(y)} L {_f(x+w)},{_f(y+h-rr)} A {_f(rr)},{_f(rr)} 0 0 1 {_f(x+w-rr)},{_f(y+h)} L {_f(x+rr)},{_f(y+h)} A {_f(rr)},{_f(rr)} 0 0 1 {_f(x)},{_f(y+h-rr)} Z"

def _polyline_to_rounded_path(pts: list[tuple[float, float]], radius: float = 6.0) -> str:
    if len(pts) < 3: return "M " + " L ".join(f"{_f(x)},{_f(y)}" for x, y in pts)
    ps = [f"M {_f(pts[0][0])},{_f(pts[0][1])}"]
    for i in range(1, len(pts) - 1):
        p0, p1, p2 = pts[i-1], pts[i], pts[i+1]
        d1, d2 = math.hypot(p1[0]-p0[0], p1[1]-p0[1]), math.hypot(p2[0]-p1[0], p2[1]-p1[1])
        r = min(radius, d1*0.42, d2*0.42)
        if r < 0.8 or d1 < 1e-3 or d2 < 1e-3: ps.append(f"L {_f(p1[0])},{_f(p1[1])}"); continue
        ps.append(f"L {_f(p1[0]-(p1[0]-p0[0])/d1*r)},{_f(p1[1]-(p1[1]-p0[1])/d1*r)} Q {_f(p1[0])},{_f(p1[1])} {_f(p1[0]+(p2[0]-p1[0])/d2*r)},{_f(p1[1]+(p2[1]-p1[1])/d2*r)}")
    return " ".join(ps + [f"L {_f(pts[-1][0])},{_f(pts[-1][1])}"])

_PTM_BADGE_STYLES = {
    "p": ("#FEF5D9", "#B8821D", "#78350F"), "ub": ("#EFEBF7", "#6F5A8A", "#4C1D95"),
    "ac": ("#E8F1FA", "#2E6DA4", "#1E3A8A"), "me": ("#E6F4EC", "#2E8555", "#065F46"),
    "palm": ("#E4F5F0", "#22856D", "#065F46"), "sumo": ("#F9ECF2", "#A84972", "#831843"),
    "oh": ("#EBF5F9", "#387596", "#0C4A6E"),
}
_PTM_BADGE_STYLES.update({"phos": _PTM_BADGE_STYLES["p"], "s-palm": _PTM_BADGE_STYLES["palm"], "glcnac": _PTM_BADGE_STYLES["oh"]})

def _ptm_rim_y(r: Rect, sh: str, bcx: float, bh: float) -> float:
    if sh == "ellipse":
        u = min(0.92, abs(bcx - r.cx) / max(1.0, r.w * 0.5))
        return (r.cy - r.h * 0.5 * math.sqrt(max(0.0, 1.0 - u * u))) - bh * 0.45
    if sh == "diamond":
        u = min(0.88, abs(bcx - r.cx) / max(1.0, r.w * 0.5))
        return (r.y + u * r.h * 0.5) - bh * 0.45
    if sh == "hexagon":
        ch = min(9.0, r.w * 0.16, r.h * 0.46)
        dc = min(bcx - r.x, r.x2 - bcx)
        dy = ((ch - dc) / max(1e-3, ch)) * r.h * 0.5 if dc < ch else 0.0
        return (r.y + dy) - bh * 0.45
    return r.y - 3.6

def _render_group(g: PlacedGroup, font_stack: str, member_rects: Optional[list[Rect]] = None) -> list[str]:
    eg, r, hr, ins = _esc(g.spec.id), g.rect, g.header_rect, 0.55
    gs = (getattr(g, "style", "") or "").strip().lower(); is_b = gs in ("bilayer", "membrane")
    st_a = f' data-style="{_esc("bilayer" if is_b else gs)}"' if gs in ("bilayer", "membrane", "nucleus", "slab") else ""
    rx, hrx = (10.0, 6.0) if gs == "nucleus" else ((5.0, 4.5) if gs == "slab" else (7.0, 6.5))
    fl, fo, hbg, htc = ("#FCFBF7", "0.45", "#F3ECE0", "#5C4930") if is_b else (g.fill, "0.68" if gs == "slab" else "0.72", g.header_bg, g.header_text)
    bs, bw, bd = ("#B59E82", "0.75", ' stroke-dasharray="4,3"') if is_b else ((g.stroke, "1.00", ' stroke-dasharray="9,4"') if gs == "nucleus" else ((g.stroke, "1.05", "") if gs == "slab" else (g.stroke, "1.00", ' stroke-dasharray="5,3"' if g.spec.gtype == "compartment" else "")))
    if gs == "nucleus":
        hp = _top_rounded_rect_path(hr.x + 4.2, hr.y + 4.2, max(2.0, hr.w - 8.4), max(2.0, hr.h - 4.2), hrx)
    else:
        hp = _top_rounded_rect_path(hr.x+ins, hr.y+ins, max(2.0, hr.w-2*ins), max(2.0, hr.h-ins), hrx)
    out = [
        f'    <g id="group-{eg}" class="group" data-kind="group"{st_a} data-group-id="{eg}" data-parent="{_esc(g.spec.parent or "")}" data-label="{_esc(g.spec.label)}" data-sources="{_esc(",".join(g.spec.sources))}">',
        f'      <rect id="fill-group-{eg}" x="{_f(r.x)}" y="{_f(r.y)}" width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(rx)}" ry="{_f(rx)}" fill="{_esc(fl)}" fill-opacity="{fo}" stroke="none"/>',
    ]
    if gs == "nucleus":
        out.append(f'      <rect id="motif-inner-{eg}" x="{_f(r.x+3.0)}" y="{_f(r.y+3.0)}" width="{_f(max(2.0, r.w-6.0))}" height="{_f(max(2.0, r.h-6.0))}" rx="7.50" ry="7.50" fill="none" stroke="{_esc(g.stroke)}" stroke-width="0.72" stroke-opacity="0.70" stroke-dasharray="9,4"/>')
    out.append(f'      <path id="header-group-{eg}" d="{hp}" fill="{_esc(hbg)}" stroke="none"/>')
    if is_b:
        bcy = g.bilayer_cy if g.bilayer_cy is not None else (hr.y2 + (r.y2 - hr.y2)*0.5)
        m_obs = [nr for nr in (member_rects or ()) if nr.y - 3.0 <= bcy + 8.5 and nr.y2 + 3.0 >= bcy - 8.5]
        out.extend([f'      <g id="motif-group-{eg}" class="compartment-bilayer">', f'        <rect id="motif-ribbon-{eg}" x="{_f(r.x+2.5)}" y="{_f(bcy-6.5)}" width="{_f(max(4.0, r.w-5.0))}" height="13.00" rx="3.00" ry="3.00" fill="#EFE6D5" fill-opacity="0.72" stroke="none"/>', f'        <line id="motif-mid-{eg}" x1="{_f(r.x+4.0)}" y1="{_f(bcy)}" x2="{_f(r.x2-4.0)}" y2="{_f(bcy)}" stroke="#A68B6B" stroke-width="0.60" stroke-dasharray="3,2.5"/>'])
        td, hds, lx = [], [], r.x + 6.0
        while lx <= r.x2 - 6.0:
            if not any(nr.x - 3.5 <= lx <= nr.x2 + 3.5 for nr in m_obs):
                for sg in (-1.0, 1.0):
                    td.append(f"M {_f(lx-0.8)},{_f(bcy+sg*4.8)} Q {_f(lx-1.5)},{_f(bcy+sg*2.6)} {_f(lx-0.7)},{_f(bcy+sg*0.8)} M {_f(lx+0.8)},{_f(bcy+sg*4.8)} Q {_f(lx+1.5)},{_f(bcy+sg*2.6)} {_f(lx+0.7)},{_f(bcy+sg*0.8)}")
                    hds.append(f'        <circle cx="{_f(lx)}" cy="{_f(bcy+sg*6.8)}" r="1.95" fill="#E6D6BC" stroke="#8C7355" stroke-width="0.60"/>')
            lx += 6.2
        if td: out.append(f'        <path id="motif-tails-{eg}" d="{" ".join(td)}" fill="none" stroke="#9C8468" stroke-width="0.60"/>')
        out.extend(hds + ["      </g>"])
    elif gs == "slab":
        sy = r.y2 - 9.5
        out.extend([f'      <g id="motif-group-{eg}" class="compartment-slab">', f'        <path id="motif-slab-{eg}" d="{_bot_rounded_rect_path(r.x+ins, sy, max(2.0, r.w-2*ins), max(2.0, 9.5-ins), 4.5)}" fill="{_esc(g.header_bg)}" stroke="none"/>', f'        <line id="motif-surf-{eg}" x1="{_f(r.x+ins)}" y1="{_f(sy)}" x2="{_f(r.x2-ins)}" y2="{_f(sy)}" stroke="{_esc(g.stroke)}" stroke-width="0.85"/>'])
        sx = r.x + 7.0
        while sx <= r.x2 - 7.0:
            out.append(f'        <circle cx="{_f(sx)}" cy="{_f(sy+3.0)}" r="1.25" fill="{_esc(g.stroke)}" fill-opacity="0.45" stroke="none"/>')
            if sx + 4.0 <= r.x2 - 7.0:
                out.append(f'        <circle cx="{_f(sx+4.0)}" cy="{_f(sy+6.5)}" r="1.25" fill="{_esc(g.stroke)}" fill-opacity="0.28" stroke="none"/>')
            sx += 8.0
        out.append("      </g>")
    out.append(f'      <rect id="box-group-{eg}" x="{_f(r.x)}" y="{_f(r.y)}" width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(rx)}" ry="{_f(rx)}" fill="none" stroke="{_esc(bs)}" stroke-width="{bw}"{bd}/>')
    lh = g.font_size * 1.25; y0 = (hr.y + 1.5 if gs == "nucleus" else hr.y) + (hr.h - len(g.label_lines)*lh)*0.5 + g.font_size*0.85
    hx, ha = (hr.x2-8.5, "end") if g.header_align == "end" else ((hr.cx, "middle") if g.header_align == "middle" else (hr.x+8.5, "start"))
    out.extend(["      " + _render_multiline_text(f"label-group-{g.spec.id}", g.label_lines, hx, y0, lh, font_stack, g.font_size, htc, anchor=ha, all_bold=True, css_class="group-label"), "    </g>"])
    return out

def _render_node(n: PlacedNode, font_stack: str) -> list[str]:
    en, r = _esc(n.spec.id), n.rect
    sh, pr = (getattr(n, "shape", "rect") or "rect").lower(), (getattr(n, "ptm", "") or "").strip()
    qa = f' data-qty="{_f(n.spec.qty)}"' if n.spec.qty is not None else ""
    sa = (f' data-shape="{_esc(sh)}"' if sh != "rect" else "") + (f' data-ptm="{_esc(pr)}"' if pr else "")
    fls = f'fill="{_esc(n.fill)}" stroke="{_esc(n.stroke)}" stroke-width="1.05"'
    if sh == "ellipse": se = f'      <ellipse id="shape-node-{en}" cx="{_f(r.cx)}" cy="{_f(r.cy)}" rx="{_f(r.w*0.5)}" ry="{_f(r.h*0.5)}" {fls}/>'
    elif sh == "diamond": se = f'      <polygon id="shape-node-{en}" points="{_f(r.cx)},{_f(r.y)} {_f(r.x2)},{_f(r.cy)} {_f(r.cx)},{_f(r.y2)} {_f(r.x)},{_f(r.cy)}" {fls} stroke-linejoin="round"/>'
    elif sh == "hexagon":
        ch = min(9.0, r.w*0.16, r.h*0.46)
        se = f'      <polygon id="shape-node-{en}" points="{_f(r.x+ch)},{_f(r.y)} {_f(r.x2-ch)},{_f(r.y)} {_f(r.x2)},{_f(r.cy)} {_f(r.x2-ch)},{_f(r.y2)} {_f(r.x+ch)},{_f(r.y2)} {_f(r.x)},{_f(r.cy)}" {fls} stroke-linejoin="round"/>'
    else:
        rr = min(r.h*0.5, r.w*0.45) if sh == "pill" else n.rx
        se = f'      <rect id="shape-node-{en}" x="{_f(r.x)}" y="{_f(r.y)}" width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(rr)}" ry="{_f(rr)}" {fls}/>'
    out = [f'    <g id="node-{en}" class="node" data-kind="node" data-node-id="{en}" data-type="{_esc(n.spec.ntype)}" data-in="{_esc(n.spec.group or "")}" data-label="{_esc(n.spec.label)}" data-sources="{_esc(",".join(n.spec.sources))}"{qa}{sa}>', se]
    ab = n.show_accent_bar and sh == "rect"
    if ab: out.append(f'      <rect id="accent-node-{en}" x="{_f(r.x+0.8)}" y="{_f(r.y+2.6)}" width="2.80" height="{_f(max(2.0, r.h-5.2))}" rx="1.20" ry="1.20" fill="{_esc(n.accent)}" stroke="none"/>')
    y0 = r.y + (r.h - len(n.lines)*n.line_height)*0.5 + n.font_size*0.85
    out.append("      " + _render_multiline_text(f"label-node-{n.spec.id}", n.lines, r.cx+(1.4 if ab else 0.0), y0, n.line_height, font_stack, n.font_size, n.text_color, anchor="middle", first_bold=True, bold_lines=getattr(n, "title_line_count", 1), detail_font_size=n.detail_font_size, css_class="node-label"))
    if pr:
        bh = 9.4; bxr = (r.cx+r.w*0.30) if sh == "diamond" else (r.x2-(6.0 if sh in ("ellipse", "pill", "hexagon") else 2.5))
        tgs = [t.strip() for t in re.split(r"[,;|]+", pr) if t.strip()][:4]
        raw_w = [max(10.5, len(tg)*3.8+5.2) for tg in tgs]
        gap_p = 2.5
        tot_raw = sum(raw_w) + gap_p * max(0, len(tgs) - 1)
        sc_p = min(1.0, max(12.0, bxr - (r.x + 2.0)) / max(1.0, tot_raw))
        bx = bxr - tot_raw * sc_p
        for bi, (tg, rw_) in enumerate(zip(tgs, raw_w)):
            bf, bs, bt = _PTM_BADGE_STYLES.get(tg.lower(), ("#F1F5F9", "#475569", "#1E293B")); bw = rw_*sc_p
            byt = _ptm_rim_y(r, sh, bx + bw * 0.5, bh)
            out.append(f'      <g id="ptm-badge-{en}-{bi}" class="ptm-badge"><rect id="ptm-bg-{en}-{bi}" x="{_f(bx)}" y="{_f(byt)}" width="{_f(bw)}" height="{_f(bh)}" rx="{_f(bh*0.5)}" ry="{_f(bh*0.5)}" fill="{bf}" stroke="{bs}" stroke-width="0.65"/><text id="ptm-lbl-{en}-{bi}" x="{_f(bx+bw*0.5)}" y="{_f(byt+bh*0.72)}" font-family="{_esc(font_stack)}" font-size="{_f(max(4.6, 5.8*sc_p))}" font-weight="700" fill="{bt}" text-anchor="middle">{_esc(tg)}</text></g>')
            bx += bw + gap_p * sc_p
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
    dash_attr = f' stroke-dasharray="{_esc(e.dash)}"' if e.dash else ""
    ge_t = f'path id="line-rel-{_esc(eid)}" class="edge-line" d="{_polyline_to_rounded_path(line_pts, 6.0)}"' if len(line_pts) >= 3 else f'polyline id="line-rel-{_esc(eid)}" class="edge-line" points="{" ".join(f"{_f(x)},{_f(y)}" for x, y in line_pts)}"'
    geom_el = f'      <{ge_t} fill="none" stroke="{_esc(e.stroke)}" stroke-width="{_f(e.stroke_width)}"{dash_attr} stroke-linecap="round" stroke-linejoin="round"/>'

    out = [
        f'    <g id="rel-{_esc(eid)}" class="relation" data-kind="edge" '
        f'data-edge-id="{_esc(eid)}" data-from="{_esc(e.spec.src)}" '
        f'data-to="{_esc(e.spec.dst)}" data-op="{_esc(op)}" '
        f'data-basis="{_esc(e.spec.basis)}" data-verb="{_esc(e.spec.verb)}" '
        f'data-start="{_f(p_start[0])},{_f(p_start[1])}" data-end="{_f(p_end[0])},{_f(p_end[1])}" '
        f'data-sources="{_esc(src_attr)}">',
        geom_el,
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
        # Offset binding dots cleanly tangent outside node borders (M2)
        sd_out = _unit_vec(pts[0], pts[1])
        ed_in = _unit_vec(pts[-1], pts[-2])
        ba = (p_start[0] + sd_out[0] * 2.0, p_start[1] + sd_out[1] * 2.0)
        bb = (p_end[0] + ed_in[0] * 2.0, p_end[1] + ed_in[1] * 2.0)
        out.append(
            f'      <circle id="head-rel-{_esc(eid)}-a" class="edge-head head-bind" '
            f'data-head="bind" cx="{_f(ba[0])}" cy="{_f(ba[1])}" r="2.00" '
            f'fill="{_esc(e.stroke)}" stroke="none"/>'
        )
        out.append(
            f'      <circle id="head-rel-{_esc(eid)}-b" class="edge-head head-bind" '
            f'data-head="bind" cx="{_f(bb[0])}" cy="{_f(bb[1])}" r="2.00" '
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

    # Edge label inside the SAME relation group (borderless CNS white halo)
    if e.label_lines and e.label_rect is not None:
        lr = e.label_rect
        out.append(
            f'      <rect id="labelbg-rel-{_esc(eid)}" x="{_f(lr.x)}" y="{_f(lr.y)}" '
            f'width="{_f(lr.w)}" height="{_f(lr.h)}" rx="2.00" ry="2.00" '
            f'fill="#FFFFFF" fill-opacity="0.92" stroke="none"/>'
        )
        lh = e.label_font_size * 1.22
        y0 = lr.y + (lr.h - len(e.label_lines) * lh) * 0.5 + e.label_font_size * 0.85
        out.append(
            "      "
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

    out.append("    </g>")
    return out


def _render_legend(layout: FigureLayout, font_stack: str) -> list[str]:
    if layout.legend_rect is None or not layout.legend_items:
        return []
    lr = layout.legend_rect
    font_sz = 6.6 if layout.width_mm <= 105.0 else 7.2
    out = [
        '    <g id="legend-grammar" class="legend" data-kind="legend">',
        f'      <rect id="box-legend-grammar" x="{_f(lr.x)}" y="{_f(lr.y)}" '
        f'width="{_f(lr.w)}" height="{_f(lr.h)}" rx="2.00" ry="2.00" '
        f'fill="#FFFFFF" fill-opacity="0.0" stroke="none"/>',
        f'      <line id="rule-legend-grammar" x1="{_f(lr.x + 2.0)}" y1="{_f(lr.y + 0.5)}" '
        f'x2="{_f(lr.x2 - 2.0)}" y2="{_f(lr.y + 0.5)}" stroke="#E2E8F0" stroke-width="0.60"/>',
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
        elif item.kind == "swatch_title":
            out.append(
                "      "
                + _render_multiline_text(
                    f"legend-fill-title-{idx}",
                    [item.label],
                    r.x,
                    ym + font_sz * 0.34,
                    font_sz * 1.2,
                    font_stack,
                    font_sz,
                    "#475569",
                    anchor="start",
                    all_bold=True,
                    css_class="legend-label",
                )
            )
            continue
        elif item.kind == "swatch":
            sw_fill = getattr(item, "fill", "") or "#F1F5F9"
            out.append(
                f'      <rect id="legend-swatch-fill-{idx}" x="{_f(r.x + 1.0)}" y="{_f(ym - 3.6)}" '
                f'width="8.50" height="7.20" rx="1.50" fill="{_esc(sw_fill)}" stroke="{_esc(item.stroke)}" stroke-width="0.90"/>'
            )
            tx = r.x + 12.5
        else:
            out.append(
                f'      <rect id="legend-badge-{idx}" x="{_f(r.x + 0.5)}" y="{_f(ym - 4.4)}" '
                f'width="19.50" height="8.80" rx="2.20" fill="#F1F5F9" stroke="#94A3B8" stroke-width="0.55"/>'
            )
            out.append(
                f'      <text id="legend-badge-lbl-{idx}" x="{_f(r.x + 10.25)}" y="{_f(ym + 2.0)}" '
                f'font-family="{_esc(font_stack)}" font-size="5.20" font-weight="700" fill="#334155" text-anchor="middle">LOF</text>'
            )
            tx = r.x + 23.0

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
            f'fill="#FFFFFF" stroke="none"/>'
        )
    lines.append("  </g>")

    # Layer 2: Groups (compartments / stages)
    lines.append('  <g id="layer-groups">')
    for g in layout.groups:
        m_rects = [n.rect for n in layout.nodes if n.spec.group == g.spec.id]
        lines.extend(_render_group(g, font_stack, m_rects))
    lines.append("  </g>")

    # Layer 3: Nodes (drawn before edges so arrowheads and edge labels stay crisp on top)
    lines.append('  <g id="layer-nodes">')
    for n in layout.nodes:
        lines.extend(_render_node(n, font_stack))
    lines.append("  </g>")

    # Layer 4: Edges (one group per relation holding line + explicit head + label)
    lines.append('  <g id="layer-edges">')
    for e in layout.edges:
        lines.extend(_render_edge(e, font_stack))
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

"""Deterministic layered SVG writer for figkit (W1, AC3, P2, P3, P20/P21 CNS editorial standard).

Guarantees:
- Byte-identical SVG output across runs (no timestamps, fixed formatting, stable order).
- Explicit layers: background, groups, nodes, edges, panels, annotations.
- Open-canvas multi-panel presentation (no web-dashboard card frames around panels).
- Group borders drawn ON TOP of subtle whisper-tint headers so rounded corners stay crisp (P3).
- Editorial warm-stone phospholipid bilayer rendering for `style=membrane` / `bilayer`.
- Real typographic subscripts & superscripts for chemical formulas (including parenthesized
  stoichiometry like Ni(OH)x / Ni(OH)2 / (NH4)2S2O8 and ion charges like NO3- / NO2- / Ca2+ / SO42-),
  italic stoichiometric variables (x, y, z, n), solid typographic arrows (-> -> →),
  physical symbols, unit exponents, and explicit `_{...}`/`^{...}` markup.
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

from . import MEMBRANE_STYLE
from .icons import (
    catalyst_palette_for_group,
    has_explicit_stage_prefix,
    lighten_hex,
    mix_hex,
    render_catalyst_lattice_motif,
    render_membrane_bilayer_motif,
    render_mitochondria_motif,
    render_node_icon_svg,
    render_nucleus_motif,
    render_workflow_stage_badge,
)
from .layout import FigureLayout, LegendItem, PlacedEdge, PlacedGroup, PlacedNode, PlacedPanel, Rect, measure_text_pt

# Valid IUPAC element symbols (two-letter first so greedy matching prefers e.g. Sn, Ti, Pb over S, T, P)
_ELEMENTS_2 = (
    "He|Li|Be|Ne|Na|Mg|Al|Si|Cl|Ar|Ca|Sc|Ti|Cr|Mn|Fe|Co|Ni|Cu|Zn|Ga|Ge|As|Se|Br|Kr|"
    "Rb|Sr|Zr|Nb|Mo|Tc|Ru|Rh|Pd|Ag|Cd|In|Sn|Sb|Te|Xe|Cs|Ba|La|Ce|Pr|Nd|Pm|Sm|Eu|Gd|"
    "Tb|Dy|Ho|Er|Tm|Yb|Lu|Hf|Ta|Re|Os|Ir|Pt|Au|Hg|Tl|Pb|Bi|Po|At|Rn|Fr|Ra|Ac|Th|Pa|Np|Pu"
)
_ELEMENTS_1 = "H|D|B|C|N|O|F|P|S|K|V|Y|I|W|U"
_ELEM_ATOM = rf"(?:{_ELEMENTS_2}|{_ELEMENTS_1})"
_STOICH_PAT = r"(?:\d+(?:\.\d+)?(?:[+-−][xyzδ])?|[xyznδ])"
_CHEM_UNIT_RE = re.compile(
    rf"(?:\((?:{_ELEM_ATOM}(?:{_STOICH_PAT})?)+?\)|{_ELEM_ATOM})({_STOICH_PAT})?"
)
_TWO_LETTER_METAL_OR_HALIDE = {
    "Li", "Na", "Mg", "Al", "Si", "Cl", "Ca", "Sc", "Ti", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn",
    "Ga", "Ge", "Se", "Br", "Rb", "Sr", "Zr", "Nb", "Mo", "Ru", "Rh", "Pd", "Ag", "Cd", "Sn", "Sb",
    "Te", "Cs", "Ba", "La", "Ce", "Pr", "Nd", "Sm", "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb",
    "Lu", "Hf", "Ta", "Re", "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb", "Bi",
}

# Common unambiguous 1-digit-group inorganic/organic formulas (excludes gene acronyms like CDH1, PHF2, STAT3)
_KNOWN_CHEM_FORMULAS = {
    "H2", "D2", "O2", "N2", "F2", "Cl2", "Br2", "I2",
    "CO2", "H2O", "D2O", "NH3", "ND3", "CH4", "NO2", "SO2", "SO3", "NO3", "PO4", "CO3", "SO4",
    "NOx", "SOx", "NHx", "CHx", "CH2", "CH3", "NH2", "NH4", "OH2", "HCO3", "H2PO4", "HPO4", "HSO4",
    "SnO2", "TiO2", "SiO2", "ZnO2", "ZrO2", "MnO2", "RuO2", "IrO2", "CeO2", "WO3", "MoO3", "V2O5",
    "PbI2", "PbI3", "MAPbI3", "FAPbI3", "CsPbI3", "CsPbBr3",
    "Cu2O", "Ag2O", "MoS2", "WS2", "MoSe2", "WSe2", "Cu2S", "FeS2", "Fe2O3", "Fe3O4", "Al2O3", "Co3O4",
    "CaCO3", "NaHCO3", "KHCO3", "Na2CO3", "K2CO3", "Na2SO4", "H2SO4", "HNO3", "H3PO4", "H2O2",
    "BaH2", "NH4Cl", "NiCl2", "CuCl2", "FeCl3", "MgCl2", "CaCl2",
    "CH3OH", "CH3COOH", "CH3COO", "NH2OH", "H3O", "N2O", "H2S", "SF6", "BF4", "PF6", "CH3CN",
}

# Biological / channel / viral / protein identifiers that resemble inorganic formulas (must stay baseline!)
_BIO_FORMULA_GUARD_RE = re.compile(
    r"^(?:CoV\d+|NaV\d+(?:\.\d+)?|CaV\d+(?:\.\d+)?|KV\d+(?:\.\d+)?|ClC\d+|BCl\d+|ZnF\d+|(?:CuZn|Fe|Mn)?SOD\d+|CaBP\d+|CoIP\d+|CD\d+[A-Za-z]?|PD\d+|H\d+K\d+(?:me\d*|ac)?)$"
)
_RANGE_PREV_WORDS = frozenset({
    "day", "days", "week", "weeks", "month", "months", "year", "years",
    "page", "pages", "pp", "fig", "figure", "table", "lane", "lanes",
    "sample", "samples", "step", "stage", "group", "clone", "line", "age", "ages", "grade", "p", "n",
})
_CLASS_PREV_WORDS = frozenset({
    "type", "class", "vitamin", "vit", "group", "grade", "stage", "phase", "factor",
    "family", "subfamily", "subtype", "isoform", "panel", "figure", "fig", "table",
    "lane", "clone", "strain", "patient", "cohort", "sample", "arm", "case", "tier",
    "section", "part", "appendix", "box", "block", "well", "plate", "column", "row",
    "channel", "complex", "subunit", "chain", "region", "zone", "site",
    "hla", "mhc", "apo", "apolipoprotein", "collagen", "interferon", "ifn",
    "hepatitis", "influenza", "annexin", "cathepsin", "cyclin", "laminin", "myosin",
    "tubulin", "keratin", "histone", "caspase", "protein", "kinase", "receptor",
    "antibody", "series", "model", "version", "format", "formula", "variant",
})

# Element/simple-radical bases valid directly before an ionic charge (e.g. H+, OH-, Ca2+, Fe3+, Zr4+, La3+, Cl-, N3-)
_ION_SIMPLE_BASES = {
    "H", "D", "Li", "Na", "K", "Rb", "Cs", "Be", "Mg", "Ca", "Sr", "Ba", "Al",
    "Sc", "Y", "La", "Ce", "Nd", "Eu", "Gd", "Yb", "Ti", "Zr", "Hf", "V", "Nb", "Ta",
    "Cr", "Mo", "W", "Mn", "Fe", "Ru", "Os", "Co", "Rh", "Ir", "Ni", "Pd", "Pt", "Cu", "Ag", "Au",
    "Zn", "Cd", "Hg", "Ga", "In", "Si", "Ge", "Sn", "Pb", "Sb", "Bi", "Te",
    "F", "Cl", "Br", "I", "O", "S", "N", "P", "OH", "OD", "CN", "SH", "CO", "NO", "e", "h",
}

# Physically valid unit exponents only (guards amino-acid residues like K63, K158, K48, S6 from superscripting!)
_UNIT_EXP_RE = re.compile(
    r"^(?:(cm|mm|nm|μm|um|m|s|Å)([-−][1-4]|[23])|(min|h|L|mL|mol|mmol|μmol|K|g|mg|kg|V|A|W)([-−][1-4]))$"
)


def _match_unit_exp(tok: str) -> Optional[tuple[str, str]]:
    m = _UNIT_EXP_RE.match(tok)
    if not m:
        return None
    if m.group(1) is not None:
        return m.group(1), m.group(2)
    return m.group(3), m.group(4)
_EXPLICIT_SCRIPT_RE = re.compile(r"([_^])\{([^}]+)\}")


def _f(v: float) -> str:
    if abs(v) < 0.005:
        v = 0.0
    return f"{v:.2f}"


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def _font_stack(primary: str, *, has_cjk: bool = False) -> str:
    p = (primary or "Arial").strip()
    # TrueType CJK fonts precede OTF Noto Sans CJK SC so Chromium emits compact TrueType PDFs instead of Type3 glyph blobs
    cjk_tail = ", WenQuanYi Zen Hei, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, Noto Sans SC" if has_cjk else ""
    if p.lower() in ("arial", "helvetica", "liberation sans", "dejavu sans", "sans-serif"):
        return f"Arial, Liberation Sans, Helvetica, DejaVu Sans{cjk_tail}, sans-serif"
    return f"{p}, Arial, Liberation Sans, Helvetica, DejaVu Sans{cjk_tail}, sans-serif"


def _normalize_inline_arrows(text: str) -> str:
    """Convert raw ASCII inline arrows (->, -->, <->, =>) into clean solid typographic Unicode arrows."""
    if not text or ("-" not in text and "=" not in text):
        return text
    s = re.sub(r"(?:^|(?<=[\s(\[]))<->(?=$|[\s)\],;:])", "↔", text)
    s = re.sub(r"(?:^|(?<=[\s(\[]))(?:-->|->)(?=$|[\s)\],;:])", "→", s)
    s = re.sub(r"(?:^|(?<=[\s(\[]))=>(?=$|[\s)\],;:])", "⇒", s)
    return s


def _is_chemical_formula_part(part: str) -> bool:
    """Return True only when `part` is a real chemical formula, never a gene/protein ID."""
    if not part or len(part) < 2:
        return False
    # Strip optional leading/trailing adsorption asterisk (*CHx, COH*)
    core = part.strip("*")
    if not core:
        return False
    # Check curated chemical whitelist FIRST so HCO3, HNO3, HPO4, HSO4, KHCO3, MAPbI3, FAPbI3 are never rejected!
    if core in _KNOWN_CHEM_FORMULAS:
        return True
    # Protect biological / viral / ion-channel IDs (CoV2, NaV1.5, CaV1.2, KV1.3, ClC2, BCl2, ZnF2, CDn, PDn)
    if _BIO_FORMULA_GUARD_RE.match(core):
        return False
    # Reject all-caps 3+ letter acronyms with trailing digits (CDH1, PHF2, STAT3, PI3K, DUSP3, AMPK, LUAD, GPX4)
    if re.match(r"^[A-Z]{3,}\d+[A-Z]?$", core):
        return False
    # Reject site codes like S655, T172, K9, Cys66
    if re.match(r"^[A-Z]\d{2,}$", core):
        return False

    pos = 0
    elem_count = 0
    sub_count = 0
    has_paren_group = False
    has_two_letter_metal = False
    has_decimal_or_var = False
    first_sub_val = 0
    while pos < len(core):
        m = _CHEM_UNIT_RE.match(core, pos)
        if not m or m.end() == pos:
            return False
        token_full = m.group(0)
        if token_full.startswith("("):
            has_paren_group = True
        sub = m.group(1) or ""
        elem_body = token_full[: len(token_full) - len(sub)] if sub else token_full
        if elem_body in _TWO_LETTER_METAL_OR_HALIDE:
            has_two_letter_metal = True
        elem_count += 1
        if sub:
            if sub.isdigit():
                iv = int(sub)
                if iv > 20:
                    return False
                if sub_count == 0:
                    first_sub_val = iv
            elif "." in sub or any(ch in sub for ch in ("x", "y", "z", "n", "δ", "+", "-", "−")):
                has_decimal_or_var = True
            sub_count += 1
        pos = m.end()

    if sub_count == 0:
        return False
    # Parenthesized stoichiometric compounds like Ni(OH)x, Ni(OH)2, Co(OH)2, Ba(NH2)2, (NH4)2S2O8
    if has_paren_group and elem_count >= 2:
        return True
    # Multi-stoichiometry or decimal/variable stoichiometry formulas (Na0.7La0.7Zr0.3Cl4, Na1-xLa1-xZrxCl4, Fe2O3, H2SO4)
    if sub_count >= 2 or (has_decimal_or_var and elem_count >= 2):
        return True
    # Multi-element inorganic compounds containing a 2-letter metal/halide (NaLaCl4, NaCrO2, Na2Sn, ZrCl4, BaTiO3)
    if has_two_letter_metal and (elem_count >= 3 or (elem_count == 2 and 2 <= first_sub_val <= 12)):
        return True
    # Single-stoichiometry formulas must be in the curated chemical whitelist
    return core in _KNOWN_CHEM_FORMULAS


def _split_chemical_part(part: str) -> list[tuple[str, str]]:
    """Split a verified chemical formula (with optional * adsorption site & parenthesized groups) into styled runs."""
    runs: list[tuple[str, str]] = []
    if part.startswith("*"):
        runs.append(("*", "sup"))
        part = part[1:]
    trailing_star = part.endswith("*")
    if trailing_star:
        part = part[:-1]

    pos = 0
    # Handle hybrid organic-inorganic perovskite cations MA/FA (MAPbI3 -> MAPbI₃, FAPbI3 -> FAPbI₃)
    if part.startswith(("MA", "FA")) and len(part) >= 5 and _CHEM_UNIT_RE.match(part, 2):
        runs.append((part[:2], ""))
        pos = 2
    while pos < len(part):
        m = _CHEM_UNIT_RE.match(part, pos)
        if not m:
            runs.append((part[pos:], ""))
            break
        full = m.group(0)
        sub = m.group(1) or ""
        unit_body = full[: len(full) - len(sub)] if sub else full
        if unit_body.startswith("(") and unit_body.endswith(")"):
            # Recursively format stoichiometric subscripts inside parentheses, e.g. (NH4)2 -> (NH₄)₂
            inner = unit_body[1:-1]
            runs.append(("(", ""))
            runs.extend(_split_chemical_part(inner))
            runs.append((")", ""))
        elif unit_body:
            runs.append((unit_body, ""))
        if sub:
            runs.append((sub, "sub"))
        pos = m.end()

    if trailing_star:
        runs.append(("*", "sup"))
    return runs


def _split_ion_token(body: str) -> Optional[list[tuple[str, str]]]:
    """Recognize ionic species (NO3-, NO2-, NOx-, NH4+, OH-, H+, Ca2+, Fe3+, SO42-, e-, h+) cleanly."""
    if not body or body[-1] not in ("+", "-", "−"):
        return None
    sign_disp = "−" if body[-1] in ("-", "−") else "+"
    prefix = body[:-1]
    if not prefix:
        return None
    # 1) Partial charge species: Auδ+, Cuδ+, Niδ+, Oδ-, Ptδ+, Feδ+, Coδ+, Tiδ+
    m_delta = re.match(r"^([A-Z][a-z]?)([δΔ])([+-−])$", body)
    if m_delta and m_delta.group(1) in _ION_SIMPLE_BASES:
        return [(m_delta.group(1), ""), (f"{m_delta.group(2)}{sign_disp}", "sup")]
    # 2) Single-charge verified chemical formula or ion base: NO3-, NO2-, O2-, NH4+, NOx-, OH-, H+, Cl-, e-, h+
    if prefix in _ION_SIMPLE_BASES:
        return [(prefix, ""), (sign_disp, "sup")]
    if _is_chemical_formula_part(prefix):
        return _split_chemical_part(prefix) + [(sign_disp, "sup")]
    # 3) Multi-charge ion (2+, 3+, 2-, 3-, 4+): Ca2+, Fe3+, Cu2+, SO42-, CO32-, PO43-, N3-
    m_mc = re.match(r"^(.+?)([2-4])$", prefix)
    if m_mc:
        base, mag = m_mc.group(1), m_mc.group(2)
        if base in _ION_SIMPLE_BASES:
            return [(base, ""), (f"{mag}{sign_disp}", "sup")]
        if _is_chemical_formula_part(base):
            return _split_chemical_part(base) + [(f"{mag}{sign_disp}", "sup")]
    return None


def _strip_outer_punctuation(chunk: str) -> tuple[str, str, str]:
    """Strip outer punctuation while preserving balanced chemical parentheses like (NH4)2SO4 or Ni(OH)2."""
    lead = ""
    trail = ""
    s = chunk
    while s and s[0] in "[{":
        lead += s[0]
        s = s[1:]
    while s and s[-1] in "]};:,.":
        trail = s[-1] + trail
        s = s[:-1]
    # Strip outer '(' / ')' only when unbalanced or wrapping the entire token symmetrically (not (NH4)2SO4)
    while s.startswith("(") and (s.count("(") > s.count(")")):
        lead += "("
        s = s[1:]
    while s.endswith(")") and (s.count(")") > s.count("(")):
        trail = ")" + trail
        s = s[:-1]
    # Also peel symmetric outer (...) if the inner text is NOT a parenthesized group with trailing stoichiometry
    while s.startswith("(") and s.endswith(")") and len(s) >= 3:
        # Check whether the leading '(' closes ONLY at the final ')'
        depth = 0
        closes_at_end = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(s) - 1:
                    closes_at_end = False
                    break
        if closes_at_end:
            lead += "("
            trail = ")" + trail
            s = s[1:-1]
        else:
            break
    return lead, s, trail


def _tokenize_sci_scripts(text: str) -> list[tuple[str, str]]:
    """Split a line of text into (substring, script) runs ('', 'sub', or 'sup').

    Converts inline ASCII arrows (->, <->, =>) to solid typographic arrows and renders
    chemical formulas (incl. Ni(OH)x, Ni(OH)2, (NH4)2S2O8), ion charges (NO3-, NO2-, Ca2+, SO42-),
    physical symbols (Eg), unit exponents (cm-2, min-1), adsorption stars (COH*, *CHx),
    carrier charges (e-, h+), and explicit `_{...}`/`^{...}` markup cleanly.
    """
    if not text:
        return [("", "")]

    norm = _normalize_inline_arrows(text)

    # 1. Handle explicit _{...} / ^{...} segments first
    if "_{" in norm or "^{" in norm:
        out: list[tuple[str, str]] = []
        last = 0
        for m in _EXPLICIT_SCRIPT_RE.finditer(norm):
            if m.start() > last:
                out.extend(_tokenize_plain_sci(norm[last : m.start()]))
            out.append((m.group(2), "sub" if m.group(1) == "_" else "sup"))
            last = m.end()
        if last < len(norm):
            out.extend(_tokenize_plain_sci(norm[last:]))
        return _merge_runs(out)

    return _merge_runs(_tokenize_plain_sci(norm))


def _tokenize_single_chem_or_plain(tok: str) -> list[tuple[str, str]]:
    """Tokenize one slash/hyphen-free scientific atom (ion, formula, reaction shorthand, unbraced sub/sup, or plain)."""
    if not tok:
        return []
    mu = _match_unit_exp(tok)
    if mu is not None:
        return [(mu[0], ""), (mu[1], "sup")]
    # Electrocatalytic reaction acronyms (eNO3RR, CO2RR, NO3RR, NO2RR)
    m_rr = re.match(r"^(e?)([A-Z][a-z]?(?:[A-Z][a-z]?)?)(\d+)(RR)$", tok)
    if m_rr and _is_chemical_formula_part(m_rr.group(2) + m_rr.group(3)):
        return [
            (m_rr.group(1) + m_rr.group(2), ""),
            (m_rr.group(3), "sub"),
            (m_rr.group(4), ""),
        ]
    # Solvation shells like K+(H2O)n, Na+(H2O)n, Li+(H2O)x
    m_solv = re.match(r"^([A-Z][a-z]?)(\d?[+-])(\(.+\))(\d+|[xyzn])$", tok)
    if m_solv and m_solv.group(1) in _ION_SIMPLE_BASES:
        sign_s = m_solv.group(2).replace("-", "−")
        inner_runs = _split_chemical_part(m_solv.group(3)[1:-1])
        return [(m_solv.group(1), ""), (sign_s, "sup"), ("(", "")] + inner_runs + [(")", ""), (m_solv.group(4), "sub")]
    # MXene termination shorthand like Ti3C2Tx
    m_mx = re.match(r"^([A-Z][a-z]?\d+[A-Z][a-z]?\d+)(T)([xyzn])$", tok)
    if m_mx:
        return _split_chemical_part(m_mx.group(1)) + [("T", ""), (m_mx.group(3), "sub")]
    # Unbraced caret superscripts (10^4, 10^-3, R^2, DAAO^H2B) and underscore subscripts (H_ad, P_m, j_NH3)
    m_sup = re.match(r"^([A-Za-z0-9]+)\^([+-−]?\d+|[A-Za-z0-9+−\-]{1,5})$", tok)
    if m_sup:
        return [(m_sup.group(1), ""), (m_sup.group(2).replace("-", "−"), "sup")]
    m_sub = re.match(r"^([A-Za-z]{1,4})_([A-Za-z0-9]{1,5})$", tok)
    if m_sub and m_sub.group(1).lower() not in ("is", "in", "of", "by", "to", "at", "on", "no", "as", "or", "an", "if", "the", "for", "per", "and", "not"):
        return [(m_sub.group(1), ""), (m_sub.group(2), "sub")]
    ion = _split_ion_token(tok)
    if ion is not None:
        return ion
    if re.match(r"^Eg(=.*)?$", tok):
        out = [("E", ""), ("g", "sub")]
        if len(tok) > 2:
            out.append((tok[2:], ""))
        return out
    if re.match(r"^Ea(=.*)?$", tok):
        out = [("E", ""), ("a", "sub")]
        if len(tok) > 2:
            out.append((tok[2:], ""))
        return out
    if re.match(r"^σRT(=.*)?$", tok):
        out = [("σ", ""), ("RT", "sub")]
        if len(tok) > 3:
            out.append((tok[3:], ""))
        return out
    m_pow10 = re.match(r"^10([-−][1-9])$", tok)
    if m_pow10:
        return [("10", ""), (m_pow10.group(1).replace("-", "−"), "sup")]
    if tok.endswith("*") and len(tok) >= 2 and tok[:-1].isalpha():
        return [(tok[:-1], ""), ("*", "sup")]
    if tok.startswith("*") and len(tok) >= 2 and _is_chemical_formula_part(tok):
        return _split_chemical_part(tok)
    if _is_chemical_formula_part(tok):
        return _split_chemical_part(tok)
    return [(tok, "")]


def _tokenize_plain_sci(text: str) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    # Split whitespace AND CJK <-> non-CJK transitions so embedded formulas in Chinese text (e.g. "抑制H2O2产生") format cleanly!
    raw_pieces = re.split(r"(\s+|[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+)", text)
    prev_word = ""
    for chunk in raw_pieces:
        if not chunk:
            continue
        if chunk.isspace() or ("\u4e00" <= chunk[0] <= "\u9fff") or ("\u3000" <= chunk[0] <= "\u303f") or ("\uff00" <= chunk[0] <= "\uffef"):
            runs.append((chunk, ""))
            if not chunk.isspace():
                prev_word = ""
            continue

        lead, body, trail = _strip_outer_punctuation(chunk)
        if lead:
            runs.append((lead, ""))
        if not body:
            if trail:
                runs.append((trail, ""))
            continue

        prev_low = prev_word.lower()
        # 0) Special reaction-hyphen token eNO3-RR / NO3-RR / NO2-RR -> eNO₃⁻RR / NO₃⁻RR
        m_ion_rr = re.match(r"^(e?)([A-Z][a-z]?(?:[A-Z][a-z]?)?)(\d+)(-|−)(RR)$", body)
        if m_ion_rr and _is_chemical_formula_part(m_ion_rr.group(2) + m_ion_rr.group(3)):
            runs.extend([
                (m_ion_rr.group(1) + m_ion_rr.group(2), ""),
                (m_ion_rr.group(3), "sub"),
                ("−", "sup"),
                (m_ion_rr.group(5), ""),
            ])
            if trail:
                runs.append((trail, ""))
            prev_word = body
            continue

        # 0b) Middle-dot / dot-operator compound units (e.g. W·m-2, mA·cm-2, S⋅m-1)
        if ("·" in body or "⋅" in body) and not _is_chemical_formula_part(body):
            dot_parts = re.split(r"([·⋅])", body)
            for dp in dot_parts:
                if not dp:
                    continue
                if dp in ("·", "⋅"):
                    runs.append((dp, ""))
                else:
                    runs.extend(_tokenize_single_chem_or_plain(dp))
            if trail:
                runs.append((trail, ""))
            prev_word = body
            continue

        # 0c) Compact scientific notation with multiplication sign (e.g. 1×10-5, 2.5×10-4)
        m_sci_mul = re.match(r"^(\d+(?:\.\d+)?[×x]10)([-−]\d{1,2})$", body)
        if m_sci_mul:
            runs.extend([(m_sci_mul.group(1), ""), (m_sci_mul.group(2).replace("-", "−"), "sup")])
            if trail:
                runs.append((trail, ""))
            prev_word = body
            continue

        # 1) Whole-token match first (unit exponent, ion like NO3-/Ca2+/Auδ+/e-/h+, bandgap Eg, formula like Ni(OH)x)
        mu = _match_unit_exp(body)
        if mu is not None and re.match(r"^[AKVWsghm][-−][1-4]$", body) and prev_low in _CLASS_PREV_WORDS:
            mu = None  # Guard "Type A-1", "Vitamin K-1", "Class V-2" from superscripting!
        if mu is not None:
            runs.append((mu[0], ""))
            runs.append((mu[1], "sup"))
        elif body in ("e-", "e−"):
            runs.append(("e", ""))
            runs.append((body[1:], "sup"))
        elif body == "h+":
            runs.append(("h", ""))
            runs.append(("+", "sup"))
        elif _split_ion_token(body) is not None:
            runs.extend(_split_ion_token(body) or [])
        elif _is_chemical_formula_part(body):
            runs.extend(_split_chemical_part(body))
        elif re.match(r"^10([-−][1-9])$", body) and prev_low not in _RANGE_PREV_WORDS:
            runs.extend([("10", ""), (body[2:].replace("-", "−"), "sup")])
        elif re.match(r"^Eg(=.*)?$", body):
            runs.append(("E", ""))
            runs.append(("g", "sub"))
            if len(body) > 2:
                runs.append((body[2:], ""))
        elif re.match(r"^Ea(=.*)?$", body):
            runs.append(("E", ""))
            runs.append(("a", "sub"))
            if len(body) > 2:
                runs.append((body[2:], ""))
        elif re.match(r"^σRT(=.*)?$", body):
            runs.append(("σ", ""))
            runs.append(("RT", "sub"))
            if len(body) > 3:
                runs.append((body[3:], ""))
        elif body.endswith("*") and len(body) >= 2 and body[:-1].isalpha():
            runs.append((body[:-1], ""))
            runs.append(("*", "sup"))
        elif body.startswith("*") and len(body) >= 2 and _is_chemical_formula_part(body):
            runs.extend(_split_chemical_part(body))
        elif "/" in body:
            # Slash-separated chemical composites/couples e.g. Ni(OH)x/Cu, NO3-/NO2-, Na1-xLa1-xZrxCl4/NaCrO2
            for sp in re.split(r"(/)", body):
                if not sp:
                    continue
                if sp == "/":
                    runs.append(("/", ""))
                elif _split_ion_token(sp) is not None:
                    runs.extend(_split_ion_token(sp) or [])
                elif _is_chemical_formula_part(sp):
                    runs.extend(_split_chemical_part(sp))
                elif any(sep in sp for sep in ("-", "–")) and not sp.endswith(("-", "–")):
                    for subp in re.split(r"([-–])", sp):
                        if not subp:
                            continue
                        if subp in ("-", "–"):
                            runs.append((subp, ""))
                        else:
                            runs.extend(_tokenize_single_chem_or_plain(subp))
                else:
                    runs.extend(_tokenize_single_chem_or_plain(sp))
        elif any(sep in body for sep in ("-", "–")):
            # Hyphenated chemical composites e.g. SnO2-Ti3C2, NO3-to-NH3, 10^-3
            if re.match(r"^[A-Za-z0-9]+\^[+-−]?\d+$", body):
                runs.extend(_tokenize_single_chem_or_plain(body))
            else:
                subparts = re.split(r"([-–])", body)
                for idx_s, sp in enumerate(subparts):
                    if not sp:
                        continue
                    if sp in ("-", "–"):
                        runs.append((sp, ""))
                    else:
                        runs.extend(_tokenize_single_chem_or_plain(sp))
        else:
            runs.extend(_tokenize_single_chem_or_plain(body))

        if trail:
            runs.append((trail, ""))
        prev_word = body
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
    length: float = 6.0,
    half_width: float = 2.55,
) -> str:
    """Compute sleek CNS filled-triangle arrowhead points whose apex sits exactly at `tip`."""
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
    offset: float = 1.4,
    half_width: float = 4.0,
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
        sub_dy = line_sz * 0.26
        sup_dy = line_sz * 0.34

        cur_shift = 0.0
        for r_idx, (seg, script) in enumerate(runs):
            target_shift = sub_dy if script == "sub" else (-sup_dy if script == "sup" else 0.0)
            t_attrs: list[str] = []
            if r_idx == 0:
                t_attrs.append(f'x="{_f(x)}"')
                t_attrs.append(f'y="{_f(ly + target_shift)}"')
            else:
                delta = target_shift - cur_shift
                if abs(delta) >= 0.01:
                    t_attrs.append(f'dy="{_f(delta)}"')
            cur_shift = target_shift

            if script in ("sub", "sup"):
                t_attrs.append(f'font-size="{_f(sub_sz)}"')
                # Italicize stoichiometric variable subscripts (Ni(OH)x, NOxHy) per IUPAC/CNS typography
                if script == "sub" and seg in ("x", "y", "z", "n"):
                    t_attrs.append('font-style="italic"')
            else:
                if line_sz != font_size:
                    t_attrs.append(f'font-size="{_f(line_sz)}"')
                # Italicize R in R^2 correlation labels per Nature/Science math typography
                if seg.endswith("R") and (r_idx + 1 < len(runs)) and runs[r_idx + 1] == ("2", "sup") and (len(seg) == 1 or seg[-2] in " (:"):
                    if len(seg) == 1:
                        t_attrs.append('font-style="italic"')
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


def _polyline_to_rounded_path(pts: list[tuple[float, float]], radius: float = 6.5) -> str:
    """Convert an orthogonal polyline into a sleek Nature Reviews smooth-cornered SVG path (Q fillets)."""
    if not pts:
        return ""
    if len(pts) == 1:
        return f"M {_f(pts[0][0])},{_f(pts[0][1])}"
    if len(pts) == 2 or radius <= 0.1:
        parts = [f"M {_f(pts[0][0])},{_f(pts[0][1])}"]
        for x, y in pts[1:]:
            parts.append(f"L {_f(x)},{_f(y)}")
        return " ".join(parts)

    parts = [f"M {_f(pts[0][0])},{_f(pts[0][1])}"]
    for i in range(1, len(pts) - 1):
        p_prev, p_cur, p_next = pts[i - 1], pts[i], pts[i + 1]
        d1 = math.hypot(p_cur[0] - p_prev[0], p_cur[1] - p_prev[1])
        d2 = math.hypot(p_next[0] - p_cur[0], p_next[1] - p_cur[1])
        r = min(radius, d1 * 0.42, d2 * 0.42)
        if r < 1.2:
            parts.append(f"L {_f(p_cur[0])},{_f(p_cur[1])}")
            continue
        ux1, uy1 = (p_prev[0] - p_cur[0]) / d1, (p_prev[1] - p_cur[1]) / d1
        ux2, uy2 = (p_next[0] - p_cur[0]) / d2, (p_next[1] - p_cur[1]) / d2
        b1 = (p_cur[0] + ux1 * r, p_cur[1] + uy1 * r)
        b2 = (p_cur[0] + ux2 * r, p_cur[1] + uy2 * r)
        parts.append(f"L {_f(b1[0])},{_f(b1[1])}")
        parts.append(f"Q {_f(p_cur[0])},{_f(p_cur[1])} {_f(b2[0])},{_f(b2[1])}")
    parts.append(f"L {_f(pts[-1][0])},{_f(pts[-1][1])}")
    return " ".join(parts)


def _render_defs(layout: FigureLayout) -> list[str]:
    """Emit deterministic unique <linearGradient>/<radialGradient> definitions for Nature Reviews depth."""
    if not layout.nodes and not layout.groups:
        return []
    out = ["  <defs>"]
    for idx_g, g in enumerate(layout.groups):
        gid = g.spec.id
        motif = getattr(g, "motif", "compartment")
        if motif == "catalyst":
            cpal = catalyst_palette_for_group(g.spec.label, idx_g)
            top_c = lighten_hex(cpal["base"], 0.68)
            bot_c = lighten_hex(cpal["base"], 0.24)
            out.append(
                f'    <linearGradient id="grad-grp-{_esc(gid)}" x1="0%" y1="0%" x2="0%" y2="100%">'
                f'<stop offset="0%" stop-color="{_esc(top_c)}" stop-opacity="0.78"/>'
                f'<stop offset="100%" stop-color="{_esc(bot_c)}" stop-opacity="0.90"/>'
                f'</linearGradient>'
            )
            out.append(
                f'    <radialGradient id="grad-atom-{_esc(gid)}" cx="35%" cy="30%" r="68%">'
                f'<stop offset="0%" stop-color="{_esc(cpal["hi"])}"/>'
                f'<stop offset="65%" stop-color="{_esc(cpal["mid"])}"/>'
                f'<stop offset="100%" stop-color="{_esc(cpal["stroke"])}"/>'
                f'</radialGradient>'
            )
        elif motif == "nucleus":
            out.append(
                f'    <linearGradient id="grad-grp-{_esc(gid)}" x1="0%" y1="0%" x2="0%" y2="100%">'
                f'<stop offset="0%" stop-color="#F7F5FB" stop-opacity="0.82"/>'
                f'<stop offset="100%" stop-color="#ECE7F5" stop-opacity="0.88"/>'
                f'</linearGradient>'
            )
        else:
            top_c = lighten_hex(g.fill, 0.42)
            out.append(
                f'    <linearGradient id="grad-grp-{_esc(gid)}" x1="0%" y1="0%" x2="0%" y2="100%">'
                f'<stop offset="0%" stop-color="{_esc(top_c)}" stop-opacity="0.70"/>'
                f'<stop offset="100%" stop-color="{_esc(g.fill)}" stop-opacity="0.88"/>'
                f'</linearGradient>'
            )
    for n in layout.nodes:
        nid = n.spec.id
        top_c = lighten_hex(n.fill, 0.46)
        bot_c = mix_hex(n.fill, n.stroke, 0.08)
        out.append(
            f'    <linearGradient id="grad-node-{_esc(nid)}" x1="0%" y1="0%" x2="0%" y2="100%">'
            f'<stop offset="0%" stop-color="{_esc(top_c)}"/>'
            f'<stop offset="56%" stop-color="{_esc(n.fill)}"/>'
            f'<stop offset="100%" stop-color="{_esc(bot_c)}"/>'
            f'</linearGradient>'
        )
    out.append("  </defs>")
    return out


def _render_group(
    g: PlacedGroup,
    font_stack: str,
    group_index: int = 0,
    band_cy: Optional[float] = None,
    stage_num: int = 0,
) -> list[str]:
    gid = g.spec.id
    r = g.rect
    hr = g.header_rect
    src_attr = ",".join(g.spec.sources)
    parent_attr = g.spec.parent or ""
    motif = getattr(g, "motif", "compartment")
    style_attr = f' data-style="{_esc(g.spec.style)}"' if g.spec.style else ""
    motif_attr = f' data-motif="{_esc(motif)}"'

    out = [
        f'    <g id="group-{_esc(gid)}" class="group" data-kind="group" '
        f'data-group-id="{_esc(gid)}" data-parent="{_esc(parent_attr)}" '
        f'data-label="{_esc(g.spec.label)}" data-sources="{_esc(src_attr)}"{style_attr}{motif_attr}>',
    ]

    pad_txt_x = 9.0
    if motif == "membrane":
        # Authentic Nature Reviews / Science repeating phospholipid bilayer ribbon directly behind membrane proteins!
        out.append(
            f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="6.00" ry="6.00" '
            f'fill="#FCFBF7" fill-opacity="0.34" stroke="none"/>'
        )
        out.extend(render_membrane_bilayer_motif(gid, r.x, r.y, r.w, r.h, hr.h, band_cy=band_cy))
        hdr_text_col = MEMBRANE_STYLE["header_text"]
        pad_txt_x = 6.0
    elif motif == "nucleus":
        # Soft lavender chromatin atmosphere + paired double-walled dashed nuclear-pore envelope + DNA motif
        nuc_stroke = "#7B6B99"
        out.append(
            f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="11.00" ry="11.00" '
            f'fill="url(#grad-grp-{_esc(gid)})" stroke="none"/>'
        )
        hdr_tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=0.0)
        out.extend(render_nucleus_motif(gid, r.x, r.y, r.w, r.h, hr.h, g.header_align, nuc_stroke, header_text_w=hdr_tw))
        out.append(
            f'      <rect id="box-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="11.00" ry="11.00" '
            f'fill="none" stroke="{_esc(nuc_stroke)}" stroke-width="0.72" stroke-dasharray="9.0,4.2"/>'
        )
        hdr_text_col = "#433362"
        pad_txt_x = 11.0
    elif motif == "catalyst":
        # Open reaction zone resting atop a sculpted 2-row metallic atomic-lattice catalytic surface slab
        cpal = catalyst_palette_for_group(g.spec.label, group_index)
        out.append(
            f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="6.50" ry="6.50" '
            f'fill="url(#grad-grp-{_esc(gid)})" stroke="none"/>'
        )
        out.extend(render_catalyst_lattice_motif(gid, r.x, r.y, r.w, r.h, cpal))
        out.append(
            f'      <rect id="box-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="6.50" ry="6.50" '
            f'fill="none" stroke="{_esc(cpal["line"])}" stroke-width="0.68" stroke-dasharray="4.0,2.5"/>'
        )
        hdr_text_col = cpal["hdr"]
        pad_txt_x = 9.0
    elif motif == "mitochondria":
        mito_stroke = "#A66A53"
        out.append(
            f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="12.50" ry="12.50" '
            f'fill="url(#grad-grp-{_esc(gid)})" stroke="none"/>'
        )
        out.extend(render_mitochondria_motif(gid, r.x, r.y, r.w, r.h, mito_stroke))
        out.append(
            f'      <rect id="box-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="12.50" ry="12.50" '
            f'fill="none" stroke="{_esc(mito_stroke)}" stroke-width="0.72"/>'
        )
        hdr_text_col = "#6E3A28"
        pad_txt_x = 11.0
    elif motif == "workflow_stage":
        inset = 0.45
        hdr_path = _top_rounded_rect_path(
            hr.x + inset, hr.y + inset,
            max(2.0, hr.w - 2.0 * inset), max(2.0, hr.h - inset),
            6.5,
        )
        out.append(
            f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="7.00" ry="7.00" '
            f'fill="url(#grad-grp-{_esc(gid)})" stroke="none"/>'
        )
        out.append(
            f'      <path id="header-group-{_esc(gid)}" d="{hdr_path}" '
            f'fill="{_esc(g.header_bg)}" fill-opacity="0.34" stroke="none"/>'
        )
        out.append(
            f'      <rect id="box-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="7.00" ry="7.00" '
            f'fill="none" stroke="{_esc(g.stroke)}" stroke-width="0.68" stroke-dasharray="4.0,2.5"/>'
        )
        if stage_num > 0:
            title_w_b = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0)
            if g.header_align == "end":
                bcx_end = (hr.x2 - pad_txt_x) - title_w_b - 9.0
                if bcx_end >= hr.x + 8.0:
                    out.extend(
                        render_workflow_stage_badge(
                            gid, bcx_end, hr.cy, stage_num, g.stroke, g.header_bg, g.header_text, font_stack
                        )
                    )
            elif g.header_align == "middle":
                bcx_mid = hr.cx - title_w_b * 0.5 - 9.0
                if bcx_mid >= hr.x + 8.0:
                    out.extend(
                        render_workflow_stage_badge(
                            gid, bcx_mid, hr.cy, stage_num, g.stroke, g.header_bg, g.header_text, font_stack
                        )
                    )
            else:
                out.extend(
                    render_workflow_stage_badge(
                        gid, hr.x + 12.5, hr.cy, stage_num, g.stroke, g.header_bg, g.header_text, font_stack
                    )
                )
                pad_txt_x = 22.0
        hdr_text_col = g.header_text
    else:
        dash_attr = ' stroke-dasharray="3.5,2.5"' if g.spec.gtype == "compartment" else ""
        inset = 0.45
        hdr_path = _top_rounded_rect_path(
            hr.x + inset, hr.y + inset,
            max(2.0, hr.w - 2.0 * inset), max(2.0, hr.h - inset),
            6.5,
        )
        out.append(
            f'      <rect id="fill-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="7.00" ry="7.00" '
            f'fill="url(#grad-grp-{_esc(gid)})" stroke="none"/>'
        )
        out.append(
            f'      <path id="header-group-{_esc(gid)}" d="{hdr_path}" '
            f'fill="{_esc(g.header_bg)}" fill-opacity="0.28" stroke="none"/>'
        )
        out.append(
            f'      <rect id="box-group-{_esc(gid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="7.00" ry="7.00" '
            f'fill="none" stroke="{_esc(g.stroke)}" stroke-width="0.68"{dash_attr}/>'
        )
        hdr_text_col = g.header_text

    lh = g.font_size * 1.25
    y0 = hr.y + (hr.h - len(g.label_lines) * lh) * 0.5 + g.font_size * 0.85
    if g.header_align == "end":
        hx, h_anchor = hr.x2 - pad_txt_x, "end"
    elif g.header_align == "middle":
        hx, h_anchor = hr.cx, "middle"
    else:
        hx, h_anchor = hr.x + pad_txt_x, "start"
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
            hdr_text_col,
            anchor=h_anchor,
            all_bold=True,
            css_class="group-label",
        )
    )
    out.append("    </g>")
    return out


_PTM_BADGE_STYLES: dict[str, tuple[str, str, str]] = {
    "p":      ("#FEF5D9", "#B8821D", "#6E4A08"),
    "phos":   ("#FEF5D9", "#B8821D", "#6E4A08"),
    "palm":   ("#E4F5F0", "#22856D", "#124E40"),
    "s-palm": ("#E4F5F0", "#22856D", "#124E40"),
    "ub":     ("#EFEBF7", "#6F5A8A", "#46355E"),
    "ac":     ("#E8F1FA", "#2E6DA4", "#1C456B"),
    "me":     ("#E6F4EC", "#2E8555", "#1A5233"),
    "sumo":   ("#F9ECF2", "#A84972", "#6E2847"),
    "oh":     ("#EBF5F9", "#387596", "#1F4D66"),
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

    sw = "0.72" if n.is_slab else "0.82"
    fill_ref = f"url(#grad-node-{_esc(nid)})"
    dfill_attr = f' data-fill="{_esc(n.fill)}"'
    if shape_kind in ("pill", "capsule"):
        pill_r = min(r.h * 0.5, r.w * 0.45)
        out.append(
            f'      <rect id="shape-node-{_esc(nid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(pill_r)}" ry="{_f(pill_r)}" '
            f'fill="{fill_ref}"{dfill_attr} stroke="{_esc(n.stroke)}" stroke-width="{sw}"/>'
        )
    elif shape_kind == "ellipse":
        out.append(
            f'      <ellipse id="shape-node-{_esc(nid)}" cx="{_f(r.cx)}" cy="{_f(r.cy)}" '
            f'rx="{_f(r.w * 0.5)}" ry="{_f(r.h * 0.5)}" '
            f'fill="{fill_ref}"{dfill_attr} stroke="{_esc(n.stroke)}" stroke-width="{sw}"/>'
        )
    elif shape_kind == "hexagon":
        ch = min(9.0, r.w * 0.16, r.h * 0.46)
        pts_hex = (
            f"{_f(r.x + ch)},{_f(r.y)} {_f(r.x2 - ch)},{_f(r.y)} "
            f"{_f(r.x2)},{_f(r.cy)} {_f(r.x2 - ch)},{_f(r.y2)} "
            f"{_f(r.x + ch)},{_f(r.y2)} {_f(r.x)},{_f(r.cy)}"
        )
        out.append(
            f'      <polygon id="shape-node-{_esc(nid)}" points="{pts_hex}" '
            f'fill="{fill_ref}"{dfill_attr} stroke="{_esc(n.stroke)}" stroke-width="{sw}" stroke-linejoin="round"/>'
        )
    elif shape_kind == "diamond":
        pts_dia = (
            f"{_f(r.cx)},{_f(r.y)} {_f(r.x2)},{_f(r.cy)} "
            f"{_f(r.cx)},{_f(r.y2)} {_f(r.x)},{_f(r.cy)}"
        )
        out.append(
            f'      <polygon id="shape-node-{_esc(nid)}" points="{pts_dia}" '
            f'fill="{fill_ref}"{dfill_attr} stroke="{_esc(n.stroke)}" stroke-width="{sw}" stroke-linejoin="round"/>'
        )
    else:
        card_rx = 0.0 if n.is_slab else n.rx
        out.append(
            f'      <rect id="shape-node-{_esc(nid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="{_f(r.w)}" height="{_f(r.h)}" rx="{_f(card_rx)}" ry="{_f(card_rx)}" '
            f'fill="{fill_ref}"{dfill_attr} stroke="{_esc(n.stroke)}" stroke-width="{sw}"/>'
        )

    show_bar = n.show_accent_bar and shape_kind == "rect" and not n.is_slab
    if show_bar:
        out.append(
            f'      <rect id="accent-node-{_esc(nid)}" x="{_f(r.x)}" y="{_f(r.y)}" '
            f'width="2.40" height="{_f(r.h)}" rx="1.20" ry="1.20" fill="{_esc(n.accent)}" stroke="none"/>'
        )
    # Render crisp scientific vector icon on left when icon_pad_l was reserved by layout
    has_ic = bool(getattr(n, "icon", "") and getattr(n, "icon_pad_l", 0.0) > 0.0)
    if has_ic:
        ic_size = min(11.6, max(8.8, r.h * 0.44))
        ic_x_inset = 10.5 if shape_kind in ("pill", "capsule", "hexagon") else (10.8 if show_bar else 9.6)
        out.extend(
            render_node_icon_svg(
                n.icon,
                r.x + ic_x_inset,
                r.cy,
                ic_size,
                n.stroke,
                n.accent,
                n.fill,
                nid,
            )
        )
    total_text_h = len(n.lines) * n.line_height
    y0 = r.y + (r.h - total_text_h) * 0.5 + n.font_size * 0.85
    if has_ic:
        cx = r.x + n.icon_pad_l + (r.w - n.icon_pad_l - 4.0) * 0.5
    else:
        cx = r.cx + (1.0 if show_bar else 0.0)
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

    # Refined editorial PTM badges anchored cleanly along the top-right edge of the node
    if n.spec.ptm:
        badges = [b.strip() for b in n.spec.ptm.split(",") if b.strip()]
        bx_right = r.x2 - 2.5
        bh = 9.4
        by_top = r.y - bh * 0.52
        for b_i, b_txt in enumerate(badges):
            key_l = b_txt.lower()
            b_fill, b_stroke, b_col = _PTM_BADGE_STYLES.get(key_l, ("#F1F5F9", "#526071", "#1E293B"))
            bw = max(9.6, len(b_txt) * 3.5 + 5.4)
            bx = bx_right - bw
            out.append(
                f'      <g id="ptm-badge-{_esc(nid)}-{b_i}" class="ptm-badge" data-ptm="{_esc(b_txt)}">'
            )
            out.append(
                f'        <rect x="{_f(bx)}" y="{_f(by_top)}" width="{_f(bw)}" height="{_f(bh)}" '
                f'rx="{_f(bh * 0.5)}" ry="{_f(bh * 0.5)}" fill="{_esc(b_fill)}" stroke="{_esc(b_stroke)}" stroke-width="0.60"/>'
            )
            out.append(
                "        "
                + _render_multiline_text(
                    f"ptm-lbl-{nid}-{b_i}",
                    [b_txt],
                    bx + bw * 0.5,
                    by_top + bh * 0.5 + 1.8,
                    6.8,
                    font_stack,
                    5.4,
                    b_col,
                    anchor="middle",
                    all_bold=True,
                    css_class="ptm-label",
                )
            )
            out.append("      </g>")
            bx_right = bx - 2.4

    out.append("    </g>")
    return out


def _render_edge(e: PlacedEdge, font_stack: str) -> list[str]:
    eid = e.spec.id
    op = e.spec.op
    pts = e.points
    src_attr = ",".join(e.spec.sources)
    p_start = pts[0]
    p_end = pts[-1]

    # Trim polyline ends cleanly so stroke meets sharp filled arrowhead apex cleanly
    trim_start = 4.6 if op == "<->" else (2.0 if op == "--" else 0.0)
    trim_end = 4.6 if op in ("->", "=>", "..>", "<->") else (1.5 if op == "-|" else (2.0 if op == "--" else 0.0))
    line_pts = _shorten_polyline_ends(pts, trim_start, trim_end)
    path_d = _polyline_to_rounded_path(line_pts, radius=6.5)
    dash_attr = f' stroke-dasharray="{_esc(e.dash)}"' if e.dash else ""

    out = [
        f'    <g id="rel-{_esc(eid)}" class="relation" data-kind="edge" '
        f'data-edge-id="{_esc(eid)}" data-from="{_esc(e.spec.src)}" '
        f'data-to="{_esc(e.spec.dst)}" data-op="{_esc(op)}" '
        f'data-basis="{_esc(e.spec.basis)}" data-verb="{_esc(e.spec.verb)}" '
        f'data-start="{_f(p_start[0])},{_f(p_start[1])}" data-end="{_f(p_end[0])},{_f(p_end[1])}" '
        f'data-sources="{_esc(src_attr)}">',
        f'      <path id="line-rel-{_esc(eid)}" class="edge-line" d="{path_d}" '
        f'fill="none" stroke="{_esc(e.stroke)}" stroke-width="{_f(e.stroke_width)}"'
        f'{dash_attr} stroke-linecap="round" stroke-linejoin="round"/>',
    ]

    end_dir = _unit_vec(pts[-2], pts[-1])
    start_dir = _unit_vec(pts[1], pts[0])

    if op in ("->", "=>"):
        head_cls = "head-flow" if op == "=>" else "head-arrow"
        head_type = "flow" if op == "=>" else "arrow"
        poly = _arrow_polygon_points(p_end, end_dir, length=6.0 if op == "->" else 6.3, half_width=2.55 if op == "->" else 2.75)
        out.append(
            f'      <polygon id="head-rel-{_esc(eid)}" class="edge-head {head_cls}" '
            f'data-head="{head_type}" points="{poly}" fill="{_esc(e.stroke)}" stroke="none"/>'
        )
    elif op == "-|":
        t1, t2 = _tbar_endpoints(p_end, end_dir, offset=1.4, half_width=4.0)
        out.append(
            f'      <line id="head-rel-{_esc(eid)}" class="edge-head head-tbar" '
            f'data-head="tbar" x1="{_f(t1[0])}" y1="{_f(t1[1])}" x2="{_f(t2[0])}" y2="{_f(t2[1])}" '
            f'stroke="{_esc(e.stroke)}" stroke-width="1.75" stroke-linecap="round"/>'
        )
    elif op == "--":
        out.append(
            f'      <circle id="head-rel-{_esc(eid)}-a" class="edge-head head-bind" '
            f'data-head="bind" cx="{_f(p_start[0])}" cy="{_f(p_start[1])}" r="2.00" '
            f'fill="{_esc(e.stroke)}" stroke="none"/>'
        )
        out.append(
            f'      <circle id="head-rel-{_esc(eid)}-b" class="edge-head head-bind" '
            f'data-head="bind" cx="{_f(p_end[0])}" cy="{_f(p_end[1])}" r="2.00" '
            f'fill="{_esc(e.stroke)}" stroke="none"/>'
        )
    elif op == "..>":
        poly = _arrow_polygon_points(p_end, end_dir, length=6.0, half_width=2.65)
        out.append(
            f'      <polygon id="head-rel-{_esc(eid)}" class="edge-head head-hedged" '
            f'data-head="hedged" points="{poly}" fill="#FFFFFF" stroke="{_esc(e.stroke)}" stroke-width="0.95"/>'
        )
    elif op == "<->":
        poly_s = _arrow_polygon_points(p_start, start_dir, length=5.8, half_width=2.50)
        poly_e = _arrow_polygon_points(p_end, end_dir, length=5.8, half_width=2.50)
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


def _nearest_rect_border_pt(lr: Rect, target: tuple[float, float]) -> tuple[float, float]:
    """Return the point on rectangle `lr`'s perimeter closest to `target`."""
    tx, ty = target
    px = min(max(tx, lr.x), lr.x2)
    py = min(max(ty, lr.y), lr.y2)
    if lr.x < tx < lr.x2 and lr.y < ty < lr.y2:
        dists = [(abs(tx - lr.x), (lr.x, ty)), (abs(lr.x2 - tx), (lr.x2, ty)),
                 (abs(ty - lr.y), (tx, lr.y)), (abs(lr.y2 - ty), (tx, lr.y2))]
        return min(dists, key=lambda it: it[0])[1]
    return (px, py)


def _render_edge_label(e: PlacedEdge, font_stack: str) -> list[str]:
    """Render CNS editorial edge label: borderless white-haloed text when clean/open,
    delicate 0.55 pt color/dash-coded hairline pill when hedged/dashed or in dense multi-wire zones (P13/P20)."""
    if not e.label_lines or e.label_rect is None:
        return []
    eid = e.spec.id
    lr = e.label_rect
    show_border = bool(e.dash) or bool(getattr(e, "label_needs_border", False))
    on_wire = bool(getattr(e, "label_on_wire", False))
    pill_dash = ' stroke-dasharray="2.6,1.8"' if e.dash else ""
    if show_border:
        bg_fill_stroke = f'fill="#FFFFFF" fill-opacity="0.95" stroke="{_esc(e.stroke)}" stroke-opacity="0.58" stroke-width="0.55"{pill_dash}'
    elif on_wire:
        bg_fill_stroke = 'fill="#FFFFFF" fill-opacity="0.92" stroke="none"'
    else:
        bg_fill_stroke = 'fill="none" stroke="none"'
    out = [
        f'      <g id="labelwrap-rel-{_esc(eid)}" class="edge-label-group" '
        f'data-for-edge="{_esc(eid)}" data-op="{_esc(e.spec.op)}">',
    ]
    if e.label_needs_leader and e.label_anchor is not None and e.label_drift_pt > 10.5:
        ax, ay = e.label_anchor
        bx, by = _nearest_rect_border_pt(lr, (ax, ay))
        if math.hypot(ax - bx, ay - by) >= 3.0:
            out.append(
                f'        <line id="leader-rel-{_esc(eid)}" class="edge-label-leader" '
                f'x1="{_f(bx)}" y1="{_f(by)}" x2="{_f(ax)}" y2="{_f(ay)}" '
                f'stroke="{_esc(e.stroke)}" stroke-width="0.55" stroke-opacity="0.62"{pill_dash} '
                f'stroke-linecap="round"/>'
            )
            out.append(
                f'        <circle id="anchor-rel-{_esc(eid)}" class="edge-label-anchor" '
                f'cx="{_f(ax)}" cy="{_f(ay)}" r="1.20" fill="{_esc(e.stroke)}" stroke="none"/>'
            )
    lh = e.label_font_size * 1.22
    if e.label_vertical:
        rx0 = lr.cx - lr.h * 0.5
        ry0 = lr.cy - lr.w * 0.5
        y0 = ry0 + (lr.w - len(e.label_lines) * lh) * 0.5 + e.label_font_size * 0.85
        out.append(f'        <g transform="rotate(90 {_f(lr.cx)} {_f(lr.cy)})">')
        out.append(
            f'          <rect id="labelbg-rel-{_esc(eid)}" x="{_f(rx0)}" y="{_f(ry0)}" '
            f'width="{_f(lr.h)}" height="{_f(lr.w)}" rx="2.00" ry="2.00" {bg_fill_stroke}/>'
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
            f'width="{_f(lr.w)}" height="{_f(lr.h)}" rx="2.00" ry="2.00" {bg_fill_stroke}/>'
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
    font_sz = float(getattr(layout, "legend_font_size", 0.0) or (6.6 if layout.width_mm <= 105.0 else 7.2))
    # Open CNS editorial legend strip with hairline top divider (no boxed dashboard card!)
    out = [
        '    <g id="legend-grammar" class="legend" data-kind="legend">',
        f'      <rect id="box-legend-grammar" x="{_f(lr.x)}" y="{_f(lr.y)}" '
        f'width="{_f(lr.w)}" height="{_f(lr.h)}" fill="none" stroke="none"/>',
        f'      <line id="rule-legend-grammar" x1="{_f(lr.x)}" y1="{_f(lr.y + 1.0)}" '
        f'x2="{_f(lr.x2)}" y2="{_f(lr.y + 1.0)}" stroke="#E2E8F0" stroke-width="0.55"/>',
    ]
    for idx, item in enumerate(layout.legend_items):
        r = item.rect
        ym = r.cy
        if item.kind == "edge":
            x1 = r.x + 2.0
            x2 = r.x + 19.0
            dash_attr = f' stroke-dasharray="{_esc(item.dash)}"' if item.dash else ""
            out.append(
                f'      <line id="legend-line-{idx}" data-op="{_esc(item.op)}" '
                f'data-dashed="{"1" if item.dash else "0"}" x1="{_f(x1)}" y1="{_f(ym)}" '
                f'x2="{_f(x2 - 2.0)}" y2="{_f(ym)}" stroke="{_esc(item.stroke)}" '
                f'stroke-width="1.15"{dash_attr} stroke-linecap="round"/>'
            )
            if item.op in ("->", "=>"):
                poly = _arrow_polygon_points((x2, ym), (1.0, 0.0), length=4.8, half_width=2.15)
                out.append(f'      <polygon id="legend-head-{idx}" points="{poly}" fill="{_esc(item.stroke)}"/>')
            elif item.op == "-|":
                t1, t2 = _tbar_endpoints((x2, ym), (1.0, 0.0), offset=1.1, half_width=3.2)
                out.append(
                    f'      <line id="legend-head-{idx}" x1="{_f(t1[0])}" y1="{_f(t1[1])}" '
                    f'x2="{_f(t2[0])}" y2="{_f(t2[1])}" stroke="{_esc(item.stroke)}" stroke-width="1.60" stroke-linecap="round"/>'
                )
            elif item.op == "--":
                out.append(f'      <circle id="legend-head-{idx}a" cx="{_f(x1)}" cy="{_f(ym)}" r="1.65" fill="{_esc(item.stroke)}"/>')
                out.append(f'      <circle id="legend-head-{idx}b" cx="{_f(x2 - 2.0)}" cy="{_f(ym)}" r="1.65" fill="{_esc(item.stroke)}"/>')
            elif item.op == "..>":
                poly = _arrow_polygon_points((x2, ym), (1.0, 0.0), length=4.8, half_width=2.15)
                out.append(
                    f'      <polygon id="legend-head-{idx}" points="{poly}" fill="#FFFFFF" stroke="{_esc(item.stroke)}" stroke-width="0.90"/>'
                )
            elif item.op == "<->":
                p_l = _arrow_polygon_points((x1, ym), (-1.0, 0.0), length=4.4, half_width=2.0)
                p_r = _arrow_polygon_points((x2, ym), (1.0, 0.0), length=4.4, half_width=2.0)
                out.append(f'      <polygon id="legend-head-{idx}a" points="{p_l}" fill="{_esc(item.stroke)}"/>')
                out.append(f'      <polygon id="legend-head-{idx}b" points="{p_r}" fill="{_esc(item.stroke)}"/>')
            tx = r.x + 23.0
        elif item.kind == "swatch_title":
            item_lines = item.lines if getattr(item, "lines", None) else [item.label]
            line_step = font_sz * 1.2
            y_base = ym - (len(item_lines) - 1) * line_step * 0.5 + font_sz * 0.34
            out.append(
                "      "
                + _render_multiline_text(
                    f"legend-label-{idx}",
                    item_lines,
                    r.x,
                    y_base,
                    line_step,
                    font_stack,
                    font_sz,
                    "#334155",
                    anchor="start",
                    all_bold=True,
                    css_class="legend-label",
                )
            )
            continue
        elif item.kind == "swatch":
            item_lines = item.lines if getattr(item, "lines", None) else [item.label]
            line_step = font_sz * 1.2
            y_base = ym - (len(item_lines) - 1) * line_step * 0.5 + font_sz * 0.34
            sw_fill = item.fill or item.stroke
            out.append(
                f'      <g id="legend-swatch-{idx}" class="fill-legend-item" '
                f'data-category="{_esc(item.label)}" data-color="{_esc(item.stroke)}" data-fill="{_esc(sw_fill)}">'
            )
            out.append(
                f'        <rect x="{_f(r.x + 1.0)}" y="{_f(ym - 3.6)}" width="9.20" height="7.20" '
                f'rx="1.80" ry="1.80" fill="{_esc(sw_fill)}" stroke="{_esc(item.stroke)}" stroke-width="0.85"/>'
            )
            out.append(
                "        "
                + _render_multiline_text(
                    f"legend-label-{idx}",
                    item_lines,
                    r.x + 13.0,
                    y_base,
                    line_step,
                    font_stack,
                    font_sz,
                    "#334155",
                    anchor="start",
                    css_class="legend-label",
                )
            )
            out.append("      </g>")
            continue
        else:
            out.append(
                f'      <circle id="legend-dot-{idx}" cx="{_f(r.x + 4.0)}" cy="{_f(ym)}" r="2.00" fill="{_esc(item.stroke)}"/>'
            )
            tx = r.x + 10.0

        item_lines = item.lines if getattr(item, "lines", None) else [item.label]
        line_step = font_sz * 1.2
        y_base = ym - (len(item_lines) - 1) * line_step * 0.5 + font_sz * 0.34
        out.append(
            "      "
            + _render_multiline_text(
                f"legend-label-{idx}",
                item_lines,
                tx,
                y_base,
                line_step,
                font_stack,
                font_sz,
                "#334155",
                anchor="start",
                css_class="legend-label",
            )
        )
    out.append("    </g>")
    return out


def _render_panel_placeholder(p: PlacedPanel, font_stack: str, panel_label_upper: bool = False) -> list[str]:
    r = p.rect
    disp_letter = p.letter.upper() if panel_label_upper else p.letter
    return [
        f'    <g id="panel-{_esc(p.letter)}" class="data-panel" data-kind="panel" data-panel-id="{_esc(p.spec.id)}">',
        f'      <rect id="box-panel-{_esc(p.letter)}" x="{_f(r.x)}" y="{_f(r.y)}" '
        f'width="{_f(r.w)}" height="{_f(r.h)}" fill="none" stroke="none"/>',
        "      "
        + _render_multiline_text(
            f"letter-panel-{p.letter}",
            [disp_letter],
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
            f"title-panel-{p.letter}",
            [p.title],
            r.x + 16.0,
            r.y + 11.5,
            10.0,
            font_stack,
            8.2,
            "#111827",
            anchor="start",
            all_bold=True,
            css_class="panel-title",
        ),
        "    </g>",
    ]


def _layout_has_cjk(layout: FigureLayout, extra_panel_svgs: Optional[dict[str, str]] = None) -> bool:
    chunks: list[str] = list(layout.title_lines) + list(layout.caption_lines)
    for g in layout.groups:
        chunks.extend(g.label_lines)
    for n in layout.nodes:
        chunks.extend(n.lines)
    for e in layout.edges:
        if e.label_text:
            chunks.append(e.label_text)
    for it in layout.legend_items:
        chunks.append(it.label)
    if extra_panel_svgs:
        chunks.extend(extra_panel_svgs.values())
    return any(0x4E00 <= ord(ch) <= 0x9FFF for s in chunks for ch in s)


def render_svg(
    layout: FigureLayout,
    extra_panel_svgs: Optional[dict[str, str]] = None,
) -> str:
    """Render FigureLayout into a deterministic, editable, layered UTF-8 SVG string."""
    font_stack = _font_stack(layout.font_family, has_cjk=_layout_has_cjk(layout, extra_panel_svgs))
    w_pt = layout.width_pt
    h_pt = layout.height_pt
    w_mm = layout.width_mm
    h_mm = layout.height_mm

    title_meta = (layout.ledger.figure.title or "Scientific Schematic").strip()
    desc_meta = (
        f"Editable layered {layout.ledger.figure.kind} schematic ({len(layout.nodes)} nodes, "
        f"{len(layout.edges)} relations, {len(layout.groups)} groups, {len(layout.panels)} data panels)."
    )
    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" id="figure-root" '
        f'width="{_f(w_mm)}mm" height="{_f(h_mm)}mm" '
        f'viewBox="0 0 {_f(w_pt)} {_f(h_pt)}" '
        f'data-kind="{_esc(layout.ledger.figure.kind)}" '
        f'data-scale="{_esc(layout.ledger.figure.scale)}">',
        f'  <title>{_esc(title_meta)}</title>',
        f'  <desc>{_esc(desc_meta)}</desc>',
    ]

    # Editorial <defs> linear/radial gradients for Nature Reviews sculptural depth
    lines.extend(_render_defs(layout))

    # Layer 1: Background (pure open CNS white canvas — no dashboard card border around panel a)
    lines.append('  <g id="layer-background" inkscape:groupmode="layer" inkscape:label="Background">')
    lines.append(
        f'    <rect id="canvas-bg" x="0.00" y="0.00" width="{_f(w_pt)}" height="{_f(h_pt)}" fill="#FFFFFF" stroke="none"/>'
    )
    if layout.schematic_letter:
        sr = layout.schematic_rect
        lines.append(
            f'    <rect id="box-panel-a" x="{_f(sr.x)}" y="{_f(sr.y)}" '
            f'width="{_f(sr.w)}" height="{_f(sr.h)}" fill="none" stroke="none"/>'
        )
    lines.append("  </g>")

    # Layer 2: Groups (sculpted phospholipid bilayers, nuclear-pore envelopes, catalytic lattice slabs, workflow stages)
    grp_node_cys: dict[str, list[float]] = {}
    for n in layout.nodes:
        if n.spec.group:
            grp_node_cys.setdefault(n.spec.group, []).append(n.rect.cy)
    lines.append('  <g id="layer-groups" inkscape:groupmode="layer" inkscape:label="Groups">')
    wf_stage_counter = 0
    for idx_g, g in enumerate(layout.groups):
        cys = grp_node_cys.get(g.spec.id)
        band_cy = (sum(cys) / len(cys)) if cys else None
        stage_n = 0
        if getattr(g, "motif", "") == "workflow_stage" and not has_explicit_stage_prefix(g.spec.label):
            wf_stage_counter += 1
            stage_n = wf_stage_counter
        lines.extend(_render_group(g, font_stack, group_index=idx_g, band_cy=band_cy, stage_num=stage_n))
    lines.append("  </g>")

    # Layer 3: Nodes
    lines.append('  <g id="layer-nodes" inkscape:groupmode="layer" inkscape:label="Nodes">')
    for n in layout.nodes:
        lines.extend(_render_node(n, font_stack))
    lines.append("  </g>")

    # Layer 4: Edges (one group per relation + clean overlay labels)
    lines.append('  <g id="layer-edges" inkscape:groupmode="layer" inkscape:label="Edges">')
    for e in layout.edges:
        lines.extend(_render_edge(e, font_stack))
    if any(e.label_lines and e.label_rect is not None for e in layout.edges):
        lines.append('    <g id="layer-edge-labels" class="edge-labels">')
        for e in layout.edges:
            lines.extend(_render_edge_label(e, font_stack))
        lines.append("    </g>")
    lines.append("  </g>")

    # Layer 5: Data Panels
    panel_upper = bool(getattr(layout, "panel_label_upper", False))
    lines.append('  <g id="layer-panels" inkscape:groupmode="layer" inkscape:label="Data Panels">')
    for p in layout.panels:
        if extra_panel_svgs and p.spec.id in extra_panel_svgs:
            lines.append(extra_panel_svgs[p.spec.id])
        else:
            lines.extend(_render_panel_placeholder(p, font_stack, panel_label_upper=panel_upper))
    lines.append("  </g>")

    # Layer 6: Annotations (title, panel letter a, legend, caption)
    lines.append('  <g id="layer-annotations" inkscape:groupmode="layer" inkscape:label="Annotations">')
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
                "#000000",
                anchor="start",
                all_bold=True,
                css_class="figure-title",
            )
        )
    if layout.schematic_letter:
        sr = layout.schematic_rect
        disp_sch_letter = layout.schematic_letter.upper() if panel_upper else layout.schematic_letter
        lines.append(
            "    "
            + _render_multiline_text(
                "letter-panel-a",
                [disp_sch_letter],
                sr.x + 2.0,
                sr.y + 12.0,
                12.0,
                font_stack,
                10.5,
                "#000000",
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

"""Composable 2D scientific illustration library producing editable layered SVG + claims manifest."""
from __future__ import annotations

import json
import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional, Union
from xml.sax.saxutils import escape as _xml_esc

from . import EDGE_STYLES, GROUP_PALETTE, NODE_STYLES, resolve_journal_preset

PT_PER_MM = 72.0 / 25.4
FONT_STACK = "Arial, Liberation Sans, Helvetica, DejaVu Sans, Noto Sans CJK SC, WenQuanYi Zen Hei, sans-serif"

_CHEM_FORMULA_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:(?:[A-Z][a-z]?(?:\d+|\([A-Za-z0-9]+\)\d*|[xynδ])?){2,}|(?:O|H|N|F|Cl|Br|I|S|P|C)\d+)"
    r"(?:\d*[+-]|[+-]\d*)?(?![A-Za-z0-9_])"
)
_ION_CHARGE_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][a-z]?)(\d+[+-]|[+-])(?![A-Za-z0-9_])")
_UNIT_EXP_RE = re.compile(
    r"\b(?:(cm|mm|nm|um|µm|μm|m|s|min|h|L|g|mg|kg|mol|mmol|eV|V|A|mA|W|mW|K)\^?([-−–]\d+)"
    r"|(cm|mm|nm|um|µm|μm|m)\^?([23]))(?![A-Za-z0-9])"
)
_TEN_EXP_RE = re.compile(r"10\^(\{?[-−–]?\d+\}?)")
_HOMONUCLEAR_CHEM_SET = {"O2", "O3", "N2", "H2", "Cl2", "F2", "Br2", "I2", "S8", "P4", "C2", "C3", "C4", "C60"}
_GENE_RES_PROTECT_RE = re.compile(
    r"^(?:"
    r"[A-Z]{3,}[0-9]{1,3}[A-Z]?"
    r"|[A-Z]{2,}[0-9]{1,2}[A-Z][0-9]{0,3}"
    r"|[A-Z][0-9]{2,4}[A-Z]?"
    r"|p-?[A-Z][0-9]{2,4}"
    r"|H\d+K\d+(?:me[123]?|ac)?"
    r"|p[0-9]{2,3}"
    r"|(?:CD|IL|PK|CK|ER|AR|NF|DR|TR|NR|LR|IR|GR|PR|SR|KR|MR|VR|SH|BH|IP|SP|AP|PD|RB|PI)[0-9]+[A-Z]?"
    r"|AMPK[αβγ]?\d*"
    r")$"
)
_PERIODIC_ELEMENTS = frozenset(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr "
    "Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu "
    "Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr".split()
)
_KNOWN_CHEM_SET = {
    "CO2", "SO2", "SO3", "NO2", "NO", "N2O", "N2O5", "H2O", "H2O2", "H2S", "NH3", "NH4+", "CH4", "C2H4", "C2H6",
    "C3H6", "C3H8", "C6H6", "C6H12O6", "C2H5OH", "CH3OH", "O2", "N2", "H2", "Cl2", "F2", "Br2", "I2", "CO",
    "OH-", "H+", "K+", "Na+", "Li+", "Ag+", "Cu+", "Cl-", "F-", "Br-", "I-", "CN-", "NO3-", "NO2-", "SO42-",
    "CO32-", "PO43-", "HCO3-", "H2PO4-", "HPO42-", "H2SO4", "HNO3", "H3PO4", "H2CO3", "K2CO3", "K2SO4", "KHCO3",
    "K2O", "K3PO4", "B2O3", "P4O10", "PF6-", "BF4-", "Fe2+", "Fe3+", "Cu2+", "Ca2+", "Mg2+", "Zn2+", "Al3+", "O2-",
    "SnO2", "Ti3C2", "TiO2", "SiO2", "Fe2O3", "Fe3O4", "Cu2O", "Ni3Fe", "WS2", "WO3", "MoS2",
    "FeS2", "Al2O3", "CeO2", "ZrO2", "MnO2", "RuO2", "IrO2", "V2O5", "P2O5", "CS2", "SF6", "VO2",
    "CH3NH3PbI3", "e-", "h+", "NAD+", "NADP+", "FAD+", "D2O", "Na2CO3", "NaHCO3", "Na2WO4",
}
_POLY_CHARGE_RE = re.compile(r"^(.+?)(\^?\{?(\d*[+-])\}?)$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _f(v: float) -> str:
    return f"{float(v):.2f}"


def _esc(s: str) -> str:
    return _xml_esc(str(s or ""), {'"': "&quot;", "'": "&apos;"})


def _clean_id(raw: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw or "").strip()).strip("_")
    return s or "item"


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def _norm_arrows_and_symbols(text: str) -> str:
    s = str(text or "")
    s = s.replace("<->", "↔").replace("->", "→").replace("=>", "⇒")
    # Convert '+-' to '±' only as a numeric/tolerance operator, NEVER inside ion hyphens like Ca2+-permeable or H+-ATPase
    s = re.sub(r"(?:^|(?<=[\s(\[]))\+-(?=[\s\dA-Za-z])|(?<=\d)\+-(?=\d)", "±", s)
    # Fix common mixed-Unicode slips: 1³CO₂ -> ¹³CO₂ and superoxide •O²⁻ -> •O₂⁻
    s = re.sub(r"(?<![0-9.])1([²³⁴⁵⁸])(?=[CNO])", r"¹\1", s)
    s = re.sub(r"([•\u00b7])O(?:²[⁻\-−]|2[⁻−])", r"\1O₂⁻", s)
    return s


def tokenize_sci_scripts(text: str) -> list[tuple[str, str]]:
    """Tokenize text into (segment, kind) where kind in {'normal','sub','sup'}.

    Preserves gene symbols, amino-acid residues, cell lines, and generic labels (GENE2, S123, K63, A549, STAT3, SLC7A11, H3K9me2, G1, R2, S1)
    while formatting real chemical formulas (CO2, H2O, Ni(OH)2, Ni(OH)x, Cu2O, Ni3Fe, WS2, NO3-, K+, Fe2+, e-, h+) and unit exponents (cm-2, cm2, 10^{-4}).
    """
    s = _norm_arrows_and_symbols(text)
    if not s:
        return [("", "normal")]
    out: list[tuple[str, str]] = []
    # Split preserving whitespace, delimiters, hydrate/radical dots, and CJK runs so CO2气体 -> CO2 + 气体
    raw_parts = re.split(r"(\s+|[,;:\[\]/•·，。；：、（）]+|[\u4e00-\u9fff]+)", s)
    parts: list[str] = []
    for rp in raw_parts:
        if not rp:
            continue
        if rp.isspace() or rp in "•·" or _CJK_RE.search(rp):
            parts.append(rp)
            continue
        # Split compound hyphens followed by a letter (TiO2-Cu2O, α-Fe2O3, Ca2+-permeable; keeps cm-2, NO3-, e- intact)
        for hp in re.split(r"(?<=[A-Za-z0-9)+αβγδ])(-)(?=[A-Za-z])", rp):
            if not hp:
                continue
            # Also split doped/composite ratios like WO3-4 when left part is a known formula (never unit cm-2!)
            m_cmp = re.fullmatch(r"([A-Z][A-Za-z0-9]*\d+)(-\d+)", hp)
            if m_cmp and m_cmp.group(1) in _KNOWN_CHEM_SET:
                parts.extend([m_cmp.group(1), m_cmp.group(2)])
                continue
            # Split non-chemical parens like GENE2(S123) while keeping Ni(OH)2 / Ni(OH)x intact
            if "(" in hp and not re.search(r"\([A-Za-z0-9]+\)(?:\d+|[xy])", hp):
                parts.extend([p for p in re.split(r"([()])", hp) if p])
            else:
                parts.append(hp)

    for raw_tok in parts:
        if not raw_tok:
            continue
        if raw_tok.isspace() or raw_tok in ",;:[]/-()•·" or _CJK_RE.search(raw_tok):
            out.append((raw_tok, "normal"))
            continue
        # Peel leading/trailing enclosing punctuation parens and sentence-ending punctuation (e.g. "(CO2).")
        lead_p, trail_p, tok = "", "", raw_tok
        while tok.startswith("(") and not re.match(r"^\([A-Z][a-z]?\d*\)\d*", tok):
            lead_p += "("
            tok = tok[1:]
        while tok and tok[-1] in ".!?" and not re.match(r"^\d+\.\d*$", tok):
            trail_p = tok[-1] + trail_p
            tok = tok[:-1]
        while tok.endswith(")") and tok.count(")") > tok.count("("):
            trail_p = ")" + trail_p
            tok = tok[:-1]
        if lead_p:
            out.append((lead_p, "normal"))
        if not tok:
            if trail_p:
                out.append((trail_p, "normal"))
            continue

        # 0. Standalone charge carriers e- / h+ and coenzyme cations (NAD+, NADP+, FAD+)
        if tok in ("e-", "h+", "NAD+", "NADP+", "FAD+"):
            out.append((tok[:-1], "normal"))
            out.append(("−" if tok[-1] == "-" else "+", "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        # 0b. Leading isotope mass superscripts (13C-, 12C-, 13CO2, 15N, 18O, 2H, 3H) and hydrate coeffs (2H2O)
        m_iso = re.fullmatch(r"(1[2-8]|[23])((?:C|N|O|H)(?:O2|2O|O|[+-]|-[A-Za-z0-9]*)?)", tok)
        if m_iso and (m_iso.group(1) in ("12", "13", "14", "15", "18") or m_iso.group(2) in ("H", "H+", "H-")):
            out.append((m_iso.group(1), "sup"))
            rem_tok = m_iso.group(2)
            if rem_tok in ("C-", "C+", "H-", "H+", "N-", "O-"):
                out.append((rem_tok[0], "normal"))
                out.append(("−" if rem_tok[1] == "-" else "+", "sup"))
            elif rem_tok in _KNOWN_CHEM_SET:
                for sub_p in re.split(r"(\d+)", rem_tok):
                    if sub_p:
                        out.append((sub_p, "sub" if sub_p.isdigit() else "normal"))
            else:
                out.append((rem_tok, "normal"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        m_coeff = re.fullmatch(r"([2-9])([A-Z][A-Za-z0-9()]+)", tok)
        if m_coeff and m_coeff.group(2) in _KNOWN_CHEM_SET:
            out.append((m_coeff.group(1), "normal"))
            tok = m_coeff.group(2)
        # 1. Unit exponents like cm-2, s-1, m-2, cm2, m3 (never positive single-letter K63/A549/V1)
        m_u = _UNIT_EXP_RE.fullmatch(tok)
        if m_u:
            u_base = m_u.group(1) or m_u.group(3)
            u_exp = m_u.group(2) or m_u.group(4)
            out.append((u_base, "normal"))
            out.append((u_exp.replace("-", "−"), "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        # 2. 10^-3 / 10^{-4} powers
        m_t = _TEN_EXP_RE.fullmatch(tok)
        if m_t:
            out.append(("10", "normal"))
            out.append((m_t.group(1).strip("{}").replace("-", "−"), "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        # 3. Inline Auδ+ / Cuδ+
        m_d = re.fullmatch(r"([A-Z][a-z]?)(δ[+-])", tok)
        if m_d:
            out.append((m_d.group(1), "normal"))
            out.append((m_d.group(2).replace("-", "−"), "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        # 4. Superoxide radical •O2- (subscript 2 + superscript −) vs atomic ions Fe2+, Ca2+, H+, K+, Na+, O2-
        if tok == "O2-" and out and out[-1][0] in ("•", "·"):
            out.append(("O", "normal"))
            out.append(("2", "sub"))
            out.append(("−", "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        m_ion = _ION_CHARGE_RE.fullmatch(tok)
        if m_ion:
            out.append((m_ion.group(1), "normal"))
            out.append((m_ion.group(2).replace("-", "−"), "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        # 5. Chemical formula (optional counts per element, balanced groups like Ni(OH)2, optional charge like NO3-, SO4^2-)
        is_known = tok in _KNOWN_CHEM_SET
        if (not is_known) and _GENE_RES_PROTECT_RE.match(tok):
            out.append((tok, "normal"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        m_chem = re.fullmatch(
            r"((?:[A-Z][a-z]?(?:\d+|[xy])?|\((?:[A-Z][a-z]?\d*)+\)(?:\d+|[xy])?)+)(?:\^\{?(\d*[+-])\}?|([+-]))?",
            tok,
        )
        _has_stoich_xy = bool(
            m_chem
            and re.search(r"(?:\)|[A-Z][a-z]?)[xy]$", m_chem.group(1))
            and len(re.findall(r"[A-Z]", m_chem.group(1))) >= 2
        )
        if m_chem and (is_known or re.search(r"\d", m_chem.group(1)) or m_chem.group(2) or m_chem.group(3) or _has_stoich_xy):
            core = m_chem.group(1)
            chg_raw = m_chem.group(2) or m_chem.group(3) or ""
            # Handle compact divalent/trivalent polyatomic ions like SO42-, CO32-, PO43-
            if not m_chem.group(2) and chg_raw in ("+", "-") and re.search(r"(?:SO4|CO3|PO4|HPO4|CrO4|Cr2O7)[23]$", core):
                chg_raw = core[-1] + chg_raw
                core = core[:-1]
            # Reject single-element non-chemical labels (G1, R2, S1, V1), non-IUPAC symbols (PD1, RB1, AP1), or trailing '1'
            is_single_el = bool(re.fullmatch(r"[A-Z][a-z]?\d+", core)) and not chg_raw
            core_for_els = core[:-1] if _has_stoich_xy else core
            el_syms = re.findall(r"[A-Z][a-z]?", core_for_els)
            all_valid_els = bool(el_syms) and all(sym in _PERIODIC_ELEMENTS for sym in el_syms)
            has_trailing_one = bool(re.search(r"(?<![0-9])1$", core))
            if (not is_known) and (
                (is_single_el and core not in _HOMONUCLEAR_CHEM_SET)
                or (not all_valid_els)
                or has_trailing_one
                or re.fullmatch(r"[A-Z]{3,}\d+[A-Z]?", tok)
            ):
                out.append((tok, "normal"))
            else:
                if _has_stoich_xy:
                    core_head, stoich_tail = core[:-1], core[-1]
                else:
                    core_head, stoich_tail = core, ""
                for sub_p in re.split(r"(\d+)", core_head):
                    if not sub_p:
                        continue
                    out.append((sub_p, "sub" if sub_p.isdigit() else "normal"))
                if stoich_tail:
                    out.append((stoich_tail, "sub"))
                if chg_raw:
                    out.append((chg_raw.replace("-", "−"), "sup"))
            if trail_p:
                out.append((trail_p, "normal"))
            continue
        out.append((tok, "normal"))
        if trail_p:
            out.append((trail_p, "normal"))
    # Merge adjacent normal tokens
    merged: list[tuple[str, str]] = []
    for seg, k in out:
        if merged and merged[-1][1] == k:
            merged[-1] = (merged[-1][0] + seg, k)
        else:
            merged.append((seg, k))
    return merged or [("", "normal")]


def render_sci_tspans(text: str, font_size: float) -> str:
    """Render chemical/unit sub/superscripts as clean relative-dy <tspan> runs."""
    toks = tokenize_sci_scripts(text)
    if len(toks) == 1 and toks[0][1] == "normal":
        return _esc(toks[0][0])
    parts: list[str] = []
    cur_dy = 0.0
    sub_fs = round(max(2.2, font_size * 0.72), 2)
    for seg, k in toks:
        target_dy = (font_size * 0.24) if k == "sub" else ((-font_size * 0.34) if k == "sup" else 0.0)
        dd = target_dy - cur_dy
        cur_dy = target_dy
        if k == "normal":
            if abs(dd) > 0.01:
                parts.append(f'<tspan dy="{_f(dd)}">{_esc(seg)}</tspan>')
            else:
                parts.append(_esc(seg))
        else:
            parts.append(f'<tspan dy="{_f(dd)}" font-size="{_f(sub_fs)}">{_esc(seg)}</tspan>')
    # Reset baseline cleanly if last token was shifted
    if abs(cur_dy) > 0.01:
        parts.append(f'<tspan dy="{_f(-cur_dy)}"></tspan>')
    return "".join(parts)


def estimate_text_width_pt(text: str, font_size: float = 8.0) -> float:
    s = str(text or "")
    cjk = len(_CJK_RE.findall(s))
    return max(font_size * 0.6, (cjk * 0.98 + (len(s) - cjk) * 0.54) * font_size)


def wrap_lines(text: str, max_w: float, font_size: float = 8.0) -> list[str]:
    """Wrap text cleanly on word boundaries (or character boundaries for CJK), respecting explicit newlines."""
    out: list[str] = []
    for para in str(text or "").split("\n"):
        para = para.strip()
        if not para:
            continue
        if estimate_text_width_pt(para, font_size) <= max_w:
            out.append(para)
            continue
        if _has_cjk(para) and " " not in para:
            cur = ""
            for ch in para:
                if cur and estimate_text_width_pt(cur + ch, font_size) > max_w:
                    out.append(cur)
                    cur = ch
                else:
                    cur += ch
            if cur:
                out.append(cur)
        else:
            words = para.split(" ")
            cur = ""
            for w in words:
                cand = (cur + " " + w).strip() if cur else w
                if cur and estimate_text_width_pt(cand, font_size) > max_w:
                    out.append(cur)
                    cur = w
                else:
                    cur = cand
            if cur:
                out.append(cur)
    return out or [""]


def _shape_perimeter_point(shape: dict[str, Any], tx: float, ty: float) -> tuple[float, float]:
    """Compute exact intersection of ray from shape center toward (tx, ty) with true shape boundary."""
    x, y, w, h = float(shape["x"]), float(shape["y"]), float(shape["w"]), float(shape["h"])
    cx, cy = x + w * 0.5, y + h * 0.5
    dx, dy = tx - cx, ty - cy
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return cx + w * 0.5, cy
    kind = str(shape.get("shape") or "rect").lower()
    hw, hh = max(1e-3, w * 0.5), max(1e-3, h * 0.5)
    if kind == "ellipse":
        scale = 1.0 / math.hypot(dx / hw, dy / hh)
        return cx + dx * scale, cy + dy * scale
    if kind == "diamond":
        # Prefer sharp apexes when roughly aligned, else exact diamond edge |x|/hw + |y|/hh = 1
        scale = 1.0 / (abs(dx) / hw + abs(dy) / hh)
        return cx + dx * scale, cy + dy * scale
    if kind == "hexagon":
        # Flat-top hexagon vertices matching node() chamfer geometry
        dx_c = min(h * 0.34, w * 0.16)
        verts = [
            (x + dx_c, y), (x + w - dx_c, y), (x + w, cy),
            (x + w - dx_c, y + h), (x + dx_c, y + h), (x, cy),
        ]
        best_t = 1e9
        for i in range(6):
            x1, y1 = verts[i]
            x2, y2 = verts[(i + 1) % 6]
            ex, ey = x2 - x1, y2 - y1
            denom = dx * ey - dy * ex
            if abs(denom) < 1e-9:
                continue
            t = ((x1 - cx) * ey - (y1 - cy) * ex) / denom
            u = ((x1 - cx) * dy - (y1 - cy) * dx) / denom
            if t > 0 and -1e-6 <= u <= 1.0 + 1e-6 and t < best_t:
                best_t = t
        if best_t < 1e8:
            return cx + dx * best_t, cy + dy * best_t
    if kind in ("pill", "capsule"):
        r = min(hh, hw)
        # Straight top/bottom or semicircular ends
        t_box = min(hw / max(1e-9, abs(dx)), hh / max(1e-9, abs(dy)))
        px, py = cx + dx * t_box, cy + dy * t_box
        core_hw = max(0.0, hw - r)
        if abs(px - cx) <= core_hw:
            return px, py
        cap_cx = cx + (core_hw if px > cx else -core_hw)
        # Solve ray-circle intersection from (cx, cy) with circle at (cap_cx, cy) radius r
        ox = cx - cap_cx
        a_q = dx * dx + dy * dy
        b_q = 2.0 * ox * dx
        c_q = ox * ox - r * r
        disc = max(0.0, b_q * b_q - 4.0 * a_q * c_q)
        t_c = (-b_q + math.sqrt(disc)) / (2.0 * a_q)
        return cx + dx * t_c, cy + dy * t_c
    # Standard rect / rounded_rect
    t = min(hw / max(1e-9, abs(dx)), hh / max(1e-9, abs(dy)))
    return cx + dx * t, cy + dy * t


def _split_sources(sources: Union[str, list[str], None]) -> list[str]:
    if not sources:
        return []
    if isinstance(sources, (list, tuple, set)):
        out: list[str] = []
        for s in sources:
            out.extend(_split_sources(str(s)))
        return [x for x in out if x]
    return [tok.strip().lstrip("@") for tok in re.split(r"[,;\s]+", str(sources)) if tok.strip().lstrip("@")]


def _prefix_svg_ids(svg_text: str, prefix: str) -> ET.Element:
    """Parse an SVG and prefix all internal IDs/references so embedding never creates duplicate XML IDs."""
    # Register common namespaces cleanly
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    root = ET.fromstring(svg_text)
    id_map: dict[str, str] = {}
    for el in root.iter():
        eid = el.attrib.get("id")
        if eid:
            # Keep semantic data marks recognizable while strictly unique
            new_id = f"{prefix}{eid}" if not eid.startswith(prefix) else eid
            id_map[eid] = new_id
            el.attrib["id"] = new_id

    url_re = re.compile(r"url\(\s*(['\"]?)#([^)'\"]+)\1\s*\)")

    def _remap_url(m: re.Match) -> str:
        old = m.group(2)
        return f"url(#{id_map.get(old, old)})"

    for el in root.iter():
        for k, v in list(el.attrib.items()):
            if url_re.search(v):
                el.attrib[k] = url_re.sub(_remap_url, v)
            elif k in ("href", "{http://www.w3.org/1999/xlink}href") and v.startswith("#"):
                old = v[1:]
                if old in id_map:
                    el.attrib[k] = "#" + id_map[old]
    return root


class Canvas:
    """Free-coordinate editable scientific figure canvas with semantic Inkscape layers and claims tracking."""

    def __init__(
        self,
        width_mm: float = 180.0,
        height_mm: float = 115.0,
        *,
        title: str = "",
        subtitle: str = "",
        caption: str = "",
        caption_sources: Union[str, list[str], None] = None,
        journal: str = "nature",
        size: str = "double",
        kind: str = "mechanism",
        scale: str = "none",
        font: str = "Arial",
        bg: str = "#FFFFFF",
    ) -> None:
        preset = resolve_journal_preset(journal, size)
        if preset and width_mm <= 0:
            width_mm = float(preset.get("width_mm", 180.0))
        self.width_mm = float(width_mm)
        self.height_mm = float(height_mm)
        self.w = round(self.width_mm * PT_PER_MM, 2)
        self.h = round(self.height_mm * PT_PER_MM, 2)
        self.title = title
        self.subtitle = subtitle
        self.caption = caption
        self.caption_sources = _split_sources(caption_sources)
        self.journal = journal
        self.size = size
        self.kind = kind
        self.scale = scale
        self.font = font or "Arial"
        self._font_stack = f"{self.font}, {FONT_STACK}" if (self.font and self.font.lower() != "arial") else FONT_STACK
        self._ty_scale = max(0.76, min(1.0, self.w / 280.0)) if self.w < 260.0 else 1.0
        self.bg = bg

        self.defs: list[str] = []
        self.layers: dict[str, list[str]] = {
            "layer-background": [],
            "layer-compartments": [],
            "layer-structures": [],
            "layer-nodes": [],
            "layer-edges": [],
            "layer-panels": [],
            "layer-annotations": [],
        }
        self._shapes: dict[str, dict[str, Any]] = {}
        self._nodes: list[dict[str, Any]] = []
        self._groups: list[dict[str, Any]] = []
        self._edges: list[dict[str, Any]] = []
        self._panels: list[dict[str, Any]] = []
        self._calcs: list[dict[str, Any]] = []
        self._gaps: list[dict[str, Any]] = []
        self._edits: list[dict[str, Any]] = []
        self._legend_drawn = False
        self._legend_ops: list[str] = []
        self._counter = 0

        if self.title:
            self._draw_header()

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter}"

    def _draw_header(self) -> None:
        fs_t = round(11.5 * self._ty_scale, 2)
        fs_s = round(8.0 * self._ty_scale, 2)
        y0 = round(20.0 * self._ty_scale, 2)
        self.layers["layer-annotations"].append(
            f'<text id="fig-title" x="14.00" y="{_f(y0)}" font-family="{self._font_stack}" '
            f'font-size="{_f(fs_t)}" font-weight="700" fill="#0F172A">{render_sci_tspans(self.title, fs_t)}</text>'
        )
        if self.subtitle:
            self.layers["layer-annotations"].append(
                f'<text id="fig-subtitle" x="14.00" y="{_f(y0 + 12.5 * self._ty_scale)}" font-family="{self._font_stack}" '
                f'font-size="{_f(fs_s)}" fill="#475569">{render_sci_tspans(self.subtitle, fs_s)}</text>'
            )

    def add_def(self, xml_snippet: str) -> None:
        self.defs.append(xml_snippet)

    def add_raw(self, xml_snippet: str, layer: str = "layer-structures") -> None:
        if layer not in self.layers:
            layer = "layer-structures"
        self.layers[layer].append(xml_snippet)

    def panel_letter(self, letter: str, x: float, y: float, title: str = "", font_size: float = 11.0) -> None:
        lid = _clean_id(letter)
        self.layers["layer-annotations"].append(
            f'<text id="letter-panel-{lid}" x="{_f(x)}" y="{_f(y)}" font-family="{FONT_STACK}" '
            f'font-size="{_f(font_size)}" font-weight="700" fill="#0F172A">{_esc(letter)}</text>'
        )
        if title:
            self.layers["layer-annotations"].append(
                f'<text id="title-panel-{lid}" x="{_f(x + font_size * 1.15)}" y="{_f(y)}" font-family="{FONT_STACK}" '
                f'font-size="9.00" font-weight="700" fill="#1E293B">{render_sci_tspans(title, 9.0)}</text>'
            )

    def compartment(
        self,
        gid: str,
        label: str,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        style: str = "box",
        fill: Optional[str] = None,
        stroke: Optional[str] = None,
        header_bg: Optional[str] = None,
        header_text: Optional[str] = None,
        dashed: bool = False,
        parent: str = "",
        label_pos: str = "top-left",
        sources: Union[str, list[str], None] = None,
        rx: float = 8.0,
    ) -> str:
        """Draw a semantic compartment / containment region (cell, nucleus, membrane, slab, or clean box)."""
        cid = _clean_id(gid)
        pal = GROUP_PALETTE[len(self._groups) % len(GROUP_PALETTE)]
        f_col = fill or pal["fill"]
        s_col = stroke or pal["stroke"]
        h_bg = header_bg or pal["header_bg"]
        h_tx = header_text or pal["header_text"]
        srcs = _split_sources(sources)
        st_l = (style or "box").lower()

        parts: list[str] = [
            f'<g id="group-{cid}" data-group="{cid}" data-label="{_esc(label)}" '
            f'data-style="{_esc(st_l)}" data-parent="{_esc(parent)}" data-sources="{_esc(",".join(srcs))}">'
        ]
        if st_l == "nucleus":
            parts.append(
                f'<rect id="fill-group-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                f'rx="{_f(max(12.0, rx))}" fill="{f_col}" stroke="{s_col}" stroke-width="1.25" stroke-dasharray="6,3"/>'
            )
            parts.append(
                f'<rect id="motif-inner-{cid}" x="{_f(x + 3.2)}" y="{_f(y + 3.2)}" width="{_f(max(4.0, w - 6.4))}" '
                f'height="{_f(max(4.0, h - 6.4))}" rx="{_f(max(9.0, rx - 3.0))}" fill="none" stroke="{s_col}" '
                f'stroke-width="0.75" stroke-dasharray="5,3" opacity="0.75"/>'
            )
        elif st_l in ("bilayer", "membrane"):
            parts.append(
                f'<rect id="fill-group-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                f'rx="{_f(max(10.0, rx))}" fill="{f_col}" stroke="{s_col}" stroke-width="1.35"/>'
            )
            parts.append(
                f'<rect id="motif-inner-{cid}" x="{_f(x + 3.5)}" y="{_f(y + 3.5)}" width="{_f(max(4.0, w - 7.0))}" '
                f'height="{_f(max(4.0, h - 7.0))}" rx="{_f(max(7.0, rx - 3.0))}" fill="none" stroke="{s_col}" '
                f'stroke-width="0.95" opacity="0.80"/>'
            )
        elif st_l == "cell":
            parts.append(
                f'<rect id="fill-group-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                f'rx="{_f(max(14.0, rx))}" fill="{f_col}" stroke="{s_col}" stroke-width="1.35"/>'
            )
        elif st_l == "slab":
            parts.append(
                f'<rect id="fill-group-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                f'rx="{_f(min(4.0, rx))}" fill="{f_col}" stroke="{s_col}" stroke-width="1.15"/>'
            )
        else:
            da = ' stroke-dasharray="5,3"' if dashed else ""
            parts.append(
                f'<rect id="fill-group-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                f'rx="{_f(rx)}" fill="{f_col}" stroke="{s_col}" stroke-width="1.10"{da}/>'
            )

        if label:
            fs = 8.2
            if label_pos == "bottom-right":
                lx, ly, anc = x + w - 8.0, y + h - 6.5, "end"
            elif label_pos == "top-right":
                lx, ly, anc = x + w - 8.0, y + 13.0, "end"
            elif label_pos == "header-bar":
                hh = 17.0
                rx_b = (
                    max(12.0, rx) if st_l == "nucleus"
                    else (max(10.0, rx) if st_l in ("bilayer", "membrane")
                          else (max(14.0, rx) if st_l == "cell"
                                else (min(4.0, rx) if st_l == "slab" else rx)))
                )
                da_b = ' stroke-dasharray="6,3"' if st_l == "nucleus" else (' stroke-dasharray="5,3"' if dashed else "")
                sw_b = (
                    "1.35" if st_l in ("cell", "bilayer", "membrane")
                    else ("1.25" if st_l == "nucleus" else ("1.15" if st_l == "slab" else "1.10"))
                )
                parts.append(
                    f'<rect id="header-group-{cid}" x="{_f(x + 1.0)}" y="{_f(y + 1.0)}" '
                    f'width="{_f(max(4.0, w - 2.0))}" height="{_f(hh)}" rx="{_f(max(2.0, rx_b - 1.0))}" fill="{h_bg}" stroke="none"/>'
                )
                # Re-stroke container border on top preserving compartment style/radius/dash (P3)
                parts.append(
                    f'<rect id="border-group-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                    f'rx="{_f(rx_b)}" fill="none" stroke="{s_col}" stroke-width="{sw_b}"{da_b}/>'
                )
                lx, ly, anc = x + 8.0, y + 12.2, "start"
            else:
                lx, ly, anc = x + 9.0, y + 13.5, "start"
            parts.append(
                f'<text id="label-group-{cid}" x="{_f(lx)}" y="{_f(ly)}" text-anchor="{anc}" '
                f'font-family="{FONT_STACK}" font-size="{_f(fs)}" font-weight="700" fill="{h_tx}">'
                f'{render_sci_tspans(label, fs)}</text>'
            )
        parts.append("</g>")
        self.layers["layer-compartments"].append("\n".join(parts))
        self._shapes[cid] = {"x": x, "y": y, "w": w, "h": h, "shape": "rect"}
        self._groups.append({"id": cid, "label": label, "parent": parent, "style": st_l, "sources": srcs})
        return cid

    def node(
        self,
        nid: str,
        label: str,
        x: float,
        y: float,
        w: float = 104.0,
        h: float = 34.0,
        *,
        kind: str = "protein",
        shape: str = "rect",
        subtitle: str = "",
        fill: Optional[str] = None,
        stroke: Optional[str] = None,
        text_color: Optional[str] = None,
        parent: str = "",
        ptm: str = "",
        font_size: float = 8.4,
        sources: Union[str, list[str], None] = None,
        rx: Optional[float] = None,
    ) -> str:
        """Place an editable semantic scientific node with crisp typography and exact boundary metadata."""
        cid = _clean_id(nid)
        st = NODE_STYLES.get((kind or "default").lower(), NODE_STYLES["default"])
        f_col = fill or st["fill"]
        s_col = stroke or st["stroke"]
        t_col = text_color or st["text"]
        sh_l = (shape or "rect").lower()
        rad = float(rx) if rx is not None else (h * 0.5 if sh_l in ("pill", "capsule") else float(st.get("rx", 6.0)))
        srcs = _split_sources(sources)

        parts: list[str] = [
            f'<g id="node-{cid}" data-node="{cid}" data-type="{_esc(kind)}" data-shape="{_esc(sh_l)}" '
            f'data-label="{_esc(label)}" data-parent="{_esc(parent)}" data-sources="{_esc(",".join(srcs))}">'
        ]
        cx, cy = x + w * 0.5, y + h * 0.5
        if sh_l == "ellipse":
            parts.append(
                f'<ellipse id="shape-node-{cid}" cx="{_f(cx)}" cy="{_f(cy)}" rx="{_f(w * 0.5)}" ry="{_f(h * 0.5)}" '
                f'fill="{f_col}" stroke="{s_col}" stroke-width="1.20"/>'
            )
        elif sh_l == "diamond":
            pts = f"{_f(cx)},{_f(y)} {_f(x + w)},{_f(cy)} {_f(cx)},{_f(y + h)} {_f(x)},{_f(cy)}"
            parts.append(
                f'<polygon id="shape-node-{cid}" points="{pts}" fill="{f_col}" stroke="{s_col}" stroke-width="1.20"/>'
            )
        elif sh_l == "hexagon":
            dx_c = min(h * 0.34, w * 0.16)
            pts = (
                f"{_f(x + dx_c)},{_f(y)} {_f(x + w - dx_c)},{_f(y)} {_f(x + w)},{_f(cy)} "
                f"{_f(x + w - dx_c)},{_f(y + h)} {_f(x + dx_c)},{_f(y + h)} {_f(x)},{_f(cy)}"
            )
            parts.append(
                f'<polygon id="shape-node-{cid}" points="{pts}" fill="{f_col}" stroke="{s_col}" stroke-width="1.20"/>'
            )
        else:
            parts.append(
                f'<rect id="shape-node-{cid}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
                f'rx="{_f(rad)}" fill="{f_col}" stroke="{s_col}" stroke-width="1.20"/>'
            )

        # Wrap primary label + optional subtitle cleanly inside box (proportional subtitle + gentle fit for narrow boxes)
        pad_x = (min(12.0, max(5.0, h * 0.36)) if h < 28.0 else 12.0) if sh_l in ("pill", "hexagon") else (w * 0.22 if sh_l == "diamond" else 7.0)
        avail_w = max(24.0, w - 2.0 * pad_x)
        fs_eff = float(font_size)
        for _ in range(4):
            main_lines = wrap_lines(label, avail_w, fs_eff)
            sub_fs = round(max(3.2, min(fs_eff * 0.86, max(6.4, fs_eff - 1.3))), 2)
            sub_lines = wrap_lines(subtitle, avail_w, sub_fs) if subtitle else []
            lh_m = fs_eff * 1.18
            lh_s = sub_fs * 1.15
            total_h = len(main_lines) * lh_m + (len(sub_lines) * lh_s + (1.5 if sub_lines else 0.0))
            if h <= 0.0 or total_h <= h - 1.5 or fs_eff <= 3.6:
                break
            fs_eff = round(max(3.6, fs_eff * max(0.74, (h - 2.2) / max(1.0, total_h))), 2)
        y_start = cy - total_h * 0.5 + fs_eff * 0.85

        t_parts = [
            f'<text id="label-node-{cid}" x="{_f(cx)}" y="{_f(y_start)}" text-anchor="middle" '
            f'font-family="{FONT_STACK}" font-size="{_f(fs_eff)}" font-weight="700" fill="{t_col}">'
        ]
        for i, ln in enumerate(main_lines):
            if i == 0:
                t_parts.append(f'<tspan x="{_f(cx)}">{render_sci_tspans(ln, fs_eff)}</tspan>')
            else:
                t_parts.append(f'<tspan x="{_f(cx)}" dy="{_f(lh_m)}">{render_sci_tspans(ln, fs_eff)}</tspan>')
        for j, sln in enumerate(sub_lines):
            dy_s = (lh_m + 1.2) if j == 0 else lh_s
            t_parts.append(
                f'<tspan x="{_f(cx)}" dy="{_f(dy_s)}" font-size="{_f(sub_fs)}" font-weight="400" fill="#475569">'
                f'{render_sci_tspans(sln, sub_fs)}</tspan>'
            )
        t_parts.append("</text>")
        parts.append("".join(t_parts))

        # Optional PTM badge(s) anchored cleanly on top-right rim
        if ptm:
            badges = [b.strip() for b in re.split(r"[,;/\s]+", ptm) if b.strip()][:3]
            ptm_colors = {"P": ("#FEF3C7", "#B45309"), "Ub": ("#EDE9FE", "#6D28D9"), "Ac": ("#DCFCE7", "#15803D"), "Me": ("#FCE7F3", "#BE185D")}
            bx = x + w - 8.0
            for bi, btok in enumerate(reversed(badges)):
                bf, bs = ptm_colors.get(btok, ("#F1F5F9", "#334155"))
                br = max(6.0, 3.2 + len(btok) * 2.1)
                bcx = bx - bi * (br * 2.0 + 2.5)
                bcy = y + 2.0
                parts.append(
                    f'<circle id="ptm-bg-{cid}-{bi}" cx="{_f(bcx)}" cy="{_f(bcy)}" r="{_f(br)}" '
                    f'fill="{bf}" stroke="{bs}" stroke-width="0.95"/>'
                )
                parts.append(
                    f'<text id="ptm-lbl-{cid}-{bi}" x="{_f(bcx)}" y="{_f(bcy + 2.4)}" text-anchor="middle" '
                    f'font-family="{FONT_STACK}" font-size="6.40" font-weight="700" fill="{bs}">{_esc(btok)}</text>'
                )

        parts.append("</g>")
        self.layers["layer-nodes"].append("\n".join(parts))
        self._shapes[cid] = {"x": x, "y": y, "w": w, "h": h, "shape": sh_l}
        self._nodes.append({
            "id": cid, "label": label, "subtitle": subtitle, "kind": kind,
            "shape": sh_l, "parent": parent, "ptm": ptm, "sources": srcs,
        })
        return cid

    def text(
        self,
        text: str,
        x: float,
        y: float,
        *,
        tid: Optional[str] = None,
        font_size: float = 8.0,
        weight: str = "400",
        color: str = "#1E293B",
        anchor: str = "start",
        italic: bool = False,
        max_w: Optional[float] = None,
        layer: str = "layer-annotations",
    ) -> str:
        """Draw free-floating publication text (typographic protein/figure citations, inline callouts)."""
        el_id = _clean_id(tid) if tid else self._next_id("txt")
        lines = wrap_lines(text, max_w, font_size) if max_w else [ln for ln in str(text).split("\n")]
        fs_attr = ' font-style="italic"' if italic else ""
        lh = font_size * 1.22
        if len(lines) <= 1:
            xml = (
                f'<text id="{el_id}" x="{_f(x)}" y="{_f(y)}" text-anchor="{anchor}" '
                f'font-family="{FONT_STACK}" font-size="{_f(font_size)}" font-weight="{weight}"{fs_attr} fill="{color}">'
                f'{render_sci_tspans(lines[0] if lines else "", font_size)}</text>'
            )
        else:
            buf = [
                f'<text id="{el_id}" x="{_f(x)}" y="{_f(y)}" text-anchor="{anchor}" '
                f'font-family="{FONT_STACK}" font-size="{_f(font_size)}" font-weight="{weight}"{fs_attr} fill="{color}">'
            ]
            for i, ln in enumerate(lines):
                if i == 0:
                    buf.append(f'<tspan x="{_f(x)}">{render_sci_tspans(ln, font_size)}</tspan>')
                else:
                    buf.append(f'<tspan x="{_f(x)}" dy="{_f(lh)}">{render_sci_tspans(ln, font_size)}</tspan>')
            buf.append("</text>")
            xml = "".join(buf)
        self.layers.setdefault(layer, self.layers["layer-annotations"]).append(xml)
        return el_id

    def arrow(
        self,
        src: Union[str, tuple[float, float]],
        dst: Union[str, tuple[float, float]],
        *,
        op: str = "->",
        label: str = "",
        basis: str = "direct",
        cond: str = "",
        why: str = "",
        curve: float = 0.0,
        waypoints: Optional[list[tuple[float, float]]] = None,
        label_pos: float = 0.5,
        label_dx: float = 0.0,
        label_dy: float = -7.5,
        color: Optional[str] = None,
        width: Optional[float] = None,
        dashed: Optional[bool] = None,
        eid: Optional[str] = None,
        sources: Union[str, list[str], None] = None,
    ) -> str:
        """Draw a perimeter-anchored scientific connector with explicit vector head (0 <marker> dependencies)."""
        op_s = op if op in EDGE_STYLES else "->"
        st = EDGE_STYLES[op_s]
        stroke = color or st["stroke"]
        sw = float(width) if width is not None else float(st["width"])
        is_dashed = bool(dashed) if dashed is not None else (basis == "hedged" or op_s == "..>")
        dash_attr = ' stroke-dasharray="4.2,2.8"' if is_dashed else ""
        srcs = _split_sources(sources)
        rid = _clean_id(eid) if eid else self._next_id("e")

        src_id = _clean_id(src) if isinstance(src, str) else ""
        dst_id = _clean_id(dst) if isinstance(dst, str) else ""

        # Resolve start/end points with exact perimeter anchoring
        if isinstance(src, str):
            if src_id not in self._shapes:
                raise KeyError(f"Unknown source node/compartment id: {src!r}")
            s_sh = self._shapes[src_id]
            s_cx, s_cy = s_sh["x"] + s_sh["w"] * 0.5, s_sh["y"] + s_sh["h"] * 0.5
        else:
            s_sh = None
            s_cx, s_cy = float(src[0]), float(src[1])

        if isinstance(dst, str):
            if dst_id not in self._shapes:
                raise KeyError(f"Unknown target node/compartment id: {dst!r}")
            d_sh = self._shapes[dst_id]
            d_cx, d_cy = d_sh["x"] + d_sh["w"] * 0.5, d_sh["y"] + d_sh["h"] * 0.5
        else:
            d_sh = None
            d_cx, d_cy = float(dst[0]), float(dst[1])

        wpts = [(float(p[0]), float(p[1])) for p in (waypoints or [])]
        if wpts:
            p0 = _shape_perimeter_point(s_sh, wpts[0][0], wpts[0][1]) if s_sh else (s_cx, s_cy)
            p1 = _shape_perimeter_point(d_sh, wpts[-1][0], wpts[-1][1]) if d_sh else (d_cx, d_cy)
            # Deduplicate coincident consecutive waypoints (prevents zero-length tangent & 180-deg fold-back)
            raw_pts = [p0] + wpts + [p1]
            full_pts: list[tuple[float, float]] = [raw_pts[0]]
            for pt_w in raw_pts[1:]:
                if math.hypot(pt_w[0] - full_pts[-1][0], pt_w[1] - full_pts[-1][1]) >= 1e-3:
                    full_pts.append(pt_w)
            if len(full_pts) < 2:
                full_pts = [p0, p1]
            # Back-off slightly at end for explicit arrowhead/T-bar (guard degenerate identical endpoints)
            ux, uy = full_pts[-1][0] - full_pts[-2][0], full_pts[-1][1] - full_pts[-2][1]
            if math.hypot(ux, uy) < 1e-3:
                ux, uy = d_cx - s_cx, d_cy - s_cy
            ul = max(1e-6, math.hypot(ux, uy))
            ux, uy = ux / ul, uy / ul
            sx, sy = full_pts[1][0] - full_pts[0][0], full_pts[1][1] - full_pts[0][1]
            if math.hypot(sx, sy) < 1e-3:
                sx, sy = ux, uy
            sl = max(1e-6, math.hypot(sx, sy))
            sx, sy = sx / sl, sy / sl
            back = 5.2 if op_s in ("->", "=>", "..>", "<->") else (2.4 if op_s == "-|" else 2.2)
            shaft_pts = list(full_pts)
            shaft_pts[-1] = (p1[0] - ux * back, p1[1] - uy * back)
            if op_s == "<->":
                shaft_pts[0] = (p0[0] + sx * 5.2, p0[1] + sy * 5.2)
            d_str = "M " + " L ".join(f"{_f(px)},{_f(py)}" for px, py in shaft_pts)
            # Compute label anchor along polyline
            seg_lens = [math.hypot(full_pts[i + 1][0] - full_pts[i][0], full_pts[i + 1][1] - full_pts[i][1]) for i in range(len(full_pts) - 1)]
            tot_l = max(1e-6, sum(seg_lens))
            target_l = max(0.05, min(0.95, label_pos)) * tot_l
            acc = 0.0
            lx, ly = (p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5
            for i, slen in enumerate(seg_lens):
                if acc + slen >= target_l:
                    f_s = (target_l - acc) / max(1e-6, slen)
                    lx = full_pts[i][0] + (full_pts[i + 1][0] - full_pts[i][0]) * f_s
                    ly = full_pts[i][1] + (full_pts[i + 1][1] - full_pts[i][1]) * f_s
                    break
                acc += slen
        else:
            # Straight or smooth quadratic Bezier
            vx, vy = d_cx - s_cx, d_cy - s_cy
            vl = max(1e-6, math.hypot(vx, vy))
            nx, ny = -vy / vl, vx / vl
            ctrl_x = (s_cx + d_cx) * 0.5 + nx * curve
            ctrl_y = (s_cy + d_cy) * 0.5 + ny * curve
            if abs(curve) > 0.5:
                p0 = _shape_perimeter_point(s_sh, ctrl_x, ctrl_y) if s_sh else (s_cx, s_cy)
                p1 = _shape_perimeter_point(d_sh, ctrl_x, ctrl_y) if d_sh else (d_cx, d_cy)
                ux, uy = p1[0] - ctrl_x, p1[1] - ctrl_y
                ul = max(1e-6, math.hypot(ux, uy))
                ux, uy = ux / ul, uy / ul
                sx, sy = ctrl_x - p0[0], ctrl_y - p0[1]
                sl = max(1e-6, math.hypot(sx, sy))
                sx, sy = sx / sl, sy / sl
                back = 5.2 if op_s in ("->", "=>", "..>", "<->") else (2.4 if op_s == "-|" else 2.2)
                e_end = (p1[0] - ux * back, p1[1] - uy * back)
                s_end = (p0[0] + sx * 5.2, p0[1] + sy * 5.2) if op_s == "<->" else p0
                d_str = f"M {_f(s_end[0])},{_f(s_end[1])} Q {_f(ctrl_x)},{_f(ctrl_y)} {_f(e_end[0])},{_f(e_end[1])}"
                t = max(0.05, min(0.95, label_pos))
                lx = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * ctrl_x + t ** 2 * p1[0]
                ly = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * ctrl_y + t ** 2 * p1[1]
            else:
                p0 = _shape_perimeter_point(s_sh, d_cx, d_cy) if s_sh else (s_cx, s_cy)
                p1 = _shape_perimeter_point(d_sh, s_cx, s_cy) if d_sh else (d_cx, d_cy)
                ux, uy = p1[0] - p0[0], p1[1] - p0[1]
                ul = max(1e-6, math.hypot(ux, uy))
                ux, uy = ux / ul, uy / ul
                sx, sy = ux, uy
                back = 5.2 if op_s in ("->", "=>", "..>", "<->") else (2.4 if op_s == "-|" else 2.2)
                e_end = (p1[0] - ux * back, p1[1] - uy * back)
                s_end = (p0[0] + sx * 5.2, p0[1] + sy * 5.2) if op_s == "<->" else p0
                d_str = f"M {_f(s_end[0])},{_f(s_end[1])} L {_f(e_end[0])},{_f(e_end[1])}"
                t = max(0.05, min(0.95, label_pos))
                lx = p0[0] + (p1[0] - p0[0]) * t
                ly = p0[1] + (p1[1] - p0[1]) * t

        # Explicit vector head geometry
        head_xml: list[str] = []
        px_n, py_n = -uy, ux
        if op_s in ("->", "=>", "..>", "<->"):
            alen, ahw = 6.2, 2.9
            bx, by = p1[0] - ux * alen, p1[1] - uy * alen
            pts = f"{_f(p1[0])},{_f(p1[1])} {_f(bx + px_n * ahw)},{_f(by + py_n * ahw)} {_f(bx - px_n * ahw)},{_f(by - py_n * ahw)}"
            hfill = "#FFFFFF" if (op_s == "..>" or basis == "hedged") else stroke
            head_xml.append(f'<polygon id="head-rel-{rid}" points="{pts}" fill="{hfill}" stroke="{stroke}" stroke-width="0.90" stroke-linejoin="round"/>')
            if op_s == "<->":
                spx, spy = -sy, sx
                sbx, sby = p0[0] + sx * alen, p0[1] + sy * alen
                spts = f"{_f(p0[0])},{_f(p0[1])} {_f(sbx + spx * ahw)},{_f(sby + spy * ahw)} {_f(sbx - spx * ahw)},{_f(sby - spy * ahw)}"
                head_xml.append(f'<polygon id="head-start-rel-{rid}" points="{spts}" fill="{hfill}" stroke="{stroke}" stroke-width="0.90" stroke-linejoin="round"/>')
        elif op_s == "-|":
            th = 5.0
            tx, ty = p1[0] - ux * 1.4, p1[1] - uy * 1.4
            head_xml.append(
                f'<line id="head-rel-{rid}" x1="{_f(tx + px_n * th)}" y1="{_f(ty + py_n * th)}" '
                f'x2="{_f(tx - px_n * th)}" y2="{_f(ty - py_n * th)}" stroke="{stroke}" stroke-width="{_f(max(1.8, sw + 0.45))}" stroke-linecap="round"/>'
            )
        elif op_s == "--":
            head_xml.append(f'<circle id="head-start-rel-{rid}" cx="{_f(p0[0])}" cy="{_f(p0[1])}" r="2.20" fill="{stroke}"/>')
            head_xml.append(f'<circle id="head-rel-{rid}" cx="{_f(p1[0])}" cy="{_f(p1[1])}" r="2.20" fill="{stroke}"/>')

        # Edge label with clean white halo background (borderless, crisp contrast)
        lbl_xml = ""
        disp_lbl = label.strip()
        if cond and cond not in disp_lbl:
            disp_lbl = f"{disp_lbl} ({cond})".strip()
        if disp_lbl:
            fs_l = 7.4
            llx, lly = lx + label_dx, ly + label_dy
            lw = estimate_text_width_pt(disp_lbl, fs_l) + 6.0
            lh = fs_l + 3.4
            lbl_xml = (
                f'<rect id="labelbg-rel-{rid}" x="{_f(llx - lw * 0.5)}" y="{_f(lly - fs_l * 0.85 - 1.2)}" '
                f'width="{_f(lw)}" height="{_f(lh)}" rx="2.5" fill="#FFFFFF" fill-opacity="0.92" stroke="none"/>\n'
                f'<text id="label-rel-{rid}" x="{_f(llx)}" y="{_f(lly)}" text-anchor="middle" '
                f'font-family="{FONT_STACK}" font-size="{_f(fs_l)}" font-weight="600" fill="{stroke}">'
                f'{render_sci_tspans(disp_lbl, fs_l)}</text>'
            )

        g_xml = (
            f'<g id="rel-{rid}" data-from="{_esc(src_id)}" data-to="{_esc(dst_id)}" '
            f'data-op="{_esc(op_s)}" data-basis="{_esc(basis)}" data-label="{_esc(disp_lbl)}" '
            f'data-sources="{_esc(",".join(srcs))}">\n'
            f'<path id="line-rel-{rid}" d="{d_str}" fill="none" stroke="{stroke}" '
            f'stroke-width="{_f(sw)}" stroke-linecap="round" stroke-linejoin="round"{dash_attr}/>\n'
            + "\n".join(head_xml)
            + ("\n" + lbl_xml if lbl_xml else "")
            + "\n</g>"
        )
        self.layers["layer-edges"].append(g_xml)
        self._edges.append({
            "id": rid, "src": src_id, "dst": dst_id, "op": op_s, "verb": label,
            "basis": basis, "cond": cond, "why": why, "dashed": is_dashed, "sources": srcs,
        })
        if is_dashed:
            if "..>" not in self._legend_ops:
                self._legend_ops.append("..>")
            if op_s == "-|" and "-|" not in self._legend_ops:
                self._legend_ops.append("-|")
        elif op_s not in self._legend_ops:
            self._legend_ops.append(op_s)
        return rid

    # -----------------------------------------------------------------------
    # Rich Domain-Native Scientific Illustration Primitives
    # -----------------------------------------------------------------------

    def lattice_slab(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        label: str = "",
        sublabel: str = "",
        rows: int = 2,
        cols: int = 5,
        fill: str = "#E8EDF3",
        stroke: str = "#475569",
        atom_fill: str = "#94A3B8",
        atom_r: float = 5.2,
        label_pos: str = "top-left",
        sid: Optional[str] = None,
    ) -> str:
        """Draw a clean 2D crystal / catalyst / electrode atomic lattice surface."""
        el_id = _clean_id(sid) if sid else self._next_id("slab")
        parts = [
            f'<g id="node-{el_id}" data-node="{el_id}" data-label="{_esc(label)}">',
            f'<rect id="shape-node-{el_id}" x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" '
            f'rx="5.00" fill="{fill}" stroke="{stroke}" stroke-width="1.25"/>',
        ]
        # Atomic lattice circles cleanly below the slab header label (zero header-atom collision or row inversion)
        top_y = y + (max(21.0, h * 0.44) if label else h * 0.25)
        bot_y = y + h - atom_r - (12.0 if sublabel else 6.0)
        r_count = max(1, int(rows))
        if top_y > bot_y:
            mid_y = max(y + (18.0 if label else atom_r + 3.0), min(y + h - atom_r - 3.0, (top_y + bot_y) * 0.5))
            top_y = bot_y = mid_y
            r_count = 1
        elif (bot_y - top_y) < atom_r * 1.6 and r_count > 1:
            r_count = 1
        c_count = max(2, int(cols))
        max_cols_fit = max(2, int((w - 6.0) // max(1.0, atom_r * 2.25)))
        c_eff = min(c_count, max_cols_fit)
        step = w / (c_eff + 1)
        for ri in range(r_count):
            ry = top_y + (bot_y - top_y) * (ri / max(1, r_count - 1)) if r_count > 1 else (top_y + bot_y) * 0.5
            if ri % 2 == 1 and c_eff > 2:
                # Authentic close-packed ABAB interstitial offset (zero kissing/colliding edge atoms)
                for ci in range(c_eff - 1):
                    rx_c = x + step * (ci + 1.5)
                    if x + atom_r + 3.0 <= rx_c <= x + w - atom_r - 3.0:
                        parts.append(
                            f'<circle cx="{_f(rx_c)}" cy="{_f(ry)}" r="{_f(atom_r)}" fill="{atom_fill}" '
                            f'stroke="{stroke}" stroke-width="0.55" opacity="0.88"/>'
                        )
            else:
                for ci in range(c_eff):
                    rx_c = x + step * (ci + 1)
                    if x + atom_r + 3.0 <= rx_c <= x + w - atom_r - 3.0:
                        parts.append(
                            f'<circle cx="{_f(rx_c)}" cy="{_f(ry)}" r="{_f(atom_r)}" fill="{atom_fill}" '
                            f'stroke="{stroke}" stroke-width="0.55" opacity="0.88"/>'
                        )
        if label:
            lx = x + 9.0 if label_pos == "top-left" else x + w - 9.0
            anc = "start" if label_pos == "top-left" else "end"
            parts.append(
                f'<text id="label-node-{el_id}" x="{_f(lx)}" y="{_f(y + 15.0)}" text-anchor="{anc}" '
                f'font-family="{FONT_STACK}" font-size="9.50" font-weight="700" fill="{stroke}">'
                f'{render_sci_tspans(label, 9.5)}</text>'
            )
        if sublabel:
            parts.append(
                f'<text id="sublabel-{el_id}" x="{_f(x + w * 0.5)}" y="{_f(y + h - 4.5)}" text-anchor="middle" '
                f'font-family="{FONT_STACK}" font-size="7.20" fill="#475569">{render_sci_tspans(sublabel, 7.2)}</text>'
            )
        parts.append("</g>")
        self.layers["layer-structures"].append("\n".join(parts))
        self._shapes[el_id] = {"x": x, "y": y, "w": w, "h": h, "shape": "rect"}
        return el_id

    def nanoparticle(
        self,
        cx: float,
        cy: float,
        r: float = 18.0,
        *,
        core_label: str = "Ag",
        shell_count: int = 10,
        core_fill: str = "#E2E8F0",
        core_stroke: str = "#64748B",
        shell_fill: str = "#D97706",
        shell_stroke: str = "#92400E",
        shell_r: float = 4.2,
        nid: Optional[str] = None,
    ) -> str:
        """Draw a core-shell or surface-decorated catalyst nanoparticle."""
        el_id = _clean_id(nid) if nid else self._next_id("np")
        parts = [
            f'<g id="{el_id}">',
            f'<circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r)}" fill="{core_fill}" stroke="{core_stroke}" stroke-width="1.10"/>',
        ]
        for i in range(max(4, int(shell_count))):
            ang = 2.0 * math.pi * i / max(4, int(shell_count))
            sx = cx + (r - shell_r * 0.3) * math.cos(ang)
            sy = cy + (r - shell_r * 0.3) * math.sin(ang)
            parts.append(
                f'<circle cx="{_f(sx)}" cy="{_f(sy)}" r="{_f(shell_r)}" fill="{shell_fill}" stroke="{shell_stroke}" stroke-width="0.65"/>'
            )
        if core_label:
            parts.append(
                f'<text id="lbl-{el_id}" x="{_f(cx)}" y="{_f(cy + 3.0)}" text-anchor="middle" '
                f'font-family="{FONT_STACK}" font-size="8.00" font-weight="700" fill="#334155">{_esc(core_label)}</text>'
            )
        parts.append("</g>")
        self.layers["layer-structures"].append("\n".join(parts))
        return el_id

    def molecule(
        self,
        cx: float,
        cy: float,
        *,
        atoms: Optional[list[tuple[str, str, float]]] = None,
        label: str = "",
        spacing: float = 9.5,
        mid: Optional[str] = None,
    ) -> str:
        """Draw a clean ball-and-stick small molecule (e.g. CO, H2O, CO2)."""
        el_id = _clean_id(mid) if mid else self._next_id("mol")
        atom_list_raw = atoms or [("C", "#334155", 5.2), ("O", "#DC2626", 5.2)]
        atom_list: list[tuple[str, str, float]] = []
        for item in atom_list_raw:
            if isinstance(item, str):
                atom_list.append((item, "#334155", 5.2))
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                atom_list.append((str(item[0]), str(item[1]), 5.2))
            elif isinstance(item, (tuple, list)) and len(item) >= 3:
                atom_list.append((str(item[0]), str(item[1]), float(item[2])))
        n = len(atom_list)
        start_x = cx - (n - 1) * spacing * 0.5
        parts = [f'<g id="{el_id}">']
        for i, (_sym, col, rad) in enumerate(atom_list):
            ax = start_x + i * spacing
            parts.append(f'<circle cx="{_f(ax)}" cy="{_f(cy)}" r="{_f(rad)}" fill="{col}" stroke="#FFFFFF" stroke-width="0.60"/>')
        if label:
            max_r = max(a[2] for a in atom_list)
            parts.append(
                f'<text id="lbl-{el_id}" x="{_f(cx)}" y="{_f(cy - max_r - 3.5)}" text-anchor="middle" '
                f'font-family="{FONT_STACK}" font-size="8.00" font-weight="700" fill="#0F172A">{render_sci_tspans(label, 8.0)}</text>'
            )
        parts.append("</g>")
        self.layers["layer-structures"].append("\n".join(parts))
        return el_id

    def membrane_bilayer(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        thickness: float = 11.0,
        head_r: float = 2.6,
        head_fill: str = "#F5D0A9",
        stroke: str = "#B45309",
        label: str = "",
        bid: Optional[str] = None,
    ) -> str:
        """Draw a clean phospholipid bilayer barrier along a straight span (non-overlapping with nodes)."""
        el_id = _clean_id(bid) if bid else self._next_id("bilayer")
        dx, dy = x2 - x1, y2 - y1
        dist = max(12.0, math.hypot(dx, dy))
        ux, uy = dx / dist, dy / dist
        nx, ny = -uy, ux
        step = max(6.4, head_r * 2.55)
        cnt = max(2, int(dist // step))
        parts = [f'<g id="motif-{el_id}">']
        half = thickness * 0.5
        for i in range(cnt + 1):
            t = i / max(1, cnt)
            mx, my = x1 + dx * t, y1 + dy * t
            hx1, hy1 = mx + nx * half, my + ny * half
            hx2, hy2 = mx - nx * half, my - ny * half
            # Subtle tails connecting heads
            parts.append(
                f'<line x1="{_f(hx1 - nx * head_r * 0.8 + ux * 0.9)}" y1="{_f(hy1 - ny * head_r * 0.8 + uy * 0.9)}" '
                f'x2="{_f(hx2 + nx * head_r * 0.8 + ux * 0.9)}" y2="{_f(hy2 + ny * head_r * 0.8 + uy * 0.9)}" '
                f'stroke="{stroke}" stroke-width="0.55" opacity="0.65"/>'
            )
            parts.append(
                f'<line x1="{_f(hx1 - nx * head_r * 0.8 - ux * 0.9)}" y1="{_f(hy1 - ny * head_r * 0.8 - uy * 0.9)}" '
                f'x2="{_f(hx2 + nx * head_r * 0.8 - ux * 0.9)}" y2="{_f(hy2 + ny * head_r * 0.8 - uy * 0.9)}" '
                f'stroke="{stroke}" stroke-width="0.55" opacity="0.65"/>'
            )
            parts.append(f'<circle cx="{_f(hx1)}" cy="{_f(hy1)}" r="{_f(head_r)}" fill="{head_fill}" stroke="{stroke}" stroke-width="0.65"/>')
            parts.append(f'<circle cx="{_f(hx2)}" cy="{_f(hy2)}" r="{_f(head_r)}" fill="{head_fill}" stroke="{stroke}" stroke-width="0.65"/>')
        if label:
            parts.append(
                f'<text id="lbl-{el_id}" x="{_f(x1 + 4.0)}" y="{_f(y1 - half - head_r - 3.5)}" '
                f'font-family="{FONT_STACK}" font-size="7.60" font-weight="700" fill="{stroke}">{_esc(label)}</text>'
            )
        parts.append("</g>")
        self.layers["layer-structures"].append("\n".join(parts))
        return el_id

    def dna_promoter(
        self,
        x: float,
        y: float,
        w: float = 110.0,
        *,
        gene_label: str = "Target Gene",
        tss_x_frac: float = 0.65,
        marks: Optional[list[Any]] = None,
        stroke: str = "#334155",
        did: Optional[str] = None,
    ) -> str:
        """Draw a DNA promoter track with bent transcription-start arrow and optional epigenetic mark lollipops."""
        el_id = _clean_id(did) if did else self._next_id("dna")
        tss_x = x + w * tss_x_frac
        parts = [
            f'<g id="{el_id}">',
            f'<line x1="{_f(x)}" y1="{_f(y)}" x2="{_f(x + w)}" y2="{_f(y)}" stroke="{stroke}" stroke-width="1.60" stroke-linecap="round"/>',
            f'<path d="M {_f(tss_x)},{_f(y)} L {_f(tss_x)},{_f(y - 12.0)} L {_f(tss_x + 14.0)},{_f(y - 12.0)}" '
            f'fill="none" stroke="#1E6B4B" stroke-width="1.30" stroke-linecap="round" stroke-linejoin="round"/>',
            f'<polygon points="{_f(tss_x + 17.5)},{_f(y - 12.0)} {_f(tss_x + 12.0)},{_f(y - 14.8)} {_f(tss_x + 12.0)},{_f(y - 9.2)}" fill="#1E6B4B"/>',
        ]
        raw_marks = list(marks or [])
        norm_marks: list[tuple[float, str, str]] = []
        for mi, mk in enumerate(raw_marks):
            dflt_frac = 0.22 + 0.34 * (mi / max(1, len(raw_marks)))
            if isinstance(mk, str):
                norm_marks.append((dflt_frac, mk, "#B83B2C"))
            elif isinstance(mk, (tuple, list)) and len(mk) == 2:
                norm_marks.append((float(mk[0]), str(mk[1]), "#B83B2C"))
            elif isinstance(mk, (tuple, list)) and len(mk) >= 3:
                norm_marks.append((float(mk[0]), str(mk[1]), str(mk[2])))
        for fi, (frac, mlbl, mcol) in enumerate(norm_marks):
            mx = x + w * frac
            parts.append(f'<line x1="{_f(mx)}" y1="{_f(y)}" x2="{_f(mx)}" y2="{_f(y - 9.5)}" stroke="{mcol}" stroke-width="0.95"/>')
            parts.append(f'<circle cx="{_f(mx)}" cy="{_f(y - 11.5)}" r="3.20" fill="{mcol}" stroke="#FFFFFF" stroke-width="0.50"/>')
            if mlbl:
                parts.append(
                    f'<text id="dna-m-{el_id}-{fi}" x="{_f(mx)}" y="{_f(y - 17.5)}" text-anchor="middle" '
                    f'font-family="{FONT_STACK}" font-size="6.80" font-weight="700" fill="{mcol}">{_esc(mlbl)}</text>'
                )
        if gene_label:
            parts.append(
                f'<text id="dna-g-{el_id}" x="{_f(tss_x + 20.0)}" y="{_f(y - 9.2)}" font-family="{FONT_STACK}" '
                f'font-size="8.00" font-weight="700" font-style="italic" fill="#1E6B4B">{_esc(gene_label)}</text>'
            )
        parts.append("</g>")
        self.layers["layer-structures"].append("\n".join(parts))
        return el_id

    def callout_card(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        heading: str = "",
        big_value: str = "",
        lines: Optional[list[str]] = None,
        bar_ratios: Optional[list[tuple[str, float, str]]] = None,
        fill: str = "#F8FAFC",
        stroke: str = "#CBD5E1",
        accent: str = "#B91C1C",
        cid: Optional[str] = None,
    ) -> str:
        """Draw a clean scientific callout / metric / clinical-evidence card."""
        el_id = _clean_id(cid) if cid else self._next_id("card")
        parts = [
            f'<g id="{el_id}">',
            f'<rect x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" rx="6.00" fill="{fill}" stroke="{stroke}" stroke-width="1.05"/>',
        ]
        cy = y + 14.0
        if heading:
            parts.append(
                f'<text id="card-h-{el_id}" x="{_f(x + 9.0)}" y="{_f(cy)}" font-family="{FONT_STACK}" '
                f'font-size="8.40" font-weight="700" fill="{accent}">{render_sci_tspans(heading, 8.4)}</text>'
            )
            cy += 12.5
        if big_value:
            parts.append(
                f'<text id="card-v-{el_id}" x="{_f(x + 9.0)}" y="{_f(cy + 4.0)}" font-family="{FONT_STACK}" '
                f'font-size="14.50" font-weight="700" fill="{accent}">{render_sci_tspans(big_value, 14.5)}</text>'
            )
            cy += 18.0
        for li, ln in enumerate(lines or []):
            for wi, wln in enumerate(wrap_lines(ln, max(30.0, w - 18.0), 7.4)):
                parts.append(
                    f'<text id="card-l-{el_id}-{li}-{wi}" x="{_f(x + 9.0)}" y="{_f(cy)}" font-family="{FONT_STACK}" '
                    f'font-size="7.40" fill="#334155">{render_sci_tspans(wln, 7.4)}</text>'
                )
                cy += 10.2
        if bar_ratios:
            bx, by, bw, bh = x + 9.0, y + h - 22.0, max(20.0, w - 18.0), 8.5
            tot = max(1e-6, sum(float(r[1]) for r in bar_ratios))
            cur_x = bx
            for bi, (blbl, bval, bcol) in enumerate(bar_ratios):
                seg_w = bw * (float(bval) / tot)
                parts.append(f'<rect x="{_f(cur_x)}" y="{_f(by)}" width="{_f(seg_w)}" height="{_f(bh)}" rx="1.5" fill="{bcol}"/>')
                if blbl:
                    parts.append(
                        f'<text id="card-b-{el_id}-{bi}" x="{_f(cur_x + seg_w * 0.5)}" y="{_f(by + bh + 9.5)}" text-anchor="middle" '
                        f'font-family="{FONT_STACK}" font-size="6.80" font-weight="600" fill="#334155">{_esc(blbl)}</text>'
                    )
                cur_x += seg_w
        parts.append("</g>")
        self.layers["layer-structures"].append("\n".join(parts))
        return el_id

    def embed_svg(
        self,
        svg_path: Union[str, Path],
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        panel_id: str = "b",
        title: str = "",
        data_meta: Optional[dict[str, Any]] = None,
    ) -> str:
        """Embed a native Matplotlib or child editable vector SVG cleanly with unique ID prefixing."""
        p = Path(svg_path)
        svg_txt = p.read_text(encoding="utf-8")
        pid = _clean_id(panel_id)
        root = _prefix_svg_ids(svg_txt, f"p{pid}_")

        # Parse child viewBox / dimensions
        vb_s = root.attrib.get("viewBox", "")
        nums = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", vb_s)]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            vx, vy, vw, vh = nums
        else:
            def _num_pt(val: str, dflt: float) -> float:
                m = re.match(r"\s*([0-9.]+)\s*(pt|px|mm|in)?", str(val or ""), re.I)
                if not m:
                    return dflt
                u = (m.group(2) or "pt").lower()
                k = {"pt": 1.0, "px": 0.75, "mm": PT_PER_MM, "in": 72.0}.get(u, 1.0)
                return float(m.group(1)) * k
            vx, vy = 0.0, 0.0
            vw = _num_pt(root.attrib.get("width", ""), w)
            vh = _num_pt(root.attrib.get("height", ""), h)

        sx = w / max(1e-6, vw)
        sy = h / max(1e-6, vh)
        sc = min(sx, sy)
        ox = x + (w - vw * sc) * 0.5 - vx * sc
        oy = y + (h - vh * sc) * 0.5 - vy * sc

        # Extract child <defs> and body elements cleanly (drop <metadata>, scope Matplotlib global * CSS)
        inner_xml: list[str] = []
        for ch in list(root):
            tag_l = ch.tag.split("}")[-1].lower()
            if tag_l == "metadata":
                continue
            if tag_l == "defs":
                for dch in list(ch):
                    if dch.tag.split("}")[-1].lower() == "style" and dch.text:
                        dch.text = re.sub(r"(^|[\s,}])\*\s*\{", rf"\1#panel-{pid} *{{", dch.text)
            # Drop Matplotlib's outer full-canvas white rectangle so it composites cleanly
            if tag_l == "g" and (ch.attrib.get("id") or "").endswith("figure_1"):
                for sub in list(ch):
                    if (sub.attrib.get("id") or "").endswith("patch_1"):
                        ch.remove(sub)
                        break
            s_el = ET.tostring(ch, encoding="unicode")
            # Strip noisy default ns0: prefixes on tags AND attributes cleanly
            s_el = re.sub(r'\s+xmlns:ns\d+="[^"]+"', "", s_el)
            s_el = re.sub(r"<(/?)ns\d+:", r"<\1", s_el)
            s_el = re.sub(r"(\s)ns\d+:", r"\1", s_el)
            inner_xml.append(s_el)

        if title:
            self.panel_letter(panel_id, x, y - 5.0, title=title)
        meta_attrs = ""
        if isinstance(data_meta, dict):
            _SAFE_META_KEYS = ("panel_id", "file_name", "sheet", "col_range", "data_id", "key_col", "err_col")
            for mk in _SAFE_META_KEYS:
                mv = data_meta.get(mk)
                if mv is not None and str(mv).strip() != "" and isinstance(mv, (str, int, float)):
                    meta_attrs += f' data-{_clean_id(mk)}="{_esc(str(mv))}"'
        g_xml = (
            f'<g id="panel-{pid}" data-kind="panel" data-panel="{pid}"{meta_attrs} '
            f'transform="translate({_f(ox)},{_f(oy)}) scale({_f(sc)})">\n'
            + "\n".join(inner_xml)
            + "\n</g>"
        )
        self.layers["layer-panels"].append(g_xml)
        self._panels.append({
            "panel_id": pid, "svg_source": str(p.name), "title": title,
            "x": x, "y": y, "w": w, "h": h, "meta": data_meta or {},
        })
        return pid

    def legend(
        self,
        x: float,
        y: float,
        *,
        items: Optional[list[tuple[str, str]]] = None,
        cn: Optional[bool] = None,
        font_size: float = 7.4,
    ) -> None:
        """Draw a compact horizontal visual-grammar legend strip matching ONLY drawn edge types."""
        use_cn = _has_cjk(self.title + self.caption) if cn is None else bool(cn)
        entries: list[tuple[str, str]] = []
        if items is not None:
            entries = list(items)
        else:
            for op in self._legend_ops:
                st = EDGE_STYLES.get(op)
                if not st:
                    continue
                lbl = st["legend_cn"] if use_cn else st["legend"]
                entries.append((op, lbl))
        if not entries:
            return
        self._legend_drawn = True
        parts = ['<g id="box-legend-grammar">']
        cx, cy = x, y
        max_x = self.w - 10.0
        row_h = font_size + 5.5
        for i, (op, lbl) in enumerate(entries):
            st = EDGE_STYLES.get(op, EDGE_STYLES["->"])
            col = st["stroke"]
            dash = ' stroke-dasharray="3.5,2.5"' if (op == "..>" or st.get("dash")) else ""
            item_w = 23.0 + estimate_text_width_pt(lbl, font_size) + 12.0
            if cx > x + 1.0 and cx + item_w > max_x:
                cx = x
                cy += row_h
            sw_x1, sw_x2, sw_y = cx, cx + 18.0, cy - 2.6
            if op == "-|":
                parts.append(f'<line id="legend-swatch-{i}" x1="{_f(sw_x1)}" y1="{_f(sw_y)}" x2="{_f(sw_x2 - 2.0)}" y2="{_f(sw_y)}" stroke="{col}" stroke-width="1.35"/>')
                parts.append(f'<line x1="{_f(sw_x2 - 1.5)}" y1="{_f(sw_y - 3.6)}" x2="{_f(sw_x2 - 1.5)}" y2="{_f(sw_y + 3.6)}" stroke="{col}" stroke-width="1.80" stroke-linecap="round"/>')
            elif op == "--":
                parts.append(f'<line id="legend-swatch-{i}" x1="{_f(sw_x1 + 2.0)}" y1="{_f(sw_y)}" x2="{_f(sw_x2 - 2.0)}" y2="{_f(sw_y)}" stroke="{col}" stroke-width="1.30"/>')
                parts.append(f'<circle cx="{_f(sw_x1 + 2.0)}" cy="{_f(sw_y)}" r="2.0" fill="{col}"/>')
                parts.append(f'<circle cx="{_f(sw_x2 - 2.0)}" cy="{_f(sw_y)}" r="2.0" fill="{col}"/>')
            elif op == "<->":
                parts.append(f'<line id="legend-swatch-{i}" x1="{_f(sw_x1 + 4.5)}" y1="{_f(sw_y)}" x2="{_f(sw_x2 - 4.5)}" y2="{_f(sw_y)}" stroke="{col}" stroke-width="1.35"{dash}/>')
                parts.append(
                    f'<polygon points="{_f(sw_x1)},{_f(sw_y)} {_f(sw_x1 + 5.2)},{_f(sw_y - 2.5)} {_f(sw_x1 + 5.2)},{_f(sw_y + 2.5)}" '
                    f'fill="{col}" stroke="{col}" stroke-width="0.85"/>'
                )
                parts.append(
                    f'<polygon points="{_f(sw_x2)},{_f(sw_y)} {_f(sw_x2 - 5.2)},{_f(sw_y - 2.5)} {_f(sw_x2 - 5.2)},{_f(sw_y + 2.5)}" '
                    f'fill="{col}" stroke="{col}" stroke-width="0.85"/>'
                )
            else:
                parts.append(f'<line id="legend-swatch-{i}" x1="{_f(sw_x1)}" y1="{_f(sw_y)}" x2="{_f(sw_x2 - 4.5)}" y2="{_f(sw_y)}" stroke="{col}" stroke-width="1.35"{dash}/>')
                hfill = "#FFFFFF" if op == "..>" else col
                parts.append(
                    f'<polygon points="{_f(sw_x2)},{_f(sw_y)} {_f(sw_x2 - 5.2)},{_f(sw_y - 2.5)} {_f(sw_x2 - 5.2)},{_f(sw_y + 2.5)}" '
                    f'fill="{hfill}" stroke="{col}" stroke-width="0.85"/>'
                )
            parts.append(
                f'<text id="legend-lbl-{i}" x="{_f(sw_x2 + 5.0)}" y="{_f(cy)}" font-family="{FONT_STACK}" '
                f'font-size="{_f(font_size)}" fill="#334155">{_esc(lbl)}</text>'
            )
            cx = sw_x2 + 5.0 + estimate_text_width_pt(lbl, font_size) + 14.0
        parts.append("</g>")
        self.layers["layer-annotations"].append("\n".join(parts))

    def add_calc(
        self, cid: str, op: str, a: Any, b: Any, value: float,
        sources: Union[str, list[str], None] = None, *, unit: str = "", a_ref: str = "", b_ref: str = "",
    ) -> None:
        rec: dict[str, Any] = {"id": _clean_id(cid), "op": op, "a": a, "b": b, "value": float(value), "sources": _split_sources(sources)}
        if unit: rec["unit"] = unit
        if a_ref: rec["a_ref"] = a_ref
        if b_ref: rec["b_ref"] = b_ref
        self._calcs.append(rec)

    def add_gap(self, kind: str, about: str, note: str, sources: Union[str, list[str], None] = None) -> None:
        self._gaps.append({"kind": kind, "about": about, "note": note, "sources": _split_sources(sources)})

    def add_edit(self, kind: str, target: str, new_value: str, sources: Union[str, list[str], None] = None) -> None:
        self._edits.append({"kind": kind, "target": target, "new_value": new_value, "sources": _split_sources(sources)})

    def build_claims(self) -> dict[str, Any]:
        return {
            "schema": "claims.v1",
            "figure": {
                "title": self.title,
                "kind": self.kind,
                "journal": self.journal,
                "size": self.size,
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "scale": self.scale,
                "caption": self.caption,
                "caption_sources": self.caption_sources,
            },
            "groups": self._groups,
            "nodes": self._nodes,
            "edges": self._edges,
            "panels": self._panels,
            "calcs": self._calcs,
            "gaps": self._gaps,
            "edits": self._edits,
        }

    def _max_content_y(self) -> float:
        """Compute lowest bottom Y coordinate (pt) across all placed primitives, panels, and raw SVG shapes."""
        max_y = 0.0
        for d in self._shapes.values():
            try:
                max_y = max(max_y, float(d.get("y", 0.0)) + float(d.get("h", 0.0)))
            except (TypeError, ValueError):
                pass
        for p in self._panels:
            try:
                max_y = max(max_y, float(p.get("y", 0.0)) + float(p.get("h", 0.0)))
            except (TypeError, ValueError):
                pass
        # Also scan raw SVG shapes/texts placed via add_raw / text / legend (exclude layer-panels local coords!)
        for lname in ("layer-compartments", "layer-structures", "layer-nodes", "layer-edges", "layer-annotations"):
            for frag in (self.layers.get(lname) or []):
                for m in re.finditer(r"<rect\b[^>]*>", frag):
                    tag_s = m.group(0)
                    my = re.search(r'\by="([-+]?\d+(?:\.\d+)?)"', tag_s)
                    mh = re.search(r'\bheight="([-+]?\d+(?:\.\d+)?)"', tag_s)
                    if my and mh:
                        max_y = max(max_y, float(my.group(1)) + float(mh.group(1)))
                for m in re.finditer(r"<(?:circle|ellipse)\b[^>]*>", frag):
                    tag_s = m.group(0)
                    mc = re.search(r'\bcy="([-+]?\d+(?:\.\d+)?)"', tag_s)
                    mr = re.search(r'\b(?:ry|r)="([-+]?\d+(?:\.\d+)?)"', tag_s)
                    if mc and mr:
                        max_y = max(max_y, float(mc.group(1)) + float(mr.group(1)))
                for m in re.finditer(r"<text\b[^>]*\by=\"([-+]?\d+(?:\.\d+)?)\"", frag):
                    max_y = max(max_y, float(m.group(1)) + 4.0)
                for m in re.finditer(r"<line\b[^>]*>", frag):
                    tag_s = m.group(0)
                    for ky in (r'\by1="([-+]?\d+(?:\.\d+)?)"', r'\by2="([-+]?\d+(?:\.\d+)?)"'):
                        ml = re.search(ky, tag_s)
                        if ml:
                            max_y = max(max_y, float(ml.group(1)))
        return max_y

    def to_svg(self) -> str:
        # Auto-draw caption cleanly at bottom if provided; auto-expand canvas height if caption would collide with content
        extra_ann: list[str] = []
        if self.caption:
            cap_fs = round(7.2 * self._ty_scale, 2)
            cap_lh = round(9.4 * self._ty_scale, 2)
            cap_lines = wrap_lines(self.caption, max(100.0, self.w - 28.0), cap_fs)
            cap_y = self.h - max(10.0, len(cap_lines) * cap_lh + 4.0)
            max_y = self._max_content_y()
            if max_y > 0.0 and (cap_y - cap_fs) < (max_y + 4.0):
                cap_y = round(max_y + cap_fs + 10.0, 2)
                needed_h = cap_y + max(0, len(cap_lines) - 1) * cap_lh + cap_fs + 8.0
                if needed_h > self.h:
                    self.h = round(needed_h, 2)
                    self.height_mm = round(self.h / PT_PER_MM, 2)
            buf = [
                f'<text id="fig-caption" x="14.00" y="{_f(cap_y)}" font-family="{self._font_stack}" '
                f'font-size="{_f(cap_fs)}" fill="#475569">'
            ]
            for i, ln in enumerate(cap_lines):
                if i == 0:
                    buf.append(f'<tspan x="14.00">{render_sci_tspans(ln, cap_fs)}</tspan>')
                else:
                    buf.append(f'<tspan x="14.00" dy="{_f(cap_lh)}">{render_sci_tspans(ln, cap_fs)}</tspan>')
            buf.append("</text>")
            extra_ann.append("".join(buf))

        # LCA DOM nesting: physically nest parented nodes & sub-compartments inside their parent <g id="group-...">
        comp_items = list(self.layers.get("layer-compartments") or [])
        node_items = list(self.layers.get("layer-nodes") or [])
        g_idx_by_id: dict[str, int] = {}
        for idx_g, gxml in enumerate(comp_items):
            mg = re.search(r'<g\s+id="group-([^"]+)"', gxml)
            if mg:
                g_idx_by_id[mg.group(1)] = idx_g
        g_parent: dict[str, str] = {
            g["id"]: _clean_id(g["parent"]) for g in self._groups if g.get("parent") and _clean_id(g["parent"]) in g_idx_by_id and _clean_id(g["parent"]) != g["id"]
        }
        n_parent: dict[str, str] = {
            n["id"]: _clean_id(n["parent"]) for n in self._nodes if n.get("parent") and _clean_id(n["parent"]) in g_idx_by_id
        }
        g_children: dict[str, list[str]] = {gid: [] for gid in g_idx_by_id}
        kept_nodes: list[str] = []
        for nxml in node_items:
            mn = re.search(r'<g\s+id="node-([^"]+)"', nxml)
            if mn and mn.group(1) in n_parent:
                g_children[n_parent[mn.group(1)]].append(nxml)
            else:
                kept_nodes.append(nxml)
        nested_g_ids: set[str] = set()
        if g_parent or any(g_children.values()):
            def _g_depth(gid: str) -> int:
                d, cur, seen_d = 0, gid, set()
                while cur in g_parent and cur not in seen_d:
                    seen_d.add(cur); cur = g_parent[cur]; d += 1
                return d
            for gid in sorted(g_idx_by_id.keys(), key=_g_depth, reverse=True):
                kids = g_children.get(gid) or []
                if kids:
                    gxml = comp_items[g_idx_by_id[gid]]
                    pos_c = gxml.rfind("</g>")
                    if pos_c >= 0:
                        comp_items[g_idx_by_id[gid]] = gxml[:pos_c] + "\n" + "\n".join(kids) + "\n</g>"
                if gid in g_parent:
                    pg = g_parent[gid]
                    g_children[pg].insert(0, comp_items[g_idx_by_id[gid]])
                    nested_g_ids.add(gid)
            comp_items = [gxml for idx_g, gxml in enumerate(comp_items) if not any(g_idx_by_id.get(ng) == idx_g for ng in nested_g_ids)]

        bg_rect = (
            f'<rect id="canvas-bg" x="0.00" y="0.00" width="{_f(self.w)}" height="{_f(self.h)}" '
            f'fill="{self.bg}" stroke="none"/>'
        )
        parts: list[str] = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            f'width="{_f(self.width_mm)}mm" height="{_f(self.height_mm)}mm" '
            f'viewBox="0 0 {_f(self.w)} {_f(self.h)}" data-kind="{_esc(self.kind)}" '
            f'data-scale="{_esc(self.scale)}" data-journal="{_esc(self.journal)}">',
            f'<title>{_esc(self.title or "Scientific Schematic")}</title>',
            f'<desc>{_esc(self.caption or self.title or "Editable layered scientific figure")}</desc>',
        ]
        if self.defs:
            parts.append("<defs>\n" + "\n".join(self.defs) + "\n</defs>")

        layer_order = (
            "layer-background",
            "layer-compartments",
            "layer-structures",
            "layer-nodes",
            "layer-edges",
            "layer-panels",
            "layer-annotations",
        )
        for lname in layer_order:
            items = comp_items if lname == "layer-compartments" else (kept_nodes if lname == "layer-nodes" else list(self.layers.get(lname) or []))
            if lname == "layer-background":
                items.insert(0, bg_rect)
            if lname == "layer-annotations" and extra_ann:
                items.extend(extra_ann)
            parts.append(f'<g id="{lname}" inkscape:groupmode="layer" inkscape:label="{lname}">')
            if items:
                parts.append("\n".join(items))
            parts.append("</g>")
        parts.append("</svg>\n")
        return "\n".join(parts)

    def save(self, svg_path: Union[str, Path], claims_path: Optional[Union[str, Path]] = None) -> Path:
        sp = Path(svg_path)
        _prim = os.environ.get("FIG_PRIMARY_SVG", "").strip()
        _redir = os.environ.get("FIG_OUTPUT_SVG", "").strip()
        if _prim and _redir:
            try:
                if sp.resolve() == Path(_prim).resolve():
                    sp = Path(_redir)
            except Exception:
                pass
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_bytes(self.to_svg().replace("\r\n", "\n").encode("utf-8"))
        cp = Path(claims_path) if claims_path is not None else sp.with_suffix(".claims.json")
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_bytes((json.dumps(self.build_claims(), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return sp

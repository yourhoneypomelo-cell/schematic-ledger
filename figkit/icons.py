"""Pure-SVG deterministic scientific vector iconography & sculpted compartment motifs.

Grounded in published Nature, Science, Cell, Nature Reviews, Nature Catalysis,
Nature Energy, Nature Methods, Nature Cell Biology, and Molecular Cell figures.

Constraints honored:
- 100% pure Python stdlib; zero external icon assets, zero <image>, zero <marker>.
- Deterministic 2-decimal SVG coordinates and unique element IDs (ED2).
- Every decorative stroke >= 0.55 pt (safe under LY7 print-scale verification).
- Strictly universal scientific concepts and visual forms (zero case-specific hardcoding, P11).
"""
from __future__ import annotations

import math
import re
from typing import Optional
from xml.sax.saxutils import escape

from . import MEMBRANE_STYLE


def _f(v: float) -> str:
    if abs(v) < 0.005:
        v = 0.0
    return f"{v:.2f}"


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})


# ---------------------------------------------------------------------------
# Color shading utilities for subtle Nature Reviews editorial gradients
# ---------------------------------------------------------------------------

def _hex_to_rgb(hex_col: str) -> tuple[int, int, int]:
    h = (hex_col or "#64748B").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6:
        return (100, 116, 139)
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return (100, 116, 139)


def mix_hex(c1: str, c2: str, t: float) -> str:
    """Blend hex c1 -> c2 by factor t in [0, 1]."""
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    w = max(0.0, min(1.0, t))
    r = int(round(r1 * (1.0 - w) + r2 * w))
    g = int(round(g1 * (1.0 - w) + g2 * w))
    b = int(round(b1 * (1.0 - w) + b2 * w))
    return f"#{r:02X}{g:02X}{b:02X}"


def lighten_hex(hex_col: str, amount: float = 0.45) -> str:
    return mix_hex(hex_col, "#FFFFFF", amount)


def darken_hex(hex_col: str, amount: float = 0.22) -> str:
    return mix_hex(hex_col, "#0F172A", amount)


# ---------------------------------------------------------------------------
# Group / compartment motif inference & sculpted pure-SVG rendering
# ---------------------------------------------------------------------------

_EXPLICIT_BIO_MEMBRANE_RE = re.compile(
    r"\b(?:bilayer|lipid\s+bilayer|phospholipid|plasma\s+membrane|cell\s+membrane|"
    r"mitochondrial\s+(?:outer|inner)?\s*membrane|omm|imm|er\s+membrane|nuclear\s+membrane|"
    r"golgi\s+membrane|lysosomal\s+membrane|endosomal\s+membrane|thylakoid\s+membrane|"
    r"outer\s+membrane|inner\s+membrane)\b|细胞膜|双分子层|脂质双层|线粒体膜|质膜|核膜",
    re.I,
)
_BARE_MEMBRANE_RE = re.compile(r"\bmembrane\b", re.I)
_NON_BIO_MEMBRANE_RE = re.compile(
    r"\b(?:nafion|proton[- ]exchange|ion[- ]exchange|filtration|ultrafiltration|nanofiltration|"
    r"dialysis|reverse\s+osmosis|polymer\s+membrane|separator\s+membrane|gas[- ]separation|"
    r"lamellar|mof|cof|mxene|graphene|ceramic|zeolite|pvdf|ptfe|nanochannel|sub[- ]?nanochannel|"
    r"porous|osmotic|composite|separator|pem|aem|inorganic|polymer|oxide|perovskite|electrolyte|"
    r"tcpp|go\s+membrane|2d\s+membrane|metal[- ]organic)\b|"
    r"质子交换膜|离子交换膜|滤膜|隔膜|层状膜|陶瓷膜|无机膜|复合膜|渗透膜|纳米通道|多孔膜",
    re.I,
)
_NUCLEUS_KW_RE = re.compile(r"\b(?:nucleus|nuclear|chromatin|nucleoplasm)\b|细胞核|染色质", re.I)
_NON_BIO_NUCLEUS_RE = re.compile(r"\b(?:nmr|nuclear\s+magnetic|atomic\s+nucle\w*|nuclear\s+(?:reactor|fission|fusion|spin|physics))\b|核磁共振|原子核", re.I)
_MITO_KW_RE = re.compile(r"\b(?:mitochondri\w*|cristae)\b|线粒体", re.I)
_CATALYST_KW_RE = re.compile(
    r"\b(?:active\s+sites?|surface\s+sites?|catalyst|catalytic|electrode|electrochemical\s+interface|metal\s+interface|tandem\s+site|cathode|anode|ni\(oh\)|cu\s+site|pt\s+site)\b|活性位点|双位点|催化|电极表面|电极界面",
    re.I,
)
_CYTO_KW_RE = re.compile(r"\b(?:cytoplasm|cytosol\w*|intracellular|extracellular)\b|细胞质|胞质|胞外", re.I)
_EXPLICIT_STAGE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:step|stage|phase|module|part|tier)\s*[0-9ivxIVX]+|第\s*[0-9一二三四五六七八九十]+\s*[步阶段部分]|(?:步骤|阶段|模块)\s*[0-9一二三四五六七八九十]+|[0-9]+(?:\.[0-9]+)?[\s.:：、)\]])",
    re.I,
)


def has_explicit_stage_prefix(label: str) -> bool:
    """Return True when a workflow group header already starts with an explicit step/stage number."""
    return bool(_EXPLICIT_STAGE_PREFIX_RE.match((label or "").strip()))


def infer_group_motif(
    style: str,
    label: str,
    figure_kind: str,
    *,
    is_bio_context: Optional[bool] = None,
) -> str:
    """Classify a group into a sculpted CNS compartment visual form."""
    st = (style or "").strip().lower()
    lbl = label or ""
    if st in ("membrane", "bilayer"):
        if _NON_BIO_MEMBRANE_RE.search(lbl) or is_bio_context is False:
            return "compartment"
        return "membrane"
    if st in ("nucleus", "nuclear", "chromatin"):
        return "nucleus"
    if st in ("mitochondria", "mitochondrion"):
        return "mitochondria"
    if st in ("catalyst", "surface", "electrode"):
        return "catalyst"
    if st in ("stage", "workflow"):
        return "workflow_stage"
    if st in ("device", "stack"):
        return "device_stack"

    if not _NON_BIO_MEMBRANE_RE.search(lbl):
        if _EXPLICIT_BIO_MEMBRANE_RE.search(lbl):
            return "membrane"
        if _BARE_MEMBRANE_RE.search(lbl) and is_bio_context is True:
            return "membrane"
    if _NUCLEUS_KW_RE.search(lbl) and not _NON_BIO_NUCLEUS_RE.search(lbl):
        return "nucleus"
    if _MITO_KW_RE.search(lbl):
        return "mitochondria"
    if figure_kind != "structure" and _CATALYST_KW_RE.search(lbl):
        return "catalyst"
    if figure_kind == "workflow":
        return "workflow_stage"
    if figure_kind == "structure":
        return "device_stack"
    if _CYTO_KW_RE.search(lbl):
        return "cytoplasm"
    return "compartment"


# Distinct muted metallic sphere tones for tandem dual-site / multi-site catalytic slabs
_CATALYST_SLAB_PALETTES = (
    # Cool platinum / nickel-slate lattice
    {"base": "#E3EAF2", "line": "#5B7390", "hi": "#F4F8FC", "mid": "#8FA7C2", "stroke": "#4B627D", "hdr": "#1E3A5F"},
    # Warm burnished copper / gold-bronze lattice
    {"base": "#F4E8DC", "line": "#9A6942", "hi": "#FCF4EC", "mid": "#C99262", "stroke": "#855632", "hdr": "#5C3718"},
    # Muted jade / alloy-teal lattice
    {"base": "#E2F0EC", "line": "#4B7E71", "hi": "#F2FAF7", "mid": "#7EB0A3", "stroke": "#3B6B5F", "hdr": "#1C4A3C"},
    # Soft plum / oxide lattice
    {"base": "#ECE7F3", "line": "#735F8F", "hi": "#F7F4FB", "mid": "#A28FBC", "stroke": "#5C4978", "hdr": "#413059"},
)


def catalyst_palette_for_group(label: str, group_index: int) -> dict[str, str]:
    """Choose a harmonized metallic catalyst slab tone (warm copper for Cu/Au/Fe labels, cool slate otherwise)."""
    lbl = label or ""
    if re.search(r"\b(?:Cu|Au|Fe|Co)\b", lbl):
        return _CATALYST_SLAB_PALETTES[1]
    if re.search(r"\b(?:Ag|Pt|Pd|Ni|Ru|Ir|Ti)\b", lbl):
        return _CATALYST_SLAB_PALETTES[0]
    return _CATALYST_SLAB_PALETTES[group_index % len(_CATALYST_SLAB_PALETTES)]


def render_catalyst_lattice_motif(
    gid: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    pal: dict[str, str],
) -> list[str]:
    """Render an authentic Nature Catalysis / Nature Reviews Chemistry 2-row atomic-lattice surface slab."""
    slab_h = 11.2
    y_surf = ry + rh - slab_h
    if rw < 24.0 or rh < 28.0:
        return []
    out = [
        f'      <g id="motif-group-{_esc(gid)}" class="catalyst-slab">',
        f'        <rect x="{_f(rx + 0.6)}" y="{_f(y_surf)}" width="{_f(rw - 1.2)}" height="{_f(slab_h - 0.6)}" '
        f'rx="3.60" ry="3.60" fill="{_esc(pal["base"])}" fill-opacity="0.88" stroke="none"/>',
        f'        <line x1="{_f(rx + 2.0)}" y1="{_f(y_surf)}" x2="{_f(rx + rw - 2.0)}" y2="{_f(y_surf)}" '
        f'stroke="{_esc(pal["line"])}" stroke-width="0.72" stroke-opacity="0.78"/>',
    ]
    # Staggered 2-row atomic crystal spheres along the catalytic substrate
    atom_r = 2.25
    pitch = 5.6
    y_row1 = y_surf + 3.2
    y_row2 = y_surf + 7.6
    x_start = rx + 5.0
    x_end = rx + rw - 5.0
    cx = x_start
    row_idx = 0
    while cx <= x_end:
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(y_row1)}" r="{_f(atom_r)}" '
            f'fill="url(#grad-atom-{_esc(gid)})" stroke="{_esc(pal["stroke"])}" stroke-width="0.56"/>'
        )
        cx += pitch
        row_idx += 1
    cx = x_start + pitch * 0.5
    while cx <= x_end - 1.5:
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(y_row2)}" r="{_f(atom_r)}" '
            f'fill="url(#grad-atom-{_esc(gid)})" stroke="{_esc(pal["stroke"])}" stroke-width="0.56" fill-opacity="0.88"/>'
        )
        cx += pitch
    out.append("      </g>")
    return out


def render_membrane_bilayer_motif(
    gid: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    header_h: float,
    band_cy: Optional[float] = None,
) -> list[str]:
    """Render an authentic Nature Reviews / Science horizontal repeating phospholipid bilayer ribbon.

    Membrane proteins draw on top of this layer so they sit naturally embedded across the bilayer!
    """
    y_mid = band_cy if band_cy is not None else (ry + header_h + (rh - header_h) * 0.52)
    # Keep the bilayer band comfortably inside the group vertical span below the header
    min_mid = ry + header_h + 9.5
    max_mid = ry + rh - 9.5
    if min_mid < max_mid:
        y_mid = max(min_mid, min(max_mid, y_mid))
    half_band = 6.8
    head_r = 1.85
    pitch = 5.4
    x1 = rx + 2.0
    x2 = rx + rw - 2.0
    m_stroke = MEMBRANE_STYLE["stroke"]
    m_core = MEMBRANE_STYLE["outer_fill"]
    m_head = "#E4D5BE"
    m_tail = "#A8967E"

    out = [
        f'      <g id="motif-group-{_esc(gid)}" class="membrane-bilayer">',
        # Translucent warm-stone hydrophobic lipid core band
        f'        <rect x="{_f(x1)}" y="{_f(y_mid - half_band)}" width="{_f(max(4.0, x2 - x1))}" '
        f'height="{_f(half_band * 2.0)}" rx="3.20" ry="3.20" '
        f'fill="{_esc(m_core)}" fill-opacity="0.72" stroke="none"/>',
        # Bilayer hydrophobic midplane guide (keeps class="membrane-inner" selector intact!)
        f'        <line id="bilayer-group-{_esc(gid)}" class="membrane-inner" '
        f'x1="{_f(x1 + 2.0)}" y1="{_f(y_mid)}" x2="{_f(x2 - 2.0)}" y2="{_f(y_mid)}" '
        f'stroke="{_esc(m_stroke)}" stroke-width="0.60" stroke-opacity="0.40" stroke-dasharray="2.5,2.5"/>',
    ]
    # Repeating hydrophilic head beads + paired delicate hydrophobic tails along top & bottom leaflets
    cx = x1 + 3.4
    top_y = y_mid - half_band
    bot_y = y_mid + half_band
    while cx <= x2 - 3.0:
        # Paired tails (top leaflet downward, bottom leaflet upward)
        out.append(
            f'        <path d="M {_f(cx - 0.72)},{_f(top_y + head_r - 0.1)} '
            f'Q {_f(cx - 1.15)},{_f(y_mid - 2.5)} {_f(cx - 0.58)},{_f(y_mid - 0.8)} '
            f'M {_f(cx + 0.72)},{_f(top_y + head_r - 0.1)} '
            f'Q {_f(cx + 1.15)},{_f(y_mid - 2.5)} {_f(cx + 0.58)},{_f(y_mid - 0.8)} '
            f'M {_f(cx - 0.72)},{_f(bot_y - head_r + 0.1)} '
            f'Q {_f(cx - 1.15)},{_f(y_mid + 2.5)} {_f(cx - 0.58)},{_f(y_mid + 0.8)} '
            f'M {_f(cx + 0.72)},{_f(bot_y - head_r + 0.1)} '
            f'Q {_f(cx + 1.15)},{_f(y_mid + 2.5)} {_f(cx + 0.58)},{_f(y_mid + 0.8)}" '
            f'fill="none" stroke="{_esc(m_tail)}" stroke-width="0.60" stroke-linecap="round"/>'
        )
        # Top & bottom hydrophilic head circles
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(top_y)}" r="{_f(head_r)}" '
            f'fill="{_esc(m_head)}" stroke="{_esc(m_stroke)}" stroke-width="0.60"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(bot_y)}" r="{_f(head_r)}" '
            f'fill="{_esc(m_head)}" stroke="{_esc(m_stroke)}" stroke-width="0.60"/>'
        )
        cx += pitch
    out.append("      </g>")
    return out


def render_nucleus_motif(
    gid: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    header_h: float,
    header_align: str,
    stroke: str,
    header_text_w: float = 0.0,
) -> list[str]:
    """Render inner concentric dashed nuclear-pore envelope + miniature corner DNA double helix."""
    inset = 2.65
    out = [f'      <g id="motif-group-{_esc(gid)}" class="nucleus-envelope">']
    if rw > 12.0 and rh > 12.0:
        out.append(
            f'        <rect x="{_f(rx + inset)}" y="{_f(ry + inset)}" '
            f'width="{_f(rw - 2.0 * inset)}" height="{_f(rh - 2.0 * inset)}" rx="8.50" ry="8.50" '
            f'fill="none" stroke="{_esc(stroke)}" stroke-width="0.60" stroke-opacity="0.72" '
            f'stroke-dasharray="9.0,4.2"/>'
        )
    # Subtle miniature DNA double-helix accent in the free corner of the header bar (guarded against long titles)
    if rw >= max(110.0, header_text_w + 46.0) and header_align != "middle":
        dna_x = (rx + rw - 28.0) if header_align != "end" else (rx + 12.0)
        dna_y = ry + header_h * 0.52
        out.append(
            f'        <g opacity="0.65">'
            f'<path d="M {_f(dna_x)},{_f(dna_y - 2.4)} C {_f(dna_x + 4.5)},{_f(dna_y - 2.4)} '
            f'{_f(dna_x + 4.5)},{_f(dna_y + 2.4)} {_f(dna_x + 9.0)},{_f(dna_y + 2.4)} '
            f'C {_f(dna_x + 13.5)},{_f(dna_y + 2.4)} {_f(dna_x + 13.5)},{_f(dna_y - 2.4)} {_f(dna_x + 18.0)},{_f(dna_y - 2.4)}" '
            f'fill="none" stroke="{_esc(stroke)}" stroke-width="0.80" stroke-linecap="round"/>'
            f'<path d="M {_f(dna_x)},{_f(dna_y + 2.4)} C {_f(dna_x + 4.5)},{_f(dna_y + 2.4)} '
            f'{_f(dna_x + 4.5)},{_f(dna_y - 2.4)} {_f(dna_x + 9.0)},{_f(dna_y - 2.4)} '
            f'C {_f(dna_x + 13.5)},{_f(dna_y - 2.4)} {_f(dna_x + 13.5)},{_f(dna_y + 2.4)} {_f(dna_x + 18.0)},{_f(dna_y + 2.4)}" '
            f'fill="none" stroke="{_esc(lighten_hex(stroke, 0.25))}" stroke-width="0.80" stroke-linecap="round"/>'
            f'<line x1="{_f(dna_x + 2.2)}" y1="{_f(dna_y - 1.8)}" x2="{_f(dna_x + 2.2)}" y2="{_f(dna_y + 1.8)}" stroke="{_esc(stroke)}" stroke-width="0.56"/>'
            f'<line x1="{_f(dna_x + 9.0)}" y1="{_f(dna_y - 2.0)}" x2="{_f(dna_x + 9.0)}" y2="{_f(dna_y + 2.0)}" stroke="{_esc(stroke)}" stroke-width="0.56"/>'
            f'<line x1="{_f(dna_x + 15.8)}" y1="{_f(dna_y - 1.8)}" x2="{_f(dna_x + 15.8)}" y2="{_f(dna_y + 1.8)}" stroke="{_esc(stroke)}" stroke-width="0.56"/>'
            f'</g>'
        )
    out.append("      </g>")
    return out


def render_mitochondria_motif(
    gid: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    stroke: str,
) -> list[str]:
    """Render inner mitochondrial double membrane with delicate cristae fold accent."""
    inset = 2.8
    if rw < 24.0 or rh < 24.0:
        return []
    out = [
        f'      <g id="motif-group-{_esc(gid)}" class="mitochondria-envelope">',
        f'        <rect x="{_f(rx + inset)}" y="{_f(ry + inset)}" '
        f'width="{_f(rw - 2.0 * inset)}" height="{_f(rh - 2.0 * inset)}" rx="10.00" ry="10.00" '
        f'fill="none" stroke="{_esc(stroke)}" stroke-width="0.60" stroke-opacity="0.72"/>',
    ]
    # Delicate cristae scallops along bottom-right edge
    y_b = ry + rh - inset
    x_s = rx + rw * 0.62
    if rw > 80.0:
        d = (
            f"M {_f(x_s)},{_f(y_b)} "
            f"Q {_f(x_s + 3.0)},{_f(y_b - 5.5)} {_f(x_s + 6.0)},{_f(y_b)} "
            f"Q {_f(x_s + 9.0)},{_f(y_b - 5.5)} {_f(x_s + 12.0)},{_f(y_b)} "
            f"Q {_f(x_s + 15.0)},{_f(y_b - 5.5)} {_f(x_s + 18.0)},{_f(y_b)}"
        )
        out.append(f'        <path d="{d}" fill="none" stroke="{_esc(stroke)}" stroke-width="0.60" stroke-opacity="0.65"/>')
    out.append("      </g>")
    return out


def render_workflow_stage_badge(
    gid: str,
    cx: float,
    cy: float,
    stage_num: int,
    stroke: str,
    header_bg: str,
    header_text: str,
    font_stack: str,
) -> list[str]:
    """Render a sleek Nature Reviews circled step number badge beside workflow stage headers."""
    return [
        f'      <g id="stage-badge-{_esc(gid)}" class="stage-badge">',
        f'        <circle cx="{_f(cx)}" cy="{_f(cy)}" r="5.30" fill="{_esc(lighten_hex(header_bg, 0.25))}" '
        f'stroke="{_esc(stroke)}" stroke-width="0.68"/>',
        f'        <text id="stage-num-{_esc(gid)}" x="{_f(cx)}" y="{_f(cy + 2.2)}" text-anchor="middle" '
        f'font-family="{_esc(font_stack)}" font-size="6.40" font-weight="700" fill="{_esc(header_text)}">{stage_num}</text>',
        '      </g>',
    ]


# ---------------------------------------------------------------------------
# 24 Universal Pure-SVG Scientific Node Icons (Discipline + Form Matched)
# ---------------------------------------------------------------------------

def infer_node_icon(ntype: str, label: str, shape: str = "", explicit_icon: str = "") -> str:
    """Select an appropriate crisp pure-SVG scientific vector glyph (universal rules, zero hardcoding)."""
    exp = (explicit_icon or "").strip().lower()
    if exp == "none":
        return ""
    if exp:
        return exp

    nt = (ntype or "default").strip().lower()
    lbl = (label or "").strip()
    low = lbl.lower()

    # 1. Proteomics / experimental workflow micro-icons (Cell & Nature Reviews Drug Discovery style)
    if re.search(r"\b(?:proteome|phosphoproteome|acetylome|lc-?ms|ms/ms|mass\s+spec\w*|spectr\w*|omics)\b", low):
        return "spectrum"
    if re.search(r"\b(?:digest\w*|cleav\w*|proteolys\w*|trypsin|lys-?c|nuclease|cut)\b", low):
        return "scissors"
    if re.search(r"\b(?:immuno\w*|antibod\w*|antibody\s+capture|affinity\s+capture|immuno-?capture|hla|mhc|affinity\s+purif)\b", low):
        return "antibody"
    if re.search(r"\b(?:lysis|lysate|pulveriz\w*|homogen\w*|sample\s+prep|tissue)\b", low):
        return "tube"
    if re.search(r"\b(?:enrich\w*|purif\w*|imac|chromatog\w*|filtrat\w*|elut\w*)\b", low) or (
        re.search(r"\bcolumn\b", low)
        and not re.search(r"\b(?:table|data|matrix|csv|excel|header|layout|feature|statist\w*|pathway|metabol\w*|bioinform\w*|comput\w*|single[- ]?col|double[- ]?col)\b", low)
    ):
        return "column"
    if re.search(r"\b(?:tmt\w*|label(?:ing)?|isotop\w*|barcod\w*|multiplex)\b", low):
        return "tag"
    if re.search(r"\b(?:profil\w*)\b", low):
        return "spectrum"

    # 2. Device / materials / energy architecture icons (Nature Energy / Nature Materials style)
    if re.search(r"\b(?:absorber|perovskite|photoactive|pbi3|solar|photon|light\s+harvest)\b", low):
        return "absorber"
    if re.search(r"\b(?:etl|htl|transport|collector|hole\s+transport|electron\s+transport)\b", low):
        return "transport"
    if re.search(r"\b(?:mxene|nanosheet|2d\s+material|graphene|additive|passivat\w*)\b", low) or nt == "material":
        return "nanosheet"
    if nt == "substrate" and re.search(r"\b(?:pvdf|ptfe|polymer|porous|glass|quartz|pdms|support|nylon|cellulose|polyimide|pet|wafer)\b", low):
        return "nanosheet"
    if nt in ("electrode", "substrate") or re.search(r"\b(?:contact|electrode|cathode|anode|ito|fto|substrate)\b", low):
        if re.search(r"\b(?:pvdf|ptfe|polymer|porous|glass|quartz|pdms|support)\b", low) and not re.search(r"\b(?:electrode|cathode|anode|ito|fto)\b", low):
            return "nanosheet"
        return "electrode"
    if re.search(r"\b(?:recombin\w*|excessive|defect|trap|damage|stress)\b", low) and not re.search(
        r"\b(?:cerebellar|cardiac|birth|neural|congenital|genetic|developmental|clinical|patient|disease|syndrome|neurolog\w*)\b",
        low,
    ):
        return "defect"
    if nt == "metric" or re.search(r"\b(?:pce|efficiency|fe\s*=|yield|score)\b", low) or (
        re.search(r"\bselectivity\b", low)
        and not re.search(r"\b(?:mitophagy|autophagy|phagocytosis|transport|exclusion|permeat\w*)\b", low)
    ):
        return "metric"

    # 3. Biology / signaling / epigenetic / redox / ferroptosis icons (Nature Reviews & Science style)
    if re.search(r"\b(?:ferroptosis|apoptosis|pyroptosis|necrosis|cell\s+death|lipid\s+peroxid\w*)\b", low):
        return "ferroptosis"
    if nt == "clinical" or re.search(r"\b(?:patient|cohort|clinical|survival|prognos\w*)\b", low):
        return "clinical"
    if nt in ("phenotype", "cell") or re.search(r"\b(?:metastasis|fibrosis|emt|invasion|tumor|tumour|cancer|proliferat\w*)\b", low):
        return "cell"
    if nt == "gene" or re.search(r"\b(?:gene|genes|dna|chromatin|histone|promoter|transcrip\w*|mrna|rna|h3k\w*|h4k\w*|repressive\s+mark|epigenet\w*)\b", low):
        return "dna"
    if nt == "receptor" or re.search(r"\b(?:receptor|(?:ion|membrane|calcium|potassium|sodium|chloride)\s+channel|transporter|frizzled|lrp|egfr|slc\d|gpcr|porin)\b", low):
        return "receptor"
    if nt == "complex" or re.search(r"\b(?:complex|scaffold|dimer|trimer|assembly|ribosome|tcf/lef)\b", low):
        return "complex"
    if nt in ("checkpoint", "decision") or re.search(r"\b(?:redox|checkpoint|gate|switch|sensor)\b", low):
        return "redox"
    if nt in ("drug", "ligand", "modifier") or re.search(r"\b(?:agonist|antagonist|inhibitor|drug|ligand|mimic|cytokine|dkk|sfrp|tgf|metformin)\b", low):
        return "drug"
    if (nt in ("catalyst", "site") or re.search(r"\b(?:catalyst|active\s+site|alloy)\b", low)) or (
        (nt == "surface" or re.search(r"\bsurface\b", low))
        and not re.search(r"\b(?:zeta|potential|charge|charged|hydrophil\w*|hydrophob\w*|wettabil\w*|contact\s+angle|roughness)\b", low)
    ):
        return "catalyst"
    if nt in ("molecule", "metabolite", "species", "intermediate", "product") or re.search(
        r"(?:H2O|CO2|NO3|NO2|NH3|O2|COH\*|\*CH|GSH|NADPH|ATP|ROS|oxygenate|feedstock)", lbl
    ):
        return "molecule"
    if nt in ("kinase", "enzyme", "phosphatase", "protein", "tf"):
        return "enzyme"
    if nt in ("process", "step", "module", "method", "output"):
        return "gear"
    if nt == "layer":
        return "nanosheet"
    return ""


def render_node_icon_svg(
    icon_name: str,
    cx: float,
    cy: float,
    size: float,
    stroke_hex: str,
    accent_hex: str,
    fill_hex: str,
    elem_id: str,
) -> list[str]:
    """Render one crisp, restrained Nature Reviews vector icon centered at (cx, cy)."""
    if not icon_name:
        return []
    r = size * 0.5
    s = size
    tint = lighten_hex(accent_hex, 0.62)
    mid = lighten_hex(accent_hex, 0.28)
    ink = darken_hex(stroke_hex, 0.08)
    out = [f'      <g id="icon-node-{_esc(elem_id)}" class="node-icon" data-icon="{_esc(icon_name)}">']

    if icon_name == "molecule":
        # Crisp ball-and-stick triatomic molecule glyph (H2O / NO3- / CO2 / NH3 / intermediates)
        a_x, a_y = cx, cy - r * 0.30
        b_x, b_y = cx - r * 0.64, cy + r * 0.42
        c_x, c_y = cx + r * 0.64, cy + r * 0.42
        out.append(
            f'        <line x1="{_f(a_x)}" y1="{_f(a_y)}" x2="{_f(b_x)}" y2="{_f(b_y)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.90" stroke-linecap="round"/>'
        )
        out.append(
            f'        <line x1="{_f(a_x)}" y1="{_f(a_y)}" x2="{_f(c_x)}" y2="{_f(c_y)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.90" stroke-linecap="round"/>'
        )
        out.append(
            f'        <circle cx="{_f(a_x)}" cy="{_f(a_y)}" r="{_f(r * 0.42)}" '
            f'fill="{_esc(mid)}" stroke="{_esc(ink)}" stroke-width="0.68"/>'
        )
        out.append(
            f'        <circle cx="{_f(b_x)}" cy="{_f(b_y)}" r="{_f(r * 0.30)}" '
            f'fill="#FFFFFF" stroke="{_esc(ink)}" stroke-width="0.65"/>'
        )
        out.append(
            f'        <circle cx="{_f(c_x)}" cy="{_f(c_y)}" r="{_f(r * 0.30)}" '
            f'fill="#FFFFFF" stroke="{_esc(ink)}" stroke-width="0.65"/>'
        )

    elif icon_name == "catalyst":
        # Faceted crystalline catalyst surface cluster (3 close-packed spheres + active star)
        out.append(
            f'        <line x1="{_f(cx - r * 0.85)}" y1="{_f(cy + r * 0.68)}" x2="{_f(cx + r * 0.85)}" y2="{_f(cy + r * 0.68)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.80" stroke-linecap="round"/>'
        )
        for dx, dy, rad, fl in (
            (-r * 0.45, r * 0.25, r * 0.34, tint),
            (r * 0.45, r * 0.25, r * 0.34, tint),
            (0.0, -r * 0.32, r * 0.38, mid),
        ):
            out.append(
                f'        <circle cx="{_f(cx + dx)}" cy="{_f(cy + dy)}" r="{_f(rad)}" '
                f'fill="{_esc(fl)}" stroke="{_esc(ink)}" stroke-width="0.65"/>'
            )

    elif icon_name == "enzyme":
        # Sculpted bilobed enzymatic protein with catalytic cleft (Nature Reviews style)
        d = (
            f"M {_f(cx + r * 0.72)},{_f(cy - r * 0.38)} "
            f"A {_f(r * 0.82)},{_f(r * 0.82)} 0 1 0 {_f(cx + r * 0.72)},{_f(cy + r * 0.38)} "
            f"L {_f(cx + r * 0.08)},{_f(cy)} Z"
        )
        out.append(
            f'        <path d="{d}" fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.72" stroke-linejoin="round"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx + r * 0.56)}" cy="{_f(cy)}" r="{_f(r * 0.20)}" '
            f'fill="{_esc(accent_hex)}" stroke="none"/>'
        )

    elif icon_name == "receptor":
        # Transmembrane Y-shaped receptor / channel dimer
        out.append(
            f'        <path d="M {_f(cx - r * 0.68)},{_f(cy - r * 0.68)} '
            f'Q {_f(cx - r * 0.12)},{_f(cy - r * 0.15)} {_f(cx - r * 0.18)},{_f(cy + r * 0.78)} '
            f'M {_f(cx + r * 0.68)},{_f(cy - r * 0.68)} '
            f'Q {_f(cx + r * 0.12)},{_f(cy - r * 0.15)} {_f(cx + r * 0.18)},{_f(cy + r * 0.78)}" '
            f'fill="none" stroke="{_esc(ink)}" stroke-width="1.05" stroke-linecap="round"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy - r * 0.48)}" r="{_f(r * 0.26)}" '
            f'fill="{_esc(mid)}" stroke="{_esc(ink)}" stroke-width="0.60"/>'
        )

    elif icon_name == "dna":
        # Crisp miniature DNA double-helix strand (Science / Nature Reviews style)
        x0, x1 = cx - r * 0.82, cx + r * 0.82
        y_top, y_bot = cy - r * 0.45, cy + r * 0.45
        out.append(
            f'        <path d="M {_f(x0)},{_f(y_top)} C {_f(cx - r * 0.25)},{_f(y_top)} '
            f'{_f(cx + r * 0.25)},{_f(y_bot)} {_f(x1)},{_f(y_bot)}" '
            f'fill="none" stroke="{_esc(ink)}" stroke-width="0.90" stroke-linecap="round"/>'
        )
        out.append(
            f'        <path d="M {_f(x0)},{_f(y_bot)} C {_f(cx - r * 0.25)},{_f(y_bot)} '
            f'{_f(cx + r * 0.25)},{_f(y_top)} {_f(x1)},{_f(y_top)}" '
            f'fill="none" stroke="{_esc(accent_hex)}" stroke-width="0.90" stroke-linecap="round"/>'
        )
        for fx in (-0.52, 0.0, 0.52):
            bx = cx + r * fx
            bh = r * (0.36 if abs(fx) > 0.1 else 0.16)
            out.append(
                f'        <line x1="{_f(bx)}" y1="{_f(cy - bh)}" x2="{_f(bx)}" y2="{_f(cy + bh)}" '
                f'stroke="{_esc(ink)}" stroke-width="0.60"/>'
            )

    elif icon_name == "complex":
        # Interlocking multi-subunit protein complex triad
        for dx, dy, fl in (
            (-r * 0.36, -r * 0.26, tint),
            (r * 0.36, -r * 0.26, mid),
            (0.0, r * 0.34, lighten_hex(accent_hex, 0.45)),
        ):
            out.append(
                f'        <circle cx="{_f(cx + dx)}" cy="{_f(cy + dy)}" r="{_f(r * 0.42)}" '
                f'fill="{_esc(fl)}" stroke="{_esc(ink)}" stroke-width="0.66"/>'
            )

    elif icon_name == "drug":
        # Sleek hexagonal aromatic ring / pharmaceutical small molecule
        pts = []
        for k in range(6):
            ang = math.radians(60 * k - 30)
            pts.append(f"{_f(cx + r * 0.78 * math.cos(ang))},{_f(cy + r * 0.78 * math.sin(ang))}")
        out.append(
            f'        <polygon points="{" ".join(pts)}" fill="{_esc(tint)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.72" stroke-linejoin="round"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.36)}" '
            f'fill="none" stroke="{_esc(ink)}" stroke-width="0.60"/>'
        )

    elif icon_name == "ferroptosis":
        # Stylized cell with lipid-peroxidation rupture burst
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.66)}" '
            f'fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.72" stroke-dasharray="3.2,1.6"/>'
        )
        pts = []
        for k in range(8):
            ang = math.radians(45 * k)
            rad = r * (0.48 if k % 2 == 0 else 0.22)
            pts.append(f"{_f(cx + rad * math.cos(ang))},{_f(cy + rad * math.sin(ang))}")
        out.append(
            f'        <polygon points="{" ".join(pts)}" fill="{_esc(accent_hex)}" stroke="none"/>'
        )

    elif icon_name == "cell":
        # Organic cell silhouette with inner nucleus (Nature Reviews Cancer style)
        d = (
            f"M {_f(cx - r * 0.72)},{_f(cy - r * 0.15)} "
            f"C {_f(cx - r * 0.75)},{_f(cy - r * 0.78)} {_f(cx + r * 0.25)},{_f(cy - r * 0.85)} {_f(cx + r * 0.68)},{_f(cy - r * 0.32)} "
            f"C {_f(cx + r * 0.92)},{_f(cy + r * 0.15)} {_f(cx + r * 0.45)},{_f(cy + r * 0.82)} {_f(cx - r * 0.15)},{_f(cy + r * 0.72)} "
            f"C {_f(cx - r * 0.65)},{_f(cy + r * 0.62)} {_f(cx - r * 0.70)},{_f(cy + r * 0.25)} {_f(cx - r * 0.72)},{_f(cy - r * 0.15)} Z"
        )
        out.append(
            f'        <path d="{d}" fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.70"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx - r * 0.08)}" cy="{_f(cy + r * 0.04)}" r="{_f(r * 0.30)}" '
            f'fill="{_esc(mid)}" stroke="{_esc(ink)}" stroke-width="0.60"/>'
        )

    elif icon_name == "clinical":
        # Clean minimalist patient/cohort silhouette
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy - r * 0.40)}" r="{_f(r * 0.30)}" '
            f'fill="{_esc(mid)}" stroke="{_esc(ink)}" stroke-width="0.65"/>'
        )
        d = (
            f"M {_f(cx - r * 0.62)},{_f(cy + r * 0.70)} "
            f"C {_f(cx - r * 0.60)},{_f(cy + r * 0.08)} {_f(cx + r * 0.60)},{_f(cy + r * 0.08)} {_f(cx + r * 0.62)},{_f(cy + r * 0.70)} Z"
        )
        out.append(
            f'        <path d="{d}" fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.68"/>'
        )

    elif icon_name == "redox":
        # Redox / checkpoint balance shield emblem
        d = (
            f"M {_f(cx)},{_f(cy - r * 0.78)} L {_f(cx + r * 0.66)},{_f(cy - r * 0.42)} "
            f"V {_f(cy + r * 0.08)} C {_f(cx + r * 0.66)},{_f(cy + r * 0.50)} {_f(cx)},{_f(cy + r * 0.80)} {_f(cx)},{_f(cy + r * 0.80)} "
            f"C {_f(cx)},{_f(cy + r * 0.80)} {_f(cx - r * 0.66)},{_f(cy + r * 0.50)} {_f(cx - r * 0.66)},{_f(cy + r * 0.08)} "
            f"V {_f(cy - r * 0.42)} Z"
        )
        out.append(
            f'        <path d="{d}" fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.72" stroke-linejoin="round"/>'
        )
        out.append(
            f'        <path d="M {_f(cx - r * 0.25)},{_f(cy + r * 0.02)} L {_f(cx - r * 0.05)},{_f(cy + r * 0.24)} '
            f'L {_f(cx + r * 0.30)},{_f(cy - r * 0.22)}" fill="none" stroke="{_esc(ink)}" stroke-width="0.80" stroke-linecap="round" stroke-linejoin="round"/>'
        )

    elif icon_name == "tube":
        # Microcentrifuge sample tube (Cell proteomics workflow style)
        out.append(
            f'        <path d="M {_f(cx - r * 0.42)},{_f(cy - r * 0.66)} H {_f(cx + r * 0.42)} '
            f'V {_f(cy + r * 0.16)} L {_f(cx)},{_f(cy + r * 0.78)} L {_f(cx - r * 0.42)},{_f(cy + r * 0.16)} Z" '
            f'fill="#FFFFFF" stroke="{_esc(ink)}" stroke-width="0.70" stroke-linejoin="round"/>'
        )
        out.append(
            f'        <path d="M {_f(cx - r * 0.36)},{_f(cy - r * 0.05)} H {_f(cx + r * 0.36)} '
            f'V {_f(cy + r * 0.15)} L {_f(cx)},{_f(cy + r * 0.68)} L {_f(cx - r * 0.36)},{_f(cy + r * 0.15)} Z" '
            f'fill="{_esc(mid)}" stroke="none"/>'
        )
        out.append(
            f'        <line x1="{_f(cx - r * 0.58)}" y1="{_f(cy - r * 0.66)}" x2="{_f(cx + r * 0.58)}" y2="{_f(cy - r * 0.66)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.95" stroke-linecap="round"/>'
        )

    elif icon_name == "antibody":
        # Crisp Y-shaped immunoglobulin capture glyph
        out.append(
            f'        <path d="M {_f(cx)},{_f(cy + r * 0.74)} V {_f(cy + r * 0.02)} '
            f'L {_f(cx - r * 0.62)},{_f(cy - r * 0.62)} M {_f(cx)},{_f(cy + r * 0.02)} '
            f'L {_f(cx + r * 0.62)},{_f(cy - r * 0.62)}" '
            f'fill="none" stroke="{_esc(ink)}" stroke-width="1.00" stroke-linecap="round" stroke-linejoin="round"/>'
        )
        out.append(
            f'        <line x1="{_f(cx - r * 0.28)}" y1="{_f(cy - r * 0.58)}" x2="{_f(cx - r * 0.64)}" y2="{_f(cy - r * 0.22)}" '
            f'stroke="{_esc(accent_hex)}" stroke-width="0.72" stroke-linecap="round"/>'
        )
        out.append(
            f'        <line x1="{_f(cx + r * 0.28)}" y1="{_f(cy - r * 0.58)}" x2="{_f(cx + r * 0.64)}" y2="{_f(cy - r * 0.22)}" '
            f'stroke="{_esc(accent_hex)}" stroke-width="0.72" stroke-linecap="round"/>'
        )

    elif icon_name == "scissors":
        # Molecular cleavage / enzymatic digest scissors (Cell & NRMCB style)
        out.append(
            f'        <line x1="{_f(cx - r * 0.35)}" y1="{_f(cy + r * 0.32)}" x2="{_f(cx + r * 0.68)}" y2="{_f(cy - r * 0.55)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.88" stroke-linecap="round"/>'
        )
        out.append(
            f'        <line x1="{_f(cx - r * 0.35)}" y1="{_f(cy - r * 0.32)}" x2="{_f(cx + r * 0.68)}" y2="{_f(cy + r * 0.55)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.88" stroke-linecap="round"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx - r * 0.48)}" cy="{_f(cy - r * 0.42)}" r="{_f(r * 0.26)}" '
            f'fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.68"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx - r * 0.48)}" cy="{_f(cy + r * 0.42)}" r="{_f(r * 0.26)}" '
            f'fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.68"/>'
        )

    elif icon_name == "column":
        # Affinity enrichment / purification spin column with packed resin bed
        out.append(
            f'        <rect x="{_f(cx - r * 0.42)}" y="{_f(cy - r * 0.72)}" width="{_f(r * 0.84)}" height="{_f(r * 1.16)}" '
            f'rx="1.20" fill="#FFFFFF" stroke="{_esc(ink)}" stroke-width="0.70"/>'
        )
        out.append(
            f'        <rect x="{_f(cx - r * 0.36)}" y="{_f(cy - r * 0.14)}" width="{_f(r * 0.72)}" height="{_f(r * 0.52)}" '
            f'fill="{_esc(mid)}" stroke="none"/>'
        )
        out.append(
            f'        <path d="M {_f(cx - r * 0.22)},{_f(cy + r * 0.44)} L {_f(cx)},{_f(cy + r * 0.80)} L {_f(cx + r * 0.22)},{_f(cy + r * 0.44)}" '
            f'fill="none" stroke="{_esc(ink)}" stroke-width="0.72" stroke-linejoin="round"/>'
        )

    elif icon_name == "tag":
        # Multiplexed isobaric labeling tags (TMT / barcode)
        for dy, fl in ((-r * 0.42, accent_hex), (0.0, mid), (r * 0.42, tint)):
            out.append(
                f'        <rect x="{_f(cx - r * 0.68)}" y="{_f(cy + dy - r * 0.18)}" '
                f'width="{_f(r * 1.36)}" height="{_f(r * 0.34)}" rx="{_f(r * 0.17)}" '
                f'fill="{_esc(fl)}" stroke="{_esc(ink)}" stroke-width="0.58"/>'
            )

    elif icon_name == "spectrum":
        # Mass spectrometry LC-MS/MS peak spectrum (Cell proteomics style)
        yb = cy + r * 0.68
        out.append(
            f'        <line x1="{_f(cx - r * 0.78)}" y1="{_f(yb)}" x2="{_f(cx + r * 0.78)}" y2="{_f(yb)}" '
            f'stroke="{_esc(ink)}" stroke-width="0.72" stroke-linecap="round"/>'
        )
        for dx, h_f, col in ((-0.54, 0.55, ink), (-0.22, 1.15, accent_hex), (0.10, 0.82, ink), (0.42, 1.34, accent_hex), (0.64, 0.42, ink)):
            px = cx + r * dx
            out.append(
                f'        <line x1="{_f(px)}" y1="{_f(yb)}" x2="{_f(px)}" y2="{_f(yb - r * h_f)}" '
                f'stroke="{_esc(col)}" stroke-width="1.05" stroke-linecap="round"/>'
            )

    elif icon_name == "electrode":
        # Conductive metallic electrode / contact stripe icon
        out.append(
            f'        <rect x="{_f(cx - r * 0.76)}" y="{_f(cy - r * 0.46)}" width="{_f(r * 1.52)}" height="{_f(r * 0.92)}" '
            f'rx="1.20" fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.70"/>'
        )
        for dx in (-0.36, 0.0, 0.36):
            out.append(
                f'        <line x1="{_f(cx + r * (dx - 0.16))}" y1="{_f(cy + r * 0.38)}" '
                f'x2="{_f(cx + r * (dx + 0.16))}" y2="{_f(cy - r * 0.38)}" '
                f'stroke="{_esc(ink)}" stroke-width="0.62"/>'
            )

    elif icon_name == "absorber":
        # Photoactive perovskite crystal + incoming solar photon wave
        out.append(
            f'        <polygon points="{_f(cx)},{_f(cy - r * 0.76)} {_f(cx + r * 0.74)},{_f(cy)} '
            f'{_f(cx)},{_f(cy + r * 0.76)} {_f(cx - r * 0.74)},{_f(cy)}" '
            f'fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.72" stroke-linejoin="round"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.28)}" '
            f'fill="{_esc(accent_hex)}" stroke="none"/>'
        )

    elif icon_name == "transport":
        # Charge-carrier transport chevron bands (ETL / HTL)
        for dy in (-r * 0.34, r * 0.34):
            out.append(
                f'        <path d="M {_f(cx - r * 0.62)},{_f(cy + dy)} H {_f(cx + r * 0.56)} '
                f'M {_f(cx + r * 0.26)},{_f(cy + dy - r * 0.24)} L {_f(cx + r * 0.60)},{_f(cy + dy)} '
                f'L {_f(cx + r * 0.26)},{_f(cy + dy + r * 0.24)}" '
                f'fill="none" stroke="{_esc(ink)}" stroke-width="0.82" stroke-linecap="round" stroke-linejoin="round"/>'
            )

    elif icon_name == "nanosheet":
        # Stacked 2D nanosheets / MXene / layered material
        for dy, fl in ((r * 0.38, tint), (0.0, mid), (-r * 0.38, lighten_hex(accent_hex, 0.45))):
            pts = (
                f"{_f(cx)},{_f(cy + dy - r * 0.34)} {_f(cx + r * 0.78)},{_f(cy + dy)} "
                f"{_f(cx)},{_f(cy + dy + r * 0.34)} {_f(cx - r * 0.78)},{_f(cy + dy)}"
            )
            out.append(
                f'        <polygon points="{pts}" fill="{_esc(fl)}" stroke="{_esc(ink)}" stroke-width="0.64" stroke-linejoin="round"/>'
            )

    elif icon_name == "metric":
        # Efficiency / performance upward trend chart icon
        out.append(
            f'        <path d="M {_f(cx - r * 0.72)},{_f(cy - r * 0.64)} V {_f(cy + r * 0.64)} H {_f(cx + r * 0.72)}" '
            f'fill="none" stroke="{_esc(ink)}" stroke-width="0.72" stroke-linecap="round"/>'
        )
        out.append(
            f'        <path d="M {_f(cx - r * 0.48)},{_f(cy + r * 0.36)} L {_f(cx - r * 0.08)},{_f(cy + r * 0.04)} '
            f'L {_f(cx + r * 0.18)},{_f(cy + r * 0.16)} L {_f(cx + r * 0.62)},{_f(cy - r * 0.44)}" '
            f'fill="none" stroke="{_esc(accent_hex)}" stroke-width="1.00" stroke-linecap="round" stroke-linejoin="round"/>'
        )

    elif icon_name == "defect":
        # Recombination / defect lightning spark
        pts = (
            f"{_f(cx + r * 0.18)},{_f(cy - r * 0.78)} {_f(cx - r * 0.46)},{_f(cy + r * 0.06)} "
            f"{_f(cx + r * 0.04)},{_f(cy + r * 0.06)} {_f(cx - r * 0.18)},{_f(cy + r * 0.78)} "
            f"{_f(cx + r * 0.46)},{_f(cy - r * 0.06)} {_f(cx - r * 0.04)},{_f(cy - r * 0.06)}"
        )
        out.append(
            f'        <polygon points="{pts}" fill="{_esc(mid)}" stroke="{_esc(ink)}" stroke-width="0.65" stroke-linejoin="round"/>'
        )

    else:  # "gear" / general process step node
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.56)}" '
            f'fill="{_esc(tint)}" stroke="{_esc(ink)}" stroke-width="0.72"/>'
        )
        out.append(
            f'        <circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.22)}" '
            f'fill="{_esc(accent_hex)}" stroke="none"/>'
        )
        for k in range(6):
            ang = math.radians(60 * k)
            out.append(
                f'        <line x1="{_f(cx + r * 0.56 * math.cos(ang))}" y1="{_f(cy + r * 0.56 * math.sin(ang))}" '
                f'x2="{_f(cx + r * 0.78 * math.cos(ang))}" y2="{_f(cy + r * 0.78 * math.sin(ang))}" '
                f'stroke="{_esc(ink)}" stroke-width="0.80" stroke-linecap="round"/>'
            )

    out.append("      </g>")
    return out

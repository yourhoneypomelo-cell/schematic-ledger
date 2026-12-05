"""figkit: deterministic scientific schematic generation, verification and editing toolkit."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__version__ = "0.3.2"


def _load_preset_json(filename: str) -> dict[str, Any]:
    """Load a bundled JSON preset from `presets/<filename>` with silent empty-dict fallback."""
    try:
        p = Path(__file__).resolve().parent.parent / "presets" / filename
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception:
        pass
    return {}


_PRESET_PALETTES = _load_preset_json("palettes.json")
_PRESET_GRAMMAR = _load_preset_json("grammar.json")

_DEFAULT_VALID_CHARTS = ("bar", "stacked_bar", "line", "hbar", "scatter", "heatmap", "box")
_raw_charts = _PRESET_GRAMMAR.get("chart_types")
_filt_charts = (
    tuple(str(c).strip().lower() for c in _raw_charts if isinstance(c, str) and c.strip())
    if isinstance(_raw_charts, list)
    else ()
)
VALID_CHARTS: tuple[str, ...] = _filt_charts if _filt_charts else _DEFAULT_VALID_CHARTS

EDGE_OPERATORS = ("->", "-|", "--", "=>", "..>", "<->")
FIGURE_KINDS = ("workflow", "structure", "mechanism", "concept")
BASIS_VALUES = ("direct", "perturbation", "hedged", "figure", "workorder")
GAP_KINDS = ("missing", "conflict", "undecidable")

# Journal width presets in mm (final print width).
SIZE_WIDTH_MM = {
    "single": 89.0,
    "1col": 89.0,
    "medium": 120.0,
    "1.5col": 120.0,
    "double": 180.0,
    "2col": 180.0,
    "full": 180.0,
    "wide": 180.0,
}

# Restrained CNS / Nature-Portfolio editorial palette (low-chroma soft fills, refined muted strokes, crisp dark ink).
NODE_STYLES = {
    # Molecules / drugs / ligands / modifiers / metabolites
    "drug":         {"fill": "#FDF6E7", "stroke": "#B07A2A", "accent": "#C88A2E", "rx": 9.0, "text": "#111827"},
    "ligand":       {"fill": "#FDF2EA", "stroke": "#B8603A", "accent": "#C96D44", "rx": 9.0, "text": "#111827"},
    "molecule":     {"fill": "#FCF8E8", "stroke": "#9E7E2E", "accent": "#B59338", "rx": 9.0, "text": "#111827"},
    "metabolite":   {"fill": "#FCF8E8", "stroke": "#9E7E2E", "accent": "#B59338", "rx": 9.0, "text": "#111827"},
    "modifier":     {"fill": "#FDF6E7", "stroke": "#B07A2A", "accent": "#C88A2E", "rx": 7.5, "text": "#111827"},
    # Proteins / kinases / enzymes / catalysts / receptors
    "protein":      {"fill": "#EEF4FA", "stroke": "#3A6A9B", "accent": "#2E6DA4", "rx": 5.5, "text": "#111827"},
    "kinase":       {"fill": "#E8F0F8", "stroke": "#2E5E8E", "accent": "#2B5C8F", "rx": 5.5, "text": "#111827"},
    "enzyme":       {"fill": "#EDF5F9", "stroke": "#387596", "accent": "#2E759E", "rx": 5.5, "text": "#111827"},
    "phosphatase":  {"fill": "#EFEFF8", "stroke": "#555894", "accent": "#6063A3", "rx": 5.5, "text": "#111827"},
    "receptor":     {"fill": "#E8F0F8", "stroke": "#2E5E8E", "accent": "#2B5C8F", "rx": 5.5, "text": "#111827"},
    "complex":      {"fill": "#ECF2F8", "stroke": "#3A6A9B", "accent": "#2E6DA4", "rx": 5.0, "text": "#111827"},
    "catalyst":     {"fill": "#EDF5F9", "stroke": "#387596", "accent": "#2E759E", "rx": 5.5, "text": "#111827"},
    "site":         {"fill": "#EDF5F9", "stroke": "#387596", "accent": "#2E759E", "rx": 4.5, "text": "#111827"},
    "surface":      {"fill": "#EDF5F9", "stroke": "#387596", "accent": "#2E759E", "rx": 4.0, "text": "#111827"},
    "species":      {"fill": "#FCF8E8", "stroke": "#9E7E2E", "accent": "#B59338", "rx": 8.5, "text": "#111827"},
    # Genes / TFs / pathways
    "gene":         {"fill": "#EEF7F3", "stroke": "#2E7D65", "accent": "#268975", "rx": 4.5, "text": "#111827"},
    "tf":           {"fill": "#E6F4EE", "stroke": "#246B56", "accent": "#1F7A68", "rx": 5.5, "text": "#111827"},
    "pathway":      {"fill": "#EEF7F3", "stroke": "#2E7D65", "accent": "#268975", "rx": 4.5, "text": "#111827"},
    "cell":         {"fill": "#F1F8F3", "stroke": "#3A7D56", "accent": "#2F855A", "rx": 7.5, "text": "#111827"},
    "organelle":    {"fill": "#F4F1F8", "stroke": "#6F5A8A", "accent": "#7C6699", "rx": 6.5, "text": "#111827"},
    # Modifications / intermediates / checkpoints
    "modification": {"fill": "#F4F0F8", "stroke": "#6F5A8A", "accent": "#7C6699", "rx": 8.0, "text": "#111827"},
    "intermediate": {"fill": "#F4F0F8", "stroke": "#6F5A8A", "accent": "#7C6699", "rx": 8.0, "text": "#111827"},
    "checkpoint":   {"fill": "#FBF3EB", "stroke": "#B56A35", "accent": "#C9783E", "rx": 5.0, "text": "#111827"},
    "decision":     {"fill": "#FBF3EB", "stroke": "#B56A35", "accent": "#C9783E", "rx": 5.0, "text": "#111827"},
    # Phenotypes / clinical / outputs / products / metrics
    "phenotype":    {"fill": "#FCEFEF", "stroke": "#B54853", "accent": "#C45460", "rx": 5.5, "text": "#111827"},
    "clinical":     {"fill": "#FAF0F4", "stroke": "#964667", "accent": "#AD5277", "rx": 5.5, "text": "#111827"},
    "output":       {"fill": "#EAF6F4", "stroke": "#1F7A68", "accent": "#268975", "rx": 4.5, "text": "#111827"},
    "product":      {"fill": "#EAF6F4", "stroke": "#1F7A68", "accent": "#268975", "rx": 5.5, "text": "#111827"},
    "metric":       {"fill": "#EEF7F3", "stroke": "#2E7D65", "accent": "#268975", "rx": 5.5, "text": "#111827"},
    # Workflow steps, modules, data & conditions
    "process":      {"fill": "#F2F6FA", "stroke": "#3A6A9B", "accent": "#2E6DA4", "rx": 4.0, "text": "#111827"},
    "step":         {"fill": "#F2F6FA", "stroke": "#3A6A9B", "accent": "#2E6DA4", "rx": 4.0, "text": "#111827"},
    "module":       {"fill": "#EEF4FA", "stroke": "#3A6A9B", "accent": "#2E6DA4", "rx": 4.5, "text": "#111827"},
    "method":       {"fill": "#EEF4FA", "stroke": "#3A6A9B", "accent": "#2E6DA4", "rx": 4.5, "text": "#111827"},
    "data":         {"fill": "#F8FAFC", "stroke": "#526071", "accent": "#64748B", "rx": 4.0, "text": "#111827"},
    "sample":       {"fill": "#FCF8E8", "stroke": "#9E7E2E", "accent": "#B59338", "rx": 4.5, "text": "#111827"},
    "condition":    {"fill": "#F4F6F8", "stroke": "#526071", "accent": "#64748B", "rx": 4.5, "text": "#111827"},
    # Device / material layers & substrates
    "layer":        {"fill": "#FAF3E4", "stroke": "#9C6E2E", "accent": "#B58138", "rx": 2.0, "text": "#111827"},
    "material":     {"fill": "#FAF3E4", "stroke": "#9C6E2E", "accent": "#B58138", "rx": 4.0, "text": "#111827"},
    "substrate":    {"fill": "#EAEFF4", "stroke": "#475569", "accent": "#5B6B7D", "rx": 2.5, "text": "#111827"},
    "electrode":    {"fill": "#EAEFF4", "stroke": "#475569", "accent": "#5B6B7D", "rx": 2.0, "text": "#111827"},
    # Neutral / Default (discipline-agnostic)
    "entity":       {"fill": "#F8FAFC", "stroke": "#526071", "accent": "#64748B", "rx": 4.5, "text": "#111827"},
    "default":      {"fill": "#F8FAFC", "stroke": "#526071", "accent": "#64748B", "rx": 4.5, "text": "#111827"},
}

# Distinct muted slab tints for multi-layer device stacks so adjacent layers read cleanly.
_DEFAULT_STRUCTURE_LAYER_CYCLE = (
    {"fill": "#EAEFF4", "stroke": "#475569", "accent": "#5B6B7D"},  # metal/electrode
    {"fill": "#EFEBF5", "stroke": "#6F5A8A", "accent": "#7C6699"},  # HTL
    {"fill": "#FAF2DE", "stroke": "#A6762C", "accent": "#BD8935"},  # absorber
    {"fill": "#E8F0F8", "stroke": "#3A6A9B", "accent": "#2E6DA4"},  # ETL
    {"fill": "#EAF4F8", "stroke": "#387596", "accent": "#2E759E"},  # ITO/substrate
    {"fill": "#EAF6F4", "stroke": "#1F7A68", "accent": "#268975"},
)
_raw_slabs = _PRESET_PALETTES.get("structure_slabs")
if isinstance(_raw_slabs, list) and _raw_slabs and all(isinstance(x, dict) and x.get("fill") and x.get("stroke") for x in _raw_slabs):
    STRUCTURE_LAYER_CYCLE = tuple(
        {
            **(_DEFAULT_STRUCTURE_LAYER_CYCLE[i] if i < len(_DEFAULT_STRUCTURE_LAYER_CYCLE) else {"accent": str(x["stroke"])}),
            "fill": str(x["fill"]),
            "stroke": str(x["stroke"]),
            **({"accent": str(x["accent"])} if x.get("accent") else {}),
        }
        for i, x in enumerate(_raw_slabs)
    )
else:
    STRUCTURE_LAYER_CYCLE = _DEFAULT_STRUCTURE_LAYER_CYCLE

# Restrained low-chroma CNS compartment washes (no loud saturated borders).
_DEFAULT_GROUP_PALETTE = (
    {"fill": "#F7F9FC", "stroke": "#8A9BB0", "header_bg": "#EDF2F7", "header_text": "#1E3A5F"},
    {"fill": "#FBF9F5", "stroke": "#B09A7E", "header_bg": "#F3EDE2", "header_text": "#543D24"},
    {"fill": "#F5FAF8", "stroke": "#7EA396", "header_bg": "#E7F3EE", "header_text": "#1C4A3C"},
    {"fill": "#F9F7FB", "stroke": "#9C8EAD", "header_bg": "#EFEBF5", "header_text": "#46355E"},
)
_raw_groups = _PRESET_PALETTES.get("groups")
GROUP_PALETTE = (
    tuple(
        {
            "fill": str(g["fill"]),
            "stroke": str(g["stroke"]),
            "header_bg": str(g["header_bg"]),
            "header_text": str(g["header_text"]),
        }
        for g in _raw_groups
    )
    if isinstance(_raw_groups, list)
    and _raw_groups
    and all(isinstance(g, dict) and all(g.get(k) for k in ("fill", "stroke", "header_bg", "header_text")) for g in _raw_groups)
    else _DEFAULT_GROUP_PALETTE
)

# Dedicated editorial warm-stone phospholipid bilayer palette for style=membrane / bilayer groups.
_DEFAULT_MEMBRANE_STYLE = {
    "outer_fill": "#EAE2D6",
    "inner_fill": "#FDFBF7",
    "stroke": "#8C7B65",
    "header_bg": "#F3ECE1",
    "header_text": "#4A3B28",
}
_raw_mem = _PRESET_PALETTES.get("membrane_bilayer")
MEMBRANE_STYLE = dict(_DEFAULT_MEMBRANE_STYLE)
if isinstance(_raw_mem, dict):
    for _mk in _DEFAULT_MEMBRANE_STYLE:
        if _raw_mem.get(_mk):
            MEMBRANE_STYLE[_mk] = str(_raw_mem[_mk])

_DEFAULT_EDGE_STYLES = {
    "->":  {"stroke": "#1F7A68", "width": 1.15, "dash": "",        "legend": "Activation / promotion"},
    "-|":  {"stroke": "#B83B35", "width": 1.15, "dash": "",        "legend": "Inhibition / repression"},
    "--":  {"stroke": "#4B5563", "width": 1.10, "dash": "",        "legend": "Binding / association"},
    "=>":  {"stroke": "#2B5C8F", "width": 1.20, "dash": "",        "legend": "Conversion / next step"},
    "..>": {"stroke": "#64748B", "width": 1.05, "dash": "3.5,2.5", "legend": "Proposed / hedged"},
    "<->": {"stroke": "#2E759E", "width": 1.15, "dash": "",        "legend": "Mutual interaction"},
}
EDGE_STYLES = {k: dict(v) for k, v in _DEFAULT_EDGE_STYLES.items()}
_raw_edges_p = _PRESET_PALETTES.get("edges")
if isinstance(_raw_edges_p, dict):
    for _ev in _raw_edges_p.values():
        if isinstance(_ev, dict) and _ev.get("op") in EDGE_STYLES:
            _op = str(_ev["op"])
            if _ev.get("stroke"):
                EDGE_STYLES[_op]["stroke"] = str(_ev["stroke"])
            if "dash" in _ev and isinstance(_ev["dash"], str):
                EDGE_STYLES[_op]["dash"] = _ev["dash"]
_raw_ops_g = _PRESET_GRAMMAR.get("relation_operators")
if isinstance(_raw_ops_g, dict):
    for _op, _gv in _raw_ops_g.items():
        if _op in EDGE_STYLES and isinstance(_gv, dict):
            if _gv.get("stroke"):
                EDGE_STYLES[_op]["stroke"] = str(_gv["stroke"])
            if _gv.get("legend"):
                EDGE_STYLES[_op]["legend"] = str(_gv["legend"])

# Restrained Nature Publishing Group (NPG) / CNS colorblind-aware editorial data palette.
_DEFAULT_DATA_PALETTE = (
    "#2E6DA4",  # editorial slate-blue
    "#D15B47",  # editorial coral-vermilion
    "#268975",  # editorial jade-teal
    "#D49A2A",  # warm ochre-gold
    "#6F5A8A",  # muted editorial plum
    "#548CA8",  # steel cyan
    "#8C564B",  # warm sienna
    "#6B7280",  # neutral slate
)
_raw_data_pal = _PRESET_PALETTES.get("data_cns_editorial")
_filt_data_pal = (
    tuple(str(c).strip() for c in _raw_data_pal if isinstance(c, str) and c.strip().startswith("#"))
    if isinstance(_raw_data_pal, list)
    else ()
)
DATA_PALETTE = _filt_data_pal if len(_filt_data_pal) >= 4 else _DEFAULT_DATA_PALETTE

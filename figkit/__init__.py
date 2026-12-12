"""figkit: deterministic scientific schematic generation, verification and editing toolkit."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

__version__ = "1.0.5"

_PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"
_JOURNAL_CACHE: Optional[dict[str, dict[str, Any]]] = None
_LEXICON_CACHE: Optional[dict[str, Any]] = None

EDGE_OPERATORS = ("->", "-|", "--", "=>", "..>", "<->")
FIGURE_KINDS = ("workflow", "structure", "mechanism", "concept", "chart")
CHART_KINDS = ("bar", "hbar", "line", "scatter", "box", "stacked_bar")
NODE_SHAPES = ("rect", "pill", "capsule", "ellipse", "diamond", "hexagon")
GROUP_STYLES = ("compartment", "bilayer", "membrane", "nucleus", "slab")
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

# Colorblind-aware curated CNS publication palette (restrained desaturated fills, crisp dark strokes).
NODE_STYLES = {
    # Molecules / drugs / ligands / modifiers
    "drug":         {"fill": "#FCF5E5", "stroke": "#9A6324", "accent": "#B87A2E", "rx": 10.0, "text": "#1C2430"},
    "ligand":       {"fill": "#FDF0E4", "stroke": "#A65628", "accent": "#C26D3A", "rx": 10.0, "text": "#1C2430"},
    "molecule":     {"fill": "#FBF7E6", "stroke": "#8F7028", "accent": "#AD8A34", "rx": 10.0, "text": "#1C2430"},
    "metabolite":   {"fill": "#FBF7E6", "stroke": "#8F7028", "accent": "#AD8A34", "rx": 10.0, "text": "#1C2430"},
    "modifier":     {"fill": "#FCF5E5", "stroke": "#9A6324", "accent": "#B87A2E", "rx": 8.0,  "text": "#1C2430"},
    "checkpoint":   {"fill": "#FCF4E3", "stroke": "#9A6324", "accent": "#B87A2E", "rx": 6.0,  "text": "#111827"},
    "decision":     {"fill": "#FCF4E3", "stroke": "#9A6324", "accent": "#B87A2E", "rx": 6.0,  "text": "#111827"},
    "complex":      {"fill": "#F2EEF9", "stroke": "#5E4B8B", "accent": "#735FA3", "rx": 6.0,  "text": "#111827"},
    # Proteins / kinases / enzymes / catalysts / receptors
    "protein":      {"fill": "#EDF4FA", "stroke": "#2C5E8F", "accent": "#3B73A8", "rx": 6.0,  "text": "#111827"},
    "kinase":       {"fill": "#E6F0F8", "stroke": "#275482", "accent": "#356A9E", "rx": 6.0,  "text": "#111827"},
    "enzyme":       {"fill": "#EAF4F8", "stroke": "#2A6B84", "accent": "#36809B", "rx": 6.0,  "text": "#111827"},
    "phosphatase":  {"fill": "#ECEEF9", "stroke": "#444E91", "accent": "#5762A8", "rx": 6.0,  "text": "#111827"},
    "receptor":     {"fill": "#E7F0F9", "stroke": "#28507D", "accent": "#366598", "rx": 6.0,  "text": "#111827"},
    "catalyst":     {"fill": "#DCECF7", "stroke": "#1E5582", "accent": "#2C6FA3", "rx": 6.0,  "text": "#111827"},
    # Genes / TFs / pathways
    "gene":         {"fill": "#E6F5EC", "stroke": "#1E6B4B", "accent": "#2B8560", "rx": 5.0,  "text": "#111827"},
    "tf":           {"fill": "#DEF2E7", "stroke": "#1B5E42", "accent": "#287856", "rx": 6.0,  "text": "#111827"},
    "pathway":      {"fill": "#E6F5EC", "stroke": "#1E6B4B", "accent": "#2B8560", "rx": 5.0,  "text": "#111827"},
    # Modifications / intermediates
    "modification": {"fill": "#F1E8FA", "stroke": "#6B3FA0", "accent": "#7E52B5", "rx": 9.0,  "text": "#1C2430"},
    "intermediate": {"fill": "#F1E8FA", "stroke": "#6B3FA0", "accent": "#7E52B5", "rx": 9.0,  "text": "#1C2430"},
    # Phenotypes / clinical / outputs / products / metrics
    "phenotype":    {"fill": "#FCE8EC", "stroke": "#A62639", "accent": "#BD384B", "rx": 6.0,  "text": "#111827"},
    "clinical":     {"fill": "#FAF0F5", "stroke": "#8A3B62", "accent": "#A34B77", "rx": 6.0,  "text": "#111827"},
    "output":       {"fill": "#E2F4EA", "stroke": "#1E6B4B", "accent": "#2A845E", "rx": 5.0,  "text": "#111827"},
    "product":      {"fill": "#E2F4EA", "stroke": "#1E6B4B", "accent": "#2A845E", "rx": 6.0,  "text": "#111827"},
    "metric":       {"fill": "#ECF7F1", "stroke": "#2B7257", "accent": "#38886A", "rx": 6.0,  "text": "#111827"},
    # Workflow steps & conditions
    "process":      {"fill": "#EFF5FA", "stroke": "#2C6382", "accent": "#3A799C", "rx": 4.0,  "text": "#111827"},
    "condition":    {"fill": "#F3F5F8", "stroke": "#526072", "accent": "#69778A", "rx": 5.0,  "text": "#1C2430"},
    # Device / material layers
    "layer":        {"fill": "#FBF4E4", "stroke": "#8F6124", "accent": "#AD7832", "rx": 2.0,  "text": "#111827"},
    "electrode":    {"fill": "#E8EDF3", "stroke": "#3B4A5E", "accent": "#516278", "rx": 2.0,  "text": "#111827"},
    # Discipline-neutral entities / sites / materials / methods / cells / states / steps / modules
    "entity":       {"fill": "#F7F9FB", "stroke": "#445368", "accent": "#5B6B82", "rx": 6.0,  "text": "#111827"},
    "site":         {"fill": "#EAF4F8", "stroke": "#2A6B84", "accent": "#36809B", "rx": 6.0,  "text": "#111827"},
    "surface":      {"fill": "#E8EDF3", "stroke": "#3B4A5E", "accent": "#516278", "rx": 3.0,  "text": "#111827"},
    "material":     {"fill": "#F2F4F7", "stroke": "#526072", "accent": "#69778A", "rx": 4.0,  "text": "#111827"},
    "method":       {"fill": "#EFF5FA", "stroke": "#2C6382", "accent": "#3A799C", "rx": 4.0,  "text": "#111827"},
    "cell":         {"fill": "#FCF4EC", "stroke": "#9E5A2E", "accent": "#B56D3E", "rx": 9.0,  "text": "#111827"},
    "state":        {"fill": "#F4F1FA", "stroke": "#624E8C", "accent": "#7762A3", "rx": 8.0,  "text": "#111827"},
    "step":         {"fill": "#EFF5FA", "stroke": "#2C6382", "accent": "#3A799C", "rx": 4.0,  "text": "#111827"},
    "module":       {"fill": "#F2F4F7", "stroke": "#445368", "accent": "#5B6B82", "rx": 5.0,  "text": "#111827"},
    # Default
    "default":      {"fill": "#F7F9FB", "stroke": "#445368", "accent": "#5B6B82", "rx": 5.0,  "text": "#111827"},
}

# Distinct slab tints for multi-layer device stacks so adjacent layers read clearly.
STRUCTURE_LAYER_CYCLE = (
    {"fill": "#E8EDF3", "stroke": "#3B4A5E", "accent": "#516278"},  # metal/electrode
    {"fill": "#F2EEF9", "stroke": "#5E4B8B", "accent": "#735FA3"},  # HTL
    {"fill": "#FCF5E5", "stroke": "#9A6324", "accent": "#B87A2E"},  # absorber
    {"fill": "#E6F0F8", "stroke": "#275482", "accent": "#356A9E"},  # ETL
    {"fill": "#EAF4F8", "stroke": "#2A6B84", "accent": "#36809B"},  # ITO/substrate
    {"fill": "#E7F5F2", "stroke": "#256F67", "accent": "#31857C"},
)

GROUP_PALETTE = (
    {"fill": "#F7F6FB", "stroke": "#7C6FA6", "header_bg": "#ECE9F5", "header_text": "#3E3266"},
    {"fill": "#F4F8FB", "stroke": "#5B87AD", "header_bg": "#E5EFF7", "header_text": "#23496B"},
    {"fill": "#F4F9F6", "stroke": "#578F78", "header_bg": "#E5F2EC", "header_text": "#215440"},
    {"fill": "#FBF8F2", "stroke": "#B08A56", "header_bg": "#F4ECE0", "header_text": "#694B20"},
)

EDGE_STYLES = {
    "->":  {"stroke": "#1C6E63", "width": 1.35, "dash": "",    "legend": "Activation / promotion", "legend_cn": "激活 / 促进"},
    "-|":  {"stroke": "#B91C1C", "width": 1.40, "dash": "",    "legend": "Inhibition / repression", "legend_cn": "抑制 / 阻遏"},
    "--":  {"stroke": "#4D5D73", "width": 1.30, "dash": "",    "legend": "Binding / association", "legend_cn": "结合 / 相互作用"},
    "=>":  {"stroke": "#265999", "width": 1.45, "dash": "",    "legend": "Conversion / next step", "legend_cn": "转化 / 下一步"},
    "..>": {"stroke": "#64748B", "width": 1.25, "dash": "4,3", "legend": "Proposed / hedged", "legend_cn": "推测 / 待验证"},
    "<->": {"stroke": "#6D28D9", "width": 1.35, "dash": "",    "legend": "Mutual interaction", "legend_cn": "双向作用"},
}

DATA_PALETTE = (
    "#0072B2",  # blue
    "#D55E00",  # vermillion
    "#009E73",  # bluish green
    "#CC79A7",  # reddish purple
    "#E69F00",  # orange
    "#56B4E9",  # sky blue
    "#332288",  # indigo
    "#882255",  # wine
)


def load_lexicon() -> dict[str, Any]:
    """Load trigger-word lexicon from presets/lexicon.json (cached)."""
    global _LEXICON_CACHE
    if _LEXICON_CACHE is not None:
        return _LEXICON_CACHE
    lp = _PRESETS_DIR / "lexicon.json"
    out: dict[str, Any] = {}
    if lp.is_file():
        try:
            obj = json.loads(lp.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                out = obj
        except Exception:
            pass
    _LEXICON_CACHE = out
    return out


def _hydrate_presets() -> None:
    """Hydrate runtime palettes and grammar constants directly from presets/*.json."""
    global GROUP_PALETTE, DATA_PALETTE
    pal_p = _PRESETS_DIR / "palettes.json"
    if pal_p.is_file():
        try:
            pal_obj = json.loads(pal_p.read_text(encoding="utf-8"))
            if isinstance(pal_obj.get("data_okabe_ito"), list) and len(pal_obj["data_okabe_ito"]) >= 4:
                DATA_PALETTE = tuple(str(c) for c in pal_obj["data_okabe_ito"] if c)
            if isinstance(pal_obj.get("groups"), list) and len(pal_obj["groups"]) >= 4:
                grps = [
                    g for g in pal_obj["groups"]
                    if isinstance(g, dict) and {"fill", "stroke", "header_bg", "header_text"} <= set(g.keys())
                ]
                if grps:
                    GROUP_PALETTE = tuple(grps)
            if isinstance(pal_obj.get("edges"), dict):
                for _nm, cfg in pal_obj["edges"].items():
                    if isinstance(cfg, dict) and cfg.get("op") in EDGE_STYLES:
                        op = str(cfg["op"])
                        if cfg.get("stroke"):
                            EDGE_STYLES[op]["stroke"] = str(cfg["stroke"])
                        if "dash" in cfg:
                            EDGE_STYLES[op]["dash"] = str(cfg["dash"])
        except Exception:
            pass
    gram_p = _PRESETS_DIR / "grammar.json"
    if gram_p.is_file():
        try:
            gram_obj = json.loads(gram_p.read_text(encoding="utf-8"))
            rel_ops = gram_obj.get("relation_operators")
            if isinstance(rel_ops, dict):
                for op, cfg in rel_ops.items():
                    if op in EDGE_STYLES and isinstance(cfg, dict):
                        if cfg.get("stroke"):
                            EDGE_STYLES[op]["stroke"] = str(cfg["stroke"])
        except Exception:
            pass


def load_journal_presets() -> dict[str, dict[str, Any]]:
    """Load publisher presets from presets/journals.json (cached)."""
    global _JOURNAL_CACHE
    if _JOURNAL_CACHE is not None:
        return _JOURNAL_CACHE
    out: dict[str, dict[str, Any]] = {}
    jp = _PRESETS_DIR / "journals.json"
    if jp.is_file():
        try:
            obj = json.loads(jp.read_text(encoding="utf-8"))
            raw_p = obj.get("presets") if isinstance(obj, dict) else None
            if isinstance(raw_p, dict):
                for k, v in raw_p.items():
                    if isinstance(v, dict):
                        out[str(k).lower()] = dict(v)
        except Exception:
            pass
    _JOURNAL_CACHE = out
    return out


def resolve_journal_preset(name: Optional[str], size: str = "double") -> Optional[dict[str, Any]]:
    """Resolve a journal preset by exact or short name (e.g. 'cell_double', 'cell', 'nature')."""
    raw = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not raw or raw == "default":
        return None
    presets = load_journal_presets()
    if raw in presets:
        return dict(presets[raw])
    sz = str(size or "double").strip().lower()
    if sz in ("full", "wide"):
        for suf in ("full", "double", "single"):
            if f"{raw}_{suf}" in presets:
                return dict(presets[f"{raw}_{suf}"])
    suffix = "single" if sz in ("single", "1col") else ("1_5" if sz in ("medium", "1.5col") else "double")
    cand = f"{raw}_{suffix}"
    if cand in presets:
        return dict(presets[cand])
    for suf in ("double", "full", "single"):
        if f"{raw}_{suf}" in presets:
            return dict(presets[f"{raw}_{suf}"])
    return None


_hydrate_presets()

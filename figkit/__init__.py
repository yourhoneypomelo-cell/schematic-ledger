"""figkit: deterministic scientific schematic generation, verification and editing toolkit."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

__version__ = "0.7.1"

_PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"
_JOURNAL_CACHE: Optional[dict[str, dict[str, Any]]] = None

EDGE_OPERATORS = ("->", "-|", "--", "=>", "..>", "<->")
FIGURE_KINDS = ("workflow", "structure", "mechanism", "concept")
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

# Colorblind-aware publication palette (soft fills, legible dark strokes, high-contrast ink).
NODE_STYLES = {
    # Molecules / drugs / ligands / modifiers
    "drug":         {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706", "rx": 10.0, "text": "#1F2937"},
    "ligand":       {"fill": "#FFEDD5", "stroke": "#C2410C", "accent": "#EA580C", "rx": 10.0, "text": "#1F2937"},
    "molecule":     {"fill": "#FEF9C3", "stroke": "#A16207", "accent": "#CA8A04", "rx": 10.0, "text": "#1F2937"},
    "metabolite":   {"fill": "#FEF9C3", "stroke": "#A16207", "accent": "#CA8A04", "rx": 10.0, "text": "#1F2937"},
    "modifier":     {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706", "rx": 8.0,  "text": "#1F2937"},
    "checkpoint":   {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706", "rx": 6.0,  "text": "#111827"},
    "decision":     {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706", "rx": 6.0,  "text": "#111827"},
    "complex":      {"fill": "#EDE9FE", "stroke": "#6D28D9", "accent": "#7C3AED", "rx": 6.0,  "text": "#111827"},
    # Proteins / kinases / enzymes / catalysts / receptors
    "protein":      {"fill": "#EBF4FF", "stroke": "#1D4ED8", "accent": "#2563EB", "rx": 6.0,  "text": "#111827"},
    "kinase":       {"fill": "#DBEAFE", "stroke": "#1D4ED8", "accent": "#2563EB", "rx": 6.0,  "text": "#111827"},
    "enzyme":       {"fill": "#E0F2FE", "stroke": "#0369A1", "accent": "#0284C7", "rx": 6.0,  "text": "#111827"},
    "phosphatase":  {"fill": "#E0E7FF", "stroke": "#4338CA", "accent": "#4F46E5", "rx": 6.0,  "text": "#111827"},
    "receptor":     {"fill": "#DBEAFE", "stroke": "#1E40AF", "accent": "#2563EB", "rx": 6.0,  "text": "#111827"},
    "catalyst":     {"fill": "#E0F2FE", "stroke": "#0369A1", "accent": "#0284C7", "rx": 6.0,  "text": "#111827"},
    # Genes / TFs / pathways
    "gene":         {"fill": "#ECFDF5", "stroke": "#047857", "accent": "#059669", "rx": 5.0,  "text": "#111827"},
    "tf":           {"fill": "#D1FAE5", "stroke": "#065F46", "accent": "#10B981", "rx": 6.0,  "text": "#111827"},
    "pathway":      {"fill": "#ECFDF5", "stroke": "#047857", "accent": "#059669", "rx": 5.0,  "text": "#111827"},
    # Modifications / intermediates
    "modification": {"fill": "#F3E8FF", "stroke": "#7E22CE", "accent": "#9333EA", "rx": 9.0,  "text": "#1F2937"},
    "intermediate": {"fill": "#F3E8FF", "stroke": "#7E22CE", "accent": "#9333EA", "rx": 9.0,  "text": "#1F2937"},
    # Phenotypes / clinical / outputs / products / metrics
    "phenotype":    {"fill": "#FFE4E6", "stroke": "#BE123C", "accent": "#E11D48", "rx": 6.0,  "text": "#111827"},
    "clinical":     {"fill": "#FDF2F8", "stroke": "#9D174D", "accent": "#DB2777", "rx": 6.0,  "text": "#111827"},
    "output":       {"fill": "#CCFBF1", "stroke": "#0F766E", "accent": "#0D9488", "rx": 5.0,  "text": "#111827"},
    "product":      {"fill": "#CCFBF1", "stroke": "#0F766E", "accent": "#0D9488", "rx": 6.0,  "text": "#111827"},
    "metric":       {"fill": "#ECFDF5", "stroke": "#047857", "accent": "#059669", "rx": 6.0,  "text": "#111827"},
    # Workflow steps & conditions
    "process":      {"fill": "#F0F9FF", "stroke": "#0369A1", "accent": "#0284C7", "rx": 4.0,  "text": "#111827"},
    "condition":    {"fill": "#F1F5F9", "stroke": "#475569", "accent": "#64748B", "rx": 5.0,  "text": "#1F2937"},
    # Device / material layers
    "layer":        {"fill": "#FEF3C7", "stroke": "#92400E", "accent": "#D97706", "rx": 2.0,  "text": "#111827"},
    "electrode":    {"fill": "#E2E8F0", "stroke": "#334155", "accent": "#475569", "rx": 2.0,  "text": "#111827"},
    # Discipline-neutral entities / sites / materials / methods / cells / states / steps / modules
    "entity":       {"fill": "#F8FAFC", "stroke": "#334155", "accent": "#475569", "rx": 6.0,  "text": "#111827"},
    "site":         {"fill": "#E0F2FE", "stroke": "#0369A1", "accent": "#0284C7", "rx": 6.0,  "text": "#111827"},
    "surface":      {"fill": "#E2E8F0", "stroke": "#334155", "accent": "#475569", "rx": 3.0,  "text": "#111827"},
    "material":     {"fill": "#F1F5F9", "stroke": "#475569", "accent": "#64748B", "rx": 4.0,  "text": "#111827"},
    "method":       {"fill": "#F0F9FF", "stroke": "#0369A1", "accent": "#0284C7", "rx": 4.0,  "text": "#111827"},
    "cell":         {"fill": "#FFF7ED", "stroke": "#C2410C", "accent": "#EA580C", "rx": 9.0,  "text": "#111827"},
    "state":        {"fill": "#F5F3FF", "stroke": "#6D28D9", "accent": "#7C3AED", "rx": 8.0,  "text": "#111827"},
    "step":         {"fill": "#F0F9FF", "stroke": "#0369A1", "accent": "#0284C7", "rx": 4.0,  "text": "#111827"},
    "module":       {"fill": "#F1F5F9", "stroke": "#334155", "accent": "#475569", "rx": 5.0,  "text": "#111827"},
    # Default
    "default":      {"fill": "#F8FAFC", "stroke": "#334155", "accent": "#475569", "rx": 5.0,  "text": "#111827"},
}

# Distinct slab tints for multi-layer device stacks so adjacent layers read clearly.
STRUCTURE_LAYER_CYCLE = (
    {"fill": "#E2E8F0", "stroke": "#334155", "accent": "#475569"},  # metal/electrode
    {"fill": "#EDE9FE", "stroke": "#6D28D9", "accent": "#7C3AED"},  # HTL
    {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706"},  # absorber
    {"fill": "#DBEAFE", "stroke": "#1D4ED8", "accent": "#2563EB"},  # ETL
    {"fill": "#E0F2FE", "stroke": "#0369A1", "accent": "#0284C7"},  # ITO/substrate
    {"fill": "#CCFBF1", "stroke": "#0F766E", "accent": "#0D9488"},
)

GROUP_PALETTE = (
    {"fill": "#F5F3FF", "stroke": "#7C3AED", "header_bg": "#EDE9FE", "header_text": "#4C1D95"},
    {"fill": "#F0F9FF", "stroke": "#0284C7", "header_bg": "#E0F2FE", "header_text": "#0C4A6E"},
    {"fill": "#F0FDF4", "stroke": "#059669", "header_bg": "#DCFCE7", "header_text": "#065F46"},
    {"fill": "#FFFBEB", "stroke": "#D97706", "header_bg": "#FEF3C7", "header_text": "#78350F"},
)

EDGE_STYLES = {
    "->":  {"stroke": "#0F766E", "width": 1.35, "dash": "",    "legend": "Activation / promotion", "legend_cn": "激活 / 促进"},
    "-|":  {"stroke": "#B91C1C", "width": 1.40, "dash": "",    "legend": "Inhibition / repression", "legend_cn": "抑制 / 阻遏"},
    "--":  {"stroke": "#475569", "width": 1.30, "dash": "",    "legend": "Binding / association", "legend_cn": "结合 / 相互作用"},
    "=>":  {"stroke": "#1D4ED8", "width": 1.45, "dash": "",    "legend": "Conversion / next step", "legend_cn": "转化 / 下一步"},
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

"""figkit: deterministic scientific schematic generation, verification and editing toolkit."""
from __future__ import annotations

__version__ = "0.4.1"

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

# Colorblind-aware publication palette (soft fills, legible dark strokes, high-contrast ink).
NODE_STYLES = {
    # Molecules / drugs / ligands / modifiers
    "drug":         {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706", "rx": 10.0, "text": "#1F2937"},
    "ligand":       {"fill": "#FFEDD5", "stroke": "#C2410C", "accent": "#EA580C", "rx": 10.0, "text": "#1F2937"},
    "molecule":     {"fill": "#FEF9C3", "stroke": "#A16207", "accent": "#CA8A04", "rx": 10.0, "text": "#1F2937"},
    "modifier":     {"fill": "#FEF3C7", "stroke": "#B45309", "accent": "#D97706", "rx": 8.0,  "text": "#1F2937"},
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
    "-|":  {"stroke": "#C0392B", "width": 1.40, "dash": "",    "legend": "Inhibition / repression", "legend_cn": "抑制 / 阻遏"},
    "--":  {"stroke": "#475569", "width": 1.30, "dash": "",    "legend": "Binding / association", "legend_cn": "结合 / 相互作用"},
    "=>":  {"stroke": "#1D4ED8", "width": 1.45, "dash": "",    "legend": "Conversion / next step", "legend_cn": "转化 / 下一步"},
    "..>": {"stroke": "#6B7280", "width": 1.25, "dash": "4,3", "legend": "Proposed / hedged", "legend_cn": "推测 / 待验证"},
    "<->": {"stroke": "#0369A1", "width": 1.35, "dash": "",    "legend": "Mutual interaction", "legend_cn": "双向作用"},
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

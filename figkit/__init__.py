"""figkit: deterministic scientific schematic generation, verification and editing toolkit."""
from __future__ import annotations

__version__ = "0.2.8"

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
STRUCTURE_LAYER_CYCLE = (
    {"fill": "#EAEFF4", "stroke": "#475569", "accent": "#5B6B7D"},  # metal/electrode
    {"fill": "#EFEBF5", "stroke": "#6F5A8A", "accent": "#7C6699"},  # HTL
    {"fill": "#FAF2DE", "stroke": "#A6762C", "accent": "#BD8935"},  # absorber
    {"fill": "#E8F0F8", "stroke": "#3A6A9B", "accent": "#2E6DA4"},  # ETL
    {"fill": "#EAF4F8", "stroke": "#387596", "accent": "#2E759E"},  # ITO/substrate
    {"fill": "#EAF6F4", "stroke": "#1F7A68", "accent": "#268975"},
)

# Restrained low-chroma CNS compartment washes (no loud saturated borders).
GROUP_PALETTE = (
    {"fill": "#F7F9FC", "stroke": "#8A9BB0", "header_bg": "#EDF2F7", "header_text": "#1E3A5F"},
    {"fill": "#FBF9F5", "stroke": "#B09A7E", "header_bg": "#F3EDE2", "header_text": "#543D24"},
    {"fill": "#F5FAF8", "stroke": "#7EA396", "header_bg": "#E7F3EE", "header_text": "#1C4A3C"},
    {"fill": "#F9F7FB", "stroke": "#9C8EAD", "header_bg": "#EFEBF5", "header_text": "#46355E"},
)

# Dedicated editorial warm-stone phospholipid bilayer palette for style=membrane / bilayer groups.
MEMBRANE_STYLE = {
    "outer_fill": "#EAE2D6",
    "inner_fill": "#FDFBF7",
    "stroke": "#8C7B65",
    "header_bg": "#F3ECE1",
    "header_text": "#4A3B28",
}

EDGE_STYLES = {
    "->":  {"stroke": "#1F7A68", "width": 1.15, "dash": "",        "legend": "Activation / promotion"},
    "-|":  {"stroke": "#B83B35", "width": 1.15, "dash": "",        "legend": "Inhibition / repression"},
    "--":  {"stroke": "#4B5563", "width": 1.10, "dash": "",        "legend": "Binding / association"},
    "=>":  {"stroke": "#2B5C8F", "width": 1.20, "dash": "",        "legend": "Conversion / next step"},
    "..>": {"stroke": "#64748B", "width": 1.05, "dash": "3.5,2.5", "legend": "Proposed / hedged"},
    "<->": {"stroke": "#2E759E", "width": 1.15, "dash": "",        "legend": "Mutual interaction"},
}

# Restrained Nature Publishing Group (NPG) / CNS colorblind-aware editorial data palette.
DATA_PALETTE = (
    "#2E6DA4",  # editorial slate-blue
    "#D15B47",  # editorial coral-vermilion
    "#268975",  # editorial jade-teal
    "#D49A2A",  # warm ochre-gold
    "#6F5A8A",  # muted editorial plum
    "#548CA8",  # steel cyan
    "#8C564B",  # warm sienna
    "#6B7280",  # neutral slate
)

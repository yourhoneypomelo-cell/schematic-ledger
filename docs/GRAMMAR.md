# Visual Grammar & Authoring Reference

## 6-Operator Scientific Relation Grammar

All edge styles hydrate from `presets/grammar.json` and `presets/palettes.json`:

| Operator | Meaning | Visual Encoding | Stroke |
| --- | --- | --- | --- |
| `->` | Activation / promotion / stimulation | Solid filled triangle arrowhead | `#1C6E63` |
| `-|` | Inhibition / repression / blockade | Solid flat T-bar perpendicular cap | `#B91C1C` |
| `--` | Physical binding / association | Solid line with terminal circles | `#4D5D73` |
| `=>` | Chemical conversion / workflow next step | Solid bold conversion arrow | `#265999` |
| `..>` | Proposed / speculative / hedged link | Dashed line (`4,3`) + open hollow head | `#64748B` |
| `<->` | Mutual / bidirectional interaction | Solid double-ended triangle arrows | `#6D28D9` |

## Evidence Basis (`basis=`)

- `direct`: Solid edge backed by an explicit experimental statement in the cited sentence.
- `perturbation`: Solid edge inferred from a perturbation assay. Loss-of-function (KO/KD/deletion/siRNA/inhibitor/敲除) raising target implies `-|`; lowering target implies `->`. Always state the perturbed entity and measured outcome in `why=`.
- `hedged`: Dashed line (`stroke-dasharray`) reflecting speculative wording (`may`, `proposed`, `可能`). Retains known polarity (`->` or `-|`) while keeping the legend dashed swatch synchronized.
- `figure` / `workorder`: Grounded directly in a target figure caption/panel or work-order specification.

## Spatial Containment vs Edges

Never draw spatial containment (`located in`, `part of`, `subunit of`, `resides in`, `位于`, `属于`) as an edge. Model containment by nesting child nodes inside a `Canvas.compartment(...)` (`style="compartment"|"bilayer"|"nucleus"|"slab"`).

## Scientific Typography & Palette Norms

- **Font stack**: Arial first, followed by Liberation Sans, Helvetica, DejaVu Sans, and Noto Sans CJK SC / WenQuanYi Zen Hei fallback on Linux.
- **Chemical & unit `<tspan>` formatting (`svgkit.render_sci_tspans`)**: Formats chemical formulas (`CO2`, `H2O`, `Ni(OH)2`), ion charges (`Ca2+`, `NO3-`), and unit exponents (`cm-2`, `10^-4`) using relative-`dy` `<tspan>` elements while protecting gene symbols, residue sites, and alloys (`GeneA1`, `KinB2`, `S123`, `H3K4me3`).
- **Node semantics**: Curated muted fills with high-contrast dark borders (e.g., `catalyst` cool blue `#DCECF7/#1E5582` distinct from `output`/`product` sage green `#E2F4EA/#1E6B4B`, `kinase`/`protein` blue, `drug`/`ligand` warm amber, `gene`/`tf` green, `complex` violet).
- **Shape perimeter anchoring**: `rect`, `pill`, `capsule`, `ellipse`, `hexagon`, and `diamond` shapes anchor incoming and outgoing connectors flush to the visible perimeter with zero floating gap.

## Emergency Compatibility `ledger.txt` Syntax (`fig.py build`)

For tight time budgets (`> 540 s`), `fig.py build` accepts concise line-oriented statements compiled into `svgkit.Canvas`:
- `figure <kind> title="..." [size=single|double] [journal=nature|science|cell|acs]`
- `group <id> "Label" [style=compartment|bilayer|nucleus|slab] [in=<parent>] @A:p1.s1`
- `node <id> "Label" [type=<kind>] [shape=rect|pill|ellipse|hexagon|diamond] [in=<gid>] [row=0 col=1] @A:p1.s1`
- `edge <src> <op> <dst> "label" [basis=direct|perturbation|hedged] [cond="..."] [why="..."] @A:p1.s1`
- `panel <id> chart=bar|line file="data.csv" x=<col> y=<col> [err=<col>] [title="..."]`
- `calc <id> op=diff|ratio|pct_change|pct_decrease|pp a=<num> b=<num> value=<num> @A:p1.s1`
- `gap missing|conflict <about> "note" @A:p1.s1`
- `caption "Text..." @A:p1.s1`

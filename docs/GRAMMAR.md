# Visual Grammar & CNS Editorial Aesthetic Standard

## Relation Operator Grammar

Every scientific relationship in `schematic-ledger` maps to one restrained CNS / Nature-Portfolio visual encoding defined in `presets/grammar.json` and `presets/palettes.json`. Arrowheads are rendered as explicit sleek SVG primitives (`<polygon>`, `<line>`, `<circle>`) inside `<g id="rel-<id>">` — never as `<marker>` references — so relations stay editable across Illustrator, Inkscape, Chromium, PyMuPDF, and PowerPoint.

| Operator | Semantic Meaning | Stroke Style | Color (Hex) | Explicit Head Geometry |
| --- | --- | --- | --- | --- |
| `->` | Activation / promotion / stimulation | Solid (`1.15 pt`) | `#1F7A68` (editorial teal) | Sleek filled triangle pointing at target |
| `-\|` | Inhibition / repression / demethylation | Solid (`1.15 pt`) | `#B83B35` (editorial crimson) | Crisp perpendicular T-bar flush to target |
| `--` | Physical binding / complex / association | Solid (`1.10 pt`) | `#4B5563` (slate) | Filled circles at both endpoints |
| `=>` | Conversion / workflow step / charge transfer | Solid (`1.20 pt`) | `#2B5C8F` (editorial navy) | Sleek filled flow triangle pointing at target |
| `..>` | Proposed / indirect / hedged (polarity unspecified) | Dashed (`3.5,2.5`, `1.05 pt`) | `#64748B` (muted slate) | Hollow white triangle with colored border |
| `-\|` (`basis=hedged`) | Proposed / hedged inhibition | Dashed (`3.5,2.5`) | `#B83B35` (editorial crimson) | Perpendicular T-bar flush to target |
| `->` (`basis=hedged`) | Proposed / hedged activation | Dashed (`3.5,2.5`) | `#1F7A68` (editorial teal) | Filled triangle pointing at target |
| `<->` | Mutual / reversible / equilibrium exchange | Solid (`1.15 pt`) | `#2E759E` (cerulean) | Filled triangles at both endpoints |

## CNS Open-Canvas & Chart Editorial Standards

Calibrated directly against 443 real published *Nature*, *Science*, *Cell*, *Nature Reviews* (`NRMCB`, `NRDD`, `NRMater`, `NRChem`, `NatRevImm`, `NatRevCancer`), *Nature Catalysis*, *Nature Chemistry*, *Nature Energy*, *Nature Materials*, *Nature Cell Biology*, *Nature Methods*, *Nature Medicine*, and *Molecular Cell* figures:
- **Open white canvas**: multi-panel figures (`a`, `b`, `c`, `d`) float directly on `#FFFFFF` separated by `14 pt` whitespace gutters with bold `10.5 pt` `#000000` lowercase panel letters — never boxed web-dashboard panel cards.
- **Zero background gridlines & hairline L-axes**: charts use pure `#FFFFFF` plot interiors, crisp `0.65 pt` `#111827` L-shaped axes, `2.6 pt` (`0.60 pt`) outward major ticks, and `1.5 pt` (`0.45 pt`) logarithmic minor decade ticks (`2..9 × 10^k`) on `scale=log` plots.
- **Authoritative typography & balanced scales**: `7.8 pt` bold `#111827` axis titles (`7.4 pt` in compact 2-column grids), `6.8 pt` tick/legend labels with true Unicode minus `−` (`\u2212`), uniform decimal precision on numeric X-axis ticks, automatic `100%` ceiling on percentage axes (`line`/`bar`/`hbar`/`scatter`), open-corner regression `R²` placement opposite the trendline, subtle translucent `±SD` confidence ribbons on multi-series line charts, and balanced `~2.55:1` centered plot width + soft under-curve wash on sparse single-series log panels.
- **Borderless solid markers (`stroke="none"`)**: zero white stroke rings around scatter, line, or boxplot replicate dots; multi-series curves cycle solid geometric primitives (`●`, `■`, `◆`, `▲`) paired with borderless inline `—●—` / `—■—` / `—◆—` / `—▲—` legends.
- **Hairline data strokes**: `1.15 pt` curves, `0.65 pt` error bars & whiskers (`2.4 pt` caps), `0.75 pt` translucent IQR boxes with `1.20 pt` median lines, and `0.55 pt` crisp bar outlines.

## Containment, Vector Iconography, Sculpted Motifs & Routing

Compartment membership, cellular localization, device stack layers, and multi-subunit complexes MUST be encoded as nested containers (`group <gid> "..."` + `in=<gid>`), NEVER as edges (`RL2`, `RL5`).
- **24 Deterministic Pure-SVG Scientific Vector Icons (`figkit/icons.py`)**: nodes automatically receive a crisp left-aligned vector glyph matched by discipline and form (`molecule`, `catalyst`, `enzyme`, `receptor`, `dna`, `complex`, `drug`, `ferroptosis`, `cell`, `clinical`, `redox`, `tube`, `antibody`, `scissors`, `column`, `tag`, `spectrum`, `electrode`, `absorber`, `transport`, `nanosheet`, `metric`, `defect`, `gear`) with subtle vertical editorial `<linearGradient>` card fills, overridable via `icon=<name|none>`.
- **Semantic Shapes, PTM Badges & Exact Perimeter Anchoring**: nodes support `shape=pill|capsule|hexagon|diamond|ellipse` and top-right post-translational modification badges (`ptm="P,Palm,Ub,Ac,Me"`). Connectors entering/leaving non-rectangular shapes terminate flush on the exact visible shape boundary (with sharp-vertex preference on diamonds) verified by `LY3` and `RL3`.
- **6 Chart Types & 2D Multi-Panel Grids**: `panel` supports `chart=bar|line|hbar|scatter|heatmap|box`, multi-series quoted `y="c1,c2"` / `err="e1,e2"`, `scale=log` (with minor decade ticks), optional `fit=linear` OLS trendline on `scatter`, and arbitrary 2D grid composition via `at=r1-r2,c1-c2` (e.g., `a / (b | c)`).
- **Sculpted Compartment Motifs**:
  - `style=membrane` / `bilayer` renders an authentic repeating phospholipid bilayer ribbon (hydrophilic head beads + paired wavy hydrophobic tails aligned directly behind transmembrane proteins), with edge labels automatically routed clear of the head-bead band.
  - Nuclear compartments (`Nucleus`, `Chromatin`) render as double-walled dashed nuclear-pore envelopes with a subtle corner DNA double-helix motif.
  - Catalytic active-site compartments (`Active Site`, `Surface Sites`) render atop a 2-row staggered 3D-gradient metallic atomic-lattice substrate slab (`Cu`, `Ag`, `Ni`, `Pt`, `Au`, `Pd`).
  - Workflow stage containers receive circled step-number badges (`1`, `2`, ...) and workflow cards carry subtle `2.4 pt` left color-accent bars.
  - Device stack layers (`kind=structure`) stack flush (`0 pt` planar interfaces, `rx=0.0`) like *Nature Energy* solar-cell cross-sections while side cards keep `18 pt` separation.
- **Direct Vertical Routing & Smooth Bezier Bends**: cross-group vertical relations drop cleanly via multi-alignment header-feasibility checks without perimeter loops or header crossings, and orthogonal bends soften via `r=6.5 pt` quadratic Bezier corners (`<path id="line-rel-...">`).
- Compartments keep generous `>= 13 pt` inner padding (`+5.5 pt` extra top clearance when child nodes carry PTM badges; `+11 pt` bottom clearance for catalyst lattice slabs) so nodes never sit flush against borders.
- Edge annotations use clean borderless white-haloed text in open spaces and switch to a hairline `0.55 pt` colored/dashed border only on hedged edges or dense multi-wire corridors.
- For provided SVG edits (`allow_extra_edits=false`), `fig.py patch` preserves untouched author bytes strictly; for from-scratch / raster-rebuild pathways, enforce full CNS open-canvas hierarchy and spacing.

## Typography & Scientific Notation

- Chemical formulas — including parenthesized stoichiometry with italic variables (`Ni(OH)x`, `Ni(OH)2`, `Co(OH)2`, `(NH4)2S2O8`) and ionic charges (`NO3-`, `NO2-`, `OH-`, `NH4+`, `Ca2+`, `Fe3+`, `SO42-`, `H+`, `e-`) — physical symbols (`Eg`), unit exponents (`cm-2`, `min-1`, `mL-1`), and explicit `_{...}`/`^{...}` tokens render with true relative-`dy` `<tspan>` subscripts and superscripts.
- Inline ASCII arrows (`->`, `-->`, `<->`, `=>`) automatically normalize to solid typographic Unicode arrows (`→`, `↔`, `⇒`).
- Biological gene/protein/site identifiers (`H3K9me2`, `AMPKα2`, `PHF2`, `CDH1`, `GPX4`, `Cys66`, `S655`, `STAT3,5`, `PI3K`, `Cu/30Ag`) stay unsplit on the baseline.
- Universal Arial font stack (`Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif`, automatically appending CJK sans-serif fallbacks when Chinese characters are present); minimum printed font stays `>= 5.0 pt` (`>= 6.0 pt` target).

## Legend Placement Rules

1. **Single-panel schematic**: open editorial grammar legend strip with a hairline top divider below the schematic and above the caption, listing only operators actually present.
2. **Multi-panel figure (schematic Panel `a` + data Panel `b`)**: the schematic grammar legend sits cleanly below Panel `a`'s schematic above Panel `b`. Each data panel carries its own borderless series/category legend above its plot area.
3. **Scale disclosure**: `scale=none` appends `"Schematic, not to scale."` to the caption; `scale=proportional` appends `"Proportional layer heights (clamped for label legibility)."`

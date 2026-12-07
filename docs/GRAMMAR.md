# Visual Grammar & Legend Rules

## Relation Operator Grammar

Every scientific relationship in `schematic-ledger` maps to exactly one visual encoding defined in `presets/grammar.json` and `presets/palettes.json`. Arrowheads are rendered as explicit SVG primitives (`<polygon>`, `<line>`, `<circle>`) inside `<g id="rel-<id>">` — never as `<marker>` references — so relations survive editing across Illustrator, Inkscape, Chromium, PyMuPDF, and PowerPoint.

| Operator | Semantic Meaning | Stroke Style | Color (Hex) | Explicit Head Geometry |
| --- | --- | --- | --- | --- |
| `->` | Activation / promotion / stimulation | Solid | `#0F766E` (teal) | Filled triangle pointing at target |
| `-\|` | Inhibition / repression / demethylation | Solid | `#B91C1C` (crimson) | Perpendicular T-bar flush to target |
| `--` | Physical binding / complex / association | Solid | `#475569` (slate) | Filled circles at both endpoints |
| `=>` | Conversion / workflow step / charge transfer | Solid | `#1D4ED8` (cobalt) | Filled flow triangle pointing at target |
| `..>` | Proposed / indirect / hedged (polarity unspecified) | Dashed (`4,3`) | `#64748B` (muted slate) | Hollow white triangle with colored border |
| `-\|` (`basis=hedged`) | Proposed / hedged inhibition | Dashed (`4,3`) | `#B91C1C` (crimson) | Perpendicular T-bar flush to target |
| `->` (`basis=hedged`) | Proposed / hedged activation | Dashed (`4,3`) | `#0F766E` (teal) | Filled triangle pointing at target |
| `<->` | Mutual / reversible / equilibrium exchange | Solid | `#6D28D9` (violet) | Filled triangles at both endpoints |

## Containment vs. Edge Rule

Compartment membership, cellular localization, device stack layers, and multi-subunit complexes MUST be encoded as nested containers (`group <gid> "..."` + `in=<gid>` on member nodes), NEVER as edges.
- `RL2` rejects containment verbs (`located in`, `part of`, `contains`, `subunit of`, `位于`, `属于`) on `edge` lines.
- `RL5` verifies geometrically in the rendered SVG that every member node's bounding box sits completely inside its parent group's rectangle.
- Group borders render on top of header fills so all four rounded corners remain visually intact.

## Node Visual Hierarchy

Node `type=` controls shape and subtle role tinting without relying solely on hue:
- `ligand`, `drug`: pill or soft rounded card (`rx=9-12`) for upstream stimuli and pharmacological agents.
- `protein`, `kinase`, `enzyme`, `gene`: structured rounded cards (`rx=5-6`) for molecular actors.
- `process`, `output`: workflow cards with a left color accent bar (`show_accent_bar=True`).
- `layer`, `electrode`: flat proportional slabs (`rx=2`) for stacked device architectures (`kind=structure`).

## Typography & Scientific Notation

- Chemical formulas (`CH3NH3PbI3`, `SnO2-Ti3C2`, `CO2`, `H2O`, `*CHx`), physical symbols (`Eg`), unit exponents (`cm-2`, `min-1`), and explicit `_{...}`/`^{...}` tokens render with true relative-`dy` `<tspan>` subscripts and superscripts while preserving exact searchable `itertext()`.
- Biological gene/protein/site identifiers (`H3K9me2`, `AMPKα2`, `PHF2`, `CDH1`, `S655`, `STAT3,5`, `PI3K`) stay unsplit on the baseline.
- Multi-line labels never split words mid-token; minimum printed font stays `>= 5.0 pt`.

## Legend Placement Rules

1. **Single-panel schematic**: compact visual grammar legend box below the schematic, above the caption, listing only operators actually present in the figure.
2. **Multi-panel figure (schematic Panel `a` + data Panel `b`)**: the schematic visual grammar legend sits inside Panel `a` directly below the schematic and above Panel `b`. Data Panel `b` carries its own data-bound category legend (when distinct categories map to colors) and tight Y-axis title/unit labels.
3. **Scale disclosure**: `scale=none` appends `"Schematic, not to scale."` to the caption; `scale=proportional` appends `"Proportional layer heights (clamped for label legibility)."`

## Data Chart & Multi-Panel Rules

- **Chart types (`chart=`)**: `bar`, `hbar` (horizontal bar), `line`, and `scatter` (with optional `fit=ols` Liang-Barsky clipped trendline + `R^2` halo badge and `color_by=<col>` grouped shapes). All numeric coordinates and error-bar endpoints are audited geometrically (`DT1`-`DT5`) across all panels.
- **Logarithmic scale (`scale=log`)**: renders clean base-10 superscript ticks (`10^k`) and minor decade ticks across Chromium, PyMuPDF, and matplotlib, clips lower error bars safely to the plot floor when `y - err <= 0`, and fails `DT4` explicitly if no positive values exist.
- **Explicit fill legend (`[map=fill]`)**: schematic nodes are recolored from a data table and a swatch legend (`legend-swatch-rect-*`) is attached inside Panel `a` ONLY when `map=fill` is explicitly declared on the `data` line.
- **Reference lines (`hline="y:Label"`, `vline="x:Label"`)**: rendered strictly above data marks with opaque white halo pills (and reserved top headroom on `hbar`), automatically deduplicating coincident `y=0` / `x=0` baselines and nearby gridlines.
- **2D multi-panel layout (`panels="a/(b|c)"`, `panels="a|b"`)**: `/` splits rows and `|` splits weighted columns (`a:3|b:2`); panel letters follow the active journal preset (`A/B/C` vs `a/b/c`), and `v2_data_update` keeps Panel `a` and non-target panels locked.

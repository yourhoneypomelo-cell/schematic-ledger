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

## Node Visual Hierarchy, Semantic Shapes, PTM Badges & Compartments

Node `type=` and explicit `shape=`/`ptm=` control semantic geometry with exact perimeter edge anchoring (`RL3`/`VE6` verified across all shapes):
- **Semantic shapes (`shape=rect|pill|ellipse|diamond|hexagon`)**: `metabolite` defaults to `pill`, `checkpoint`/`decision` to `diamond` (with apex-preferring connector ports), `complex` to `hexagon`, and `protein`/`kinase`/`enzyme`/`gene`/`receptor`/`entity`/`catalyst`/`material`/`process`/`output`/`layer`/`electrode` to crisp cards or slabs (`process`/`output` carry left accent bars on `rect`).
- **PTM corner badges (`ptm="P,Ub"`)**: compact color-coded modification pills (`P`/`Phos`, `Ub`, `Ac`, `Me`, `Palm`, `SUMO`, `OH`, `GlcNAc`) anchored cleanly to the upper-right corner without overlapping box text or group headers.
- **Parametric compartments (`group ... style=bilayer|nucleus|slab`)**: opt-in deterministic vector motifs rendered behind member nodes — repeating phospholipid bilayer ribbon (`bilayer`/`membrane`), double-walled dashed nuclear pore envelope (`nucleus`), and catalytic substrate surface with lattice sites (`slab`).
- **Rounded orthogonal connectors**: multi-segment orthogonal routes use crisp `r = 6.0 pt` quadratic bends with attribution-safe label placement, drift caps, and 2-pass barycenter crossing reduction on auto-placed rows.

## Data Chart & 2D Multi-Panel Grammar

- **Chart types (`panel ... chart=...`)**: `bar` (flat corners), `hbar`, `line` (4-shape `●■◆▲` markers, `—●—` swatches, collision-thinned numeric X-ticks, single-series legend suppression), `scatter` (`fit=ols`, `color_by`), `box` (IQR + whiskers + raw replicate dots), and `stacked_bar` (signed stacks with non-duplicate totals).
- **Scales & annotations**: `scale=log|logx|loglog` (`10^k` + minor ticks), top-z `hline`/`vline` dashed reference lines with white halo pills and zero-line deduplication, `sig="A:B:***"` significance brackets, and explicit `map=fill` color swatch legends.
- **2D multi-panel layout**: `figure ... panels="a/(b|c)"` (or `a|b`, auto-2D pairing on double-column canvases with >= 2 data panels).

## Typography & Scientific Notation

- Chemical formulas (`CH3NH3PbI3`, `SnO2-Ti3C2`, `CO2`, `H2O`, `*CHx`), physical symbols (`Eg`), unit exponents (`cm-2`, `min-1`), and explicit `_{...}`/`^{...}` tokens render with true relative-`dy` `<tspan>` subscripts and superscripts while preserving exact searchable `itertext()`.
- Biological gene/protein/site identifiers (`H3K9me2`, `AMPKα2`, `PHF2`, `CDH1`, `S655`, `STAT3,5`, `PI3K`) stay unsplit on the baseline.
- Multi-line labels never split words mid-token; minimum printed font stays `>= 5.0 pt`.

## Legend Placement Rules

1. **Single-panel schematic**: compact visual grammar legend box below the schematic, above the caption, listing only operators actually present in the figure.
2. **Multi-panel figure (schematic Panel `a` + data Panel `b`)**: the schematic visual grammar legend sits inside Panel `a` directly below the schematic and above Panel `b`. Data Panel `b` carries its own data-bound category legend (when distinct categories map to colors) and tight Y-axis title/unit labels.
3. **Scale disclosure**: `scale=none` appends `"Schematic, not to scale."` to the caption; `scale=proportional` appends `"Proportional layer heights (clamped for label legibility)."`

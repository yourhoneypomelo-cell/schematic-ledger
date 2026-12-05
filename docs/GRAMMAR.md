# Visual Grammar & Copy-Paste Ledger Recipes

## 5 Runnable Copy-Paste Recipes

### 1. Mechanism + Perturbation + Hedged Inhibition
```text
figure kind=mechanism size=double font=Arial title="Signaling Pathway" scale=none
group  g_mem "Plasma Membrane" style=membrane at=1-1,1-2 @A:p1.s1
group  g_cyt "Cytoplasm" at=2-2,1-3 @A:p1.s2
node   lig "Ligand X" type=ligand in=g_mem at=1,1 @A:p1.s1
node   rec "Receptor Y" type=receptor shape=pill in=g_mem at=1,2 ptm="P" @A:p1.s1
node   kin "Kinase Z" type=kinase in=g_cyt at=2,2 @A:p1.s2
node   out "Phenotype" type=process in=g_cyt at=2,3 @A:p1.s3
edge   lig -- rec verb="binds" basis=direct @A:p1.s1
edge   rec -> kin verb="activates" basis=direct @A:p1.s2
edge   kin -| out verb="elevated" basis=perturbation why="Kinase Z KO elevated Phenotype" @A:p1.s3
edge   lig -| out verb="may suppress" basis=hedged @A:p1.s4
caption "Direct, perturbation-inferred, and hedged relations. Schematic, not to scale." @A:p1.s1
```

### 2. Two-Row Bilingual Workflow (`>= 6` stages folded for `max_height_mm`)
```text
figure kind=workflow size=double width_mm=180 font=Arial title="分析流程 / Analysis Workflow" scale=none
group  g1 "Step 1: 样本采集" at=1-1,1-1 @A:p1.s1
group  g2 "Step 2: 数据质控" at=1-1,2-2 @A:p1.s2
group  g3 "Step 3: 统计建模" at=2-2,1-1 @A:p1.s3
group  g4 "Step 4: 通路富集" at=2-2,2-2 @A:p1.s4
node   n1 "原始谱图 / Raw spectra" type=entity in=g1 at=1,1 @A:p1.s1
node   n2 "去噪归一化 / QC" type=process in=g2 at=1,2 @A:p1.s2
node   n3 "差异分析 / Modeling" type=process in=g3 at=2,1 @A:p1.s3
node   n4 "富集输出 / Pathways" type=output in=g4 at=2,2 @A:p1.s4
edge   n1 => n2 verb="processed" basis=direct @A:p1.s2
edge   n2 => n3 verb="filtered" basis=direct @A:p1.s3
edge   n3 => n4 verb="enriches" basis=direct @A:p1.s4
caption "Two-row folded bilingual workflow. Schematic, not to scale." @A:p1.s1
```

### 3. Layered Device Structure (`scale=none` for `>10:1` thickness ratios)
```text
figure kind=structure size=single width_mm=89 font=Arial title="Device Stack" scale=none
group  g_stack "Multilayer Stack" at=1-3,1-1 @A:p1.s1
node   l1 "Top electrode (100 nm)" type=layer in=g_stack at=1,1 qty=100 unit="nm" @A:p1.s1
node   l2 "Active layer (450 nm)" type=layer in=g_stack at=2,1 qty=450 unit="nm" @A:p1.s2
node   l3 "Substrate (1.1 mm)" type=layer in=g_stack at=3,1 qty=1.1 unit="mm" @A:p1.s3
edge   l2 => l1 verb="transfers" basis=direct @A:p1.s2
edge   l2 => l3 verb="supported" basis=figure @A:p1.s3
caption "Cross-section with explicit thicknesses. Schematic, not to scale." @A:p1.s1
```

### 4. 2D Multi-Panel Chart `a / (b | c)` (`scale=log` + duplicate error headers via column letters)
```text
data   B1 file="data/source.xlsx" sheet="Fig 2b" cols="A:C" key="A" value="B" err="C" unit="S m-1" map=fill legend="Conductance"
data   B2 file="data/source.xlsx" sheet="Fig 2d" cols="A:E" key="A" value="B,D" err="C,E" unit="mV" map=fill legend="Potential"
panel  b chart=line data=B1 x="A" y="B" err="C" scale=log at=1,1-1 unit="S m-1" xlabel="Concentration (M)" ylabel="Conductance (S m-1)" title="Log conductance" @B:r1-r6
panel  c chart=bar data=B2 x="A" y="B,D" err="C,E" at=1,2-2 unit="mV" xlabel="Gradient" ylabel="Potential (mV)" title="Grouped potential" @Bs2:r1-r4
```
*Note: `at=1,1-1` and `at=1,2-2` place `b` and `c` side-by-side below Panel `a`; `scale=log` is Y-log (multi-decade numeric `line` X auto-switches to log-X); no twin `y2` axis.*

### 5. Explicit `gap` Exceptions + Locked Schematic v2 Rename
```text
gap    conflict about=n_rate note="Main text states 12% vs table 18%" @A:p2.s4,B:r2
gap    missing about=n_ctrl note="Baseline control panel unavailable in input" @W:/required_elements
edit   rename kin "Kinase Z (active)" @W:/edit_request
```

## Relation Operator Grammar

Explicit SVG primitives (`<polygon>`, `<line>`, `<circle>`) live inside `<g id="rel-<id>">` — never `<marker>` references — so relations stay editable in Illustrator, Inkscape, Chromium, PyMuPDF, and PowerPoint.

| Operator | Meaning | Stroke | Hex Color | Head Geometry |
| --- | --- | --- | --- | --- |
| `->` | Activation / promotion | Solid (`1.15 pt`) | `#1F7A68` | Filled triangle |
| `-\|` | Inhibition / repression | Solid (`1.15 pt`) | `#B83B35` | Flush perpendicular T-bar |
| `--` | Physical binding / complex | Solid (`1.10 pt`) | `#4B5563` | Filled endpoint circles |
| `=>` | Conversion / step / transfer | Solid (`1.20 pt`) | `#2B5C8F` | Filled flow triangle |
| `..>` | Hedged (polarity unspecified) | Dashed (`3.5,2.5`) | `#64748B` | Hollow triangle |
| `->` / `-\|` (`basis=hedged`) | Hedged polarity | Dashed (`3.5,2.5`) | `#1F7A68` / `#B83B35` | Same head, dashed shaft |
| `<->` | Mutual / reversible exchange | Solid (`1.15 pt`) | `#2E759E` | Double filled triangles |

## Editorial Styling, Icons & Motifs

- **Open canvas & charts**: pure `#FFFFFF` background, `14 pt` gutters, bold `10.5 pt` lowercase panel letters (`a`, `b`, `c`). Hairline `0.65 pt` L-axes, outward ticks, borderless solid markers (`stroke="none"`), zero gridlines, true Unicode minus `−`. Supported `chart=bar|line|hbar|scatter|heatmap|box` (`fit=linear` OLS on `scatter`).
- **Containment**: encode compartments, localization, stack layers, and complexes with `group` + `in=<gid>`, never as edges (`RL2`/`RL5`).
- **24 Vector Icons (`icon=<name|none>`)**: auto-matched left-aligned SVG glyphs (`molecule`, `catalyst`, `enzyme`, `receptor`, `dna`, `complex`, `drug`, `ferroptosis`, `cell`, `clinical`, `redox`, `tube`, `antibody`, `scissors`, `column`, `tag`, `spectrum`, `electrode`, `absorber`, `transport`, `nanosheet`, `metric`, `defect`, `gear`).
- **Semantic Shapes & PTMs**: `shape=pill|capsule|hexagon|diamond|ellipse`, `ptm="P,Palm,Ub,Ac,Me"`. Connectors anchor flush to the exact visible shape boundary (diamond vertices preferred; checked by `LY3`/`RL3`).
- **Compartment Motifs**: `style=membrane` renders a phospholipid bilayer only in biological context (inorganic/MOF/polymer membranes stay clean layered frames); nuclear envelopes use double dashed frames; catalytic sites add a metallic atomic lattice slab; workflow groups suppress duplicate circle badges when labels already start with `Step N`/`Stage N`/`Phase N`.
- **Typography & Legends**: labels auto-wrap (never insert literal `\n`). Chemical formulas (`M(OH)x`, `HCO3-`, `MAPbI3`, `Ca2+`), units (`cm-2`, `W·m-2`), `_{sub}`/`^{sup}`, and ASCII arrows (`->`, `=>`) auto-format while biological IDs (`H3K4me3`, `CoV2`, `NaV1.5`, `K63`, `TP53`) stay baseline. Universal Arial font stack (`>= 5.0 pt` min, `>= 6.0 pt` target). Single-panel grammar legend sits above caption; multi-panel grammar legend sits inside Panel `a` above Panel `b`.

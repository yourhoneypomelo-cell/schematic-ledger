# Methodology & Capabilities

This document describes the five core methodological stages and three specialized technical capabilities implemented in `schematic-ledger`.

---

## Entity Extraction (实体抽取)

`figkit/ingest.py` converts heterogeneous `/input` sources into normalized, stable-ID **evidence units** before any scientific claim is written:

- **PDF, DOCX, and text sources** (`A:p<page>.s<idx>`): extracted via a runtime-probed fallback ladder (`PyMuPDF` -> `pdftotext` -> `pypdf` -> `tesseract` OCR for scanned pages; pure-Python stdlib `.docx` XML parsing for Word protocols/captions). Ligatures (`fi`, `fl`, `ff`), soft hyphens, and line-wrap hyphenations are cleaned while preserving scientific punctuation and Greek letters.
- **Tables** (`B:r<row>`, `Bs3b6:r<row>`, ...): CSV, TSV, JSON, and multi-sheet/multi-block `.xlsx` workbooks (pure-Python stdlib XML parser partitioning horizontal side-by-side blocks by blank columns, resolving local headers, and preserving exact Excel cell coordinates such as `Figure 3!AK6:AM6` without cross-block column clobbering) are indexed row by row with verbatim numeric strings.
- **Work orders & JSON specs** (`W:/<pointer>`): flattened to JSON Pointer leaves so edit requests, protected IDs, and required elements are directly citable.
- **Provided SVGs** (`S:#<id>`): text elements, groups, and connectors are indexed by their original XML `id`.

Every entity (`node` or `group`) authored in `ledger.txt` is audited by `figkit/evidence.py`:
- `PR1`: every cited unit ID must exist in `evidence_units.json`.
- `PR2`, `PR3`, `PR4`: every substantive entity name (stem-aware for morphological variants), quantitative number (or `DT6`-verified `calc` result), and measurement unit in a label or `cond=` must occur in the source materials after Unicode/Greek/hyphen normalization. Fabricated technical IDs, numbers, or units are graded `none`, marked `FAIL`, and omitted from the rendered SVG; labels with a grounded primary anchor plus a non-verbatim lowercase prose gloss are downgraded to `weak` and routed to `human_confirmation` rather than severing the causal graph.
- `PR5` (claim-level condition-value co-occurrence): whenever a claim clause pairs multiple quantitative values/conditions (e.g., metric value + operating condition), verifies that they co-occur in the same single source sentence or single table row (never concatenating adjacent sentences), catching swapped-condition errors even when each number exists separately elsewhere in the paper.
- Entities whose terms exist in the materials but not inside the cited sentence window are graded `weak`, drawn, and routed to `human_confirmation`.

---

## Relation Modeling (关系建模)

Scientific relations are modeled as typed, directed, condition-bearing ledger entries (`edge <src> <op> <dst> verb="..." basis=... cond="..." why="..." @<unit_id>`) governed by a strict 6-operator grammar (`->`, `-|`, `--`, `=>`, `..>`, `<->`) and a mandatory nesting rule (`in=<group_id>`).

Seven automated judgement checks (`JD1`-`JD7`), cross-domain typing (`NT1`), and relation grammar checks (`RL1`-`RL7`) run against a bilingual English/Chinese lexicon (`presets/lexicon.json`):

1. **`JD1` Trigger word & participants**: verifies that `verb=` occurs in the cited sentence (or immediate page-adjacent neighbor) verbatim, via irregular verb family, or via leading-word-boundary stem family, and that edge participants appear in the cited window.
2. **`JD2` Polarity & perturbation reversal**: verifies verb polarity against the drawn operator (including redox reduction and double-negative stabilization guards). Under `basis=perturbation`, a loss-of-function cue near a **wild-type** source entity (`knockout`, `knockdown`, `deletion`, `deficiency`, `loss of`, `inhibitor`, `sh<Gene>`, `si<Gene>`, `dko`, `tko`, `敲除`, `敲低`, `缺失`) inverts the expected operator (loss raises target => `-|`; loss lowers target => `->`), while a source node that **itself** represents a KO/depletion/inhibitor keeps its direct observed polarity without double-inversion.
3. **`JD3` Direction & voice**: detects same-clause passive constructions (`X is inhibited by Y`, `X被Y抑制`, `X由Y激活`), hyphenated agent modifiers (`Y-induced X`), and active-voice subject-verb-object reversals per cited clause across all entity occurrences.
4. **`JD4` Negation**: detects pre-verb negation cues and passive negations near the trigger word (excluding post-verb `"without affecting Y"` and emphatic `"not only"`/`"不仅"`), and hard-bans negated verbs drawn on positive `->`/`=>` arrows.
5. **`JD5` Hedging**: flags tentative language (`may`, `might`, `suggests`, `putative`, `propose`, `hypothesize`, `可能`, `提示`) within a 75-character trigger-verb window with word-boundary precision (skipping dates like `"May 2024"` and substrings like `"inferior"`).
6. **`JD6` Perturbation documentation & target correspondence**: requires substantive `why="..."` naming both perturbed entity and measured outcome on every `basis=perturbation` edge, verifies the actually perturbed target matches `edge.src`, and uses nearest cue distance for mixed gain/loss rescue passages.
7. **`JD7` Rationale & override integrity / `NT1` Domain typing**: flags self-contradictory `why=` polarity, excessive `ok=` overrides, `basis=workorder` shortcuts when primary text units exist, and biological node types (`protein`/`kinase`) misapplied to inorganic/metal catalyst sites or electrodes (`NT1`).
8. **`RL2` Containment rejection**: rejects containment verbs (`located in`, `part of`, `subunit of`, `位于`, `属于`) drawn as edges and requires nesting via `in=<group_id>`.

Any conflict can be fixed in the ledger or explicitly overridden with `ok=<sign|direction|negation|hedge|perturbation>` plus a recorded rationale in `why="..."`, preserving an auditable decision trail.

---

## Layout Constraints (布局约束)

`figkit/layout.py` uses a hybrid strategy: the agent supplies coarse grid coordinates (`at=row,col`) reflecting scientific hierarchy, while deterministic geometry code enforces publication constraints (with automatic group-banded causal-rank placement whenever `at=` hints are absent):

- **Box sizing & typography (`LY2`, `LY6`)**: widths respect a single-word floor (no mid-word splits) and `qty=` proportional slab scaling; fonts stay `>= 5.0 pt` (`>= 6.0 pt` for Cell/ACS presets); chemical formulas, physical symbols, and unit exponents render with true relative-`dy` `<tspan>` subscripts/superscripts (`svgout.py`).
- **Non-overlapping containers (`LY1`)**: group bounding boxes enclose members with padded headers; outer borders render on top of header fills so rounded corners stay crisp; sibling groups never interleave in automatic mode.
- **Obstacle-avoiding orthogonal routing (`LY3`, `LY4`)**: edges distribute ports along node sides, route outside node interiors and away from group borders (`border_overlap` penalty), use generous `>= 22 pt` standoff on same-side U-brackets, align group headers to avoid edge-over-text collisions, and place pill labels clear of nodes, arrowheads, and borders.
- **Canvas bounds & strokes (`LY5`, `LY7`)**: canvas dimensions expand cleanly to fit bypass corridors and labels, maintaining minimum stroke `>= 0.5 pt`.
- **Locked-layout editing (`VE1`-`VE4`)**: `edit` directives produce `versions/v2.svg` on `v1`'s exact locked node coordinates, isolating changes strictly to the target elements.

---

## Legend Mapping (图例映射)

Legends are generated deterministically from the actual operators and data categories present in the figure — never hard-coded from templates:

- **Schematic visual grammar legend**: includes only operators actively used in `ledger.edges` — distinguishing solid edges from polarity-preserving dashed hedged edges (`-| basis=hedged` -> dashed T-bar, `-> basis=hedged` -> dashed arrow) so legend swatches match rendered lines exactly — plus a perturbation provenance note when any edge uses `basis=perturbation`. In multi-panel figures, the schematic grammar legend embeds inside Panel `a` directly below the schematic and above data Panel `b`.
- **Categorical data legend**: built strictly from the distinct categories or series observed in the bound table using the restrained Nature-Portfolio / CNS colorblind-aware palette (`presets/palettes.json`) with shape+color encoding on multi-series curves and continuous colorbars on heatmaps.

---

## Export Compliance Checks (导出检查)

Every exported artifact is measured objectively after writing (`figkit/measure.py`, `figkit/svgin.py`):

- **SVG editability (`ED1`-`ED4`)**: live `<text>` count, zero duplicate IDs, semantic layer groups, and zero `<image>` raster wrappers.
- **Geometric read-back (`RL3`-`RL5`)**: parses the finished SVG back from raw geometry (`<polyline>`, `<polygon>`, `<line>`, `<circle>`, `<rect>`) to confirm every edge starts on its source perimeter, ends on its target perimeter with the matching head geometry, and every `in=` node lies inside its group rectangle.
- **PNG raster audit (`EX1`-`EX2`)**: pure-Python `IHDR` + `pHYs` DPI check and decoded RGB pixel-ink scan inside every node, group header, and edge label bounding box.
- **PDF vector audit (`EX3`-`EX5`)**: checks MediaBox page size in mm, font embedding (`EX4` fails on unembedded Base14/system fonts), and selectable Unicode text extraction per element (`content_map[i].export_check`).
- **Color, strict completeness & integrity (`EX6`-`EX7`, `LG1`, `RL6`, `LY1`-`LY10`, `SC1`, `CP1`-`CP6`, `CT1`-`CT3`)**: honest RGB declaration, requested format presence, zero ledger syntax errors (`LG1`), zero silently dropped elements (`RL6`), zero node/group/edge-label overlaps (`LY1`), effective printed font/stroke size after fitting to target `width_mm` (`LY6`-`LY7`), zero disconnected orphan nodes (`LY8`), zero edges crossing group header text (`LY9`), zero squished arrowheads on bent edges (`LY10`, `>= 11.5 pt` lead-in), honest structure scale ratios (`SC1`), drawn-element work order requirement coverage (`CP1`), caption & scale honesty (`CP4`), requested edit execution with live disk `edit_record.json` + `before_after.png` (`CP5`), required data-panel binding (`CP6`), and contract consistency (`CT1`-`CT3`).

---

## Parsing Entity-Relation Graphs from Text (从文字描述解析实体关系)

To maximize recall of target-figure relations while keeping scan output concise and complete, `figkit/ingest.py` runs stratified retrieval (`top_k=65` units):
1. Target figure captions, direct mentions of normalized `figure_id` (matching `figure03`, `Fig. 3`, `Figure 3`, `图3` across work order, `case_id`, and `task.md`), and concise relation-bearing prose on the target figure's page.
2. Page-1 abstract/summary sentences in reading order containing work-order entities and relation cues.
3. Per-requirement quota (top 3 sentences per `required_elements` item).
4. Dedicated loss-of-function perturbation quota (`knockout`, `knockdown`, `deletion`, `deficiency`, `loss of`, `aggravates`, `abolish`).
5. Immediate adjacent-sentence neighbor expansion (`s-1`, `s+1`) for top seeds so cross-sentence subject-verb pairs stay intact.

The model reads `/app/work/brief.md`, runs `fig.py find` for any missing entity, condition, or perturbation evidence, authors `ledger.txt` citing unit IDs without re-typing quotes, and lets `fig.py build` enforce `PR1`-`PR5` and `JD1`-`JD6`.

---

## Data-Table-Driven Legend and Panel Redrawing (数据表驱动图例重绘)

`figkit/data.py` binds CSV, TSV, multi-sheet/multi-row grouped XLSX, or JSON tables directly to 2D multi-panel figure grids (`panel ... chart=bar|line|hbar|scatter|heatmap|box`, `scale=linear|log`, optional `fit=linear` OLS trendline, positive and negative values) and schematic node fills (`data ... map=fill`):
- Values and paired error bars are plotted strictly as recorded in the source table with zero unauthorized statistical transforms.
- Each plotted mark and error bar carries `data-row`, `data-category`, `data-value`, and `data-color` attributes in SVG plus table/cell provenance in `content_map.json`.
- Seven automated verification checks run on every build: `DT1` (legend/colorbar equals plotted categories), `DT2` (plotted categories equal valid source rows), `DT3` (distinct colors per discrete category), `DT4` (paired error-column validation plus rendered bar/point/box/heatmap/error-bar endpoint geometry read-back against raw table cells in linear and log space), `DT5` (single-cell propagation proof: mutating one cell automatically emits `versions/v2_data_update.svg` and an equal-renderer `before_after.png` verifying only the target mark and its error bar move accurately), `DT6` (deterministic verification of declared non-statistical derived ratios, differences, folds, and percent changes via `calc` lines), and `DT7` (semantic X/Y axis title audit rejecting unresolved spreadsheet column placeholders).

---

## Pre-Export Compliance Verification (导出前合规检查)

Before finalizing `result.json`, `fig.py build` / `patch` / `check` compile a unified compliance profile (`compliance_report.json` and `result.json["compliance_checks"]`) where every check records `{id, target, target_source, method, expected, observed, verdict}` using the strict four-state verdict set `pass | warn | fail | not_run`:
- Target parameters follow priority: `workorder` -> named journal `preset` (`presets/journals.json`) -> stated `default`.
- Export routes (Playwright Chromium -> Chromium CLI -> PyMuPDF -> `svg_tools` (`cairosvg`/`rsvg-convert`/`inkscape`) -> same-source TIFF/EPS -> matplotlib -> stdlib fallback) are accepted only after passing measurement; missing exports mark dependent checks `not_run` rather than `pass`.
- `fig.py check` performs live file-truth verification directly against the deliverables on disk (`figure.svg`, `figure.png`, `figure.pdf`): SHA-256 `artifact_hashes` invalidate stale cached measurements, missing/0-byte exports fail `EX3`-`EX7`, missing error bars or 0-mark data panels fail `DT1`-`DT4`, physical PDF page width/height are audited (`EX3`), workorder SHA-256 immutability is audited (`WO1`), structure scale claims are checked (`SC1`), and the `< 3 s` 20-defect self-check (`figkit/selfcheck.py`) runs in the live sandbox before syncing `REPORT.md` and `result.json` (preferring `indent=1` multi-line JSON and offloading large arrays to sidecars so full-schema `compliance_checks` and `source_excerpts` remain readable under 32 KB).

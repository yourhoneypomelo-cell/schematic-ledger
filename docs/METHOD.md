# Methodology & Capabilities

This document summarizes the five core methodological stages and three specialized technical capabilities implemented in `schematic-ledger` (`v1.0.0`).

## Entity Extraction (实体抽取)

`figkit/ingest.py` and `figkit/tableio.py` convert heterogeneous `/input` sources into normalized, stable-ID evidence units before drawing:
- **PDF, DOCX, and text** (`A:p<page>.s<idx>`, `T:s<idx>`): extracted via runtime-probed `PyMuPDF` (2-column reading order + span-geometry chemical subscript joining) -> `pdftotext` -> `pypdf` -> `tesseract` OCR, plus pure-Python `.docx` XML parsing. Ligatures and line-wrap hyphens are normalized while preserving Greek symbols and CJK/English punctuation.
- **Tables** (`B:r<row>`, `.xlsx`/CSV/TSV/JSON): pure-Python multi-sheet and multi-block `.xlsx` parser supporting `<mergeCells>` multi-row headers, horizontal/vertical block splitting, and exact cell coordinates.
- **Work orders & provided SVGs** (`W:/<pointer>`, `S:#<id>`): JSON Pointer leaves and live SVG `<text>`, `<g>`, shapes, connectors, and `<marker>` inventories.

`figkit/verify.py` audits provenance directly on saved figures:
- `PR1`: verifies every cited unit ID, work-order locator (`@W:/required_edits`), and table/file locator resolves to live inputs.
- `PR2`: extracts quantitative numbers and units from visible SVG text (excluding hidden elements and `<defs>`) and verifies grounding against input materials or `Decimal`-verified `calc` entries.

## Relation Modeling (关系建模)

Relations follow a 6-operator scientific visual grammar (`->`, `-|`, `--`, `=>`, `..>`, `<->`) hydrated from `presets/grammar.json` and `presets/palettes.json`, with spatial containment modeled via nested `compartment` containers:
- `JD1` (Bilingual judgement audit): checks polarity, English passive voice (`X is activated by Y`), Chinese passive/agent voice (`X被/由/受Y激活`, with nominalization guards), active-voice direction reversal, negation (`did not`, `未`), and hedging (`may`, `proposed`, `可能`).
- **Perturbation LOF double-negation & target check**: under `basis="perturbation"`, loss-of-function cues (KO/KD/deletion/inhibitor/敲除/缺失) raising a target require `-|` and lowering require `->`; perturbed entities mismatched against edge sources (outside `-mediated`/`-induced` modifiers) fail `JD1`.
- **Neutral modifications**: post-translational modifications (`phosphorylat*`, `ubiquitinat*`, `磷酸化`) are preserved as neutral without spurious polarity flags.
- `RL1`: rejects containment phrases (`located in`, `part of`, `位于`) drawn as edges and verifies visible arrowheads and dashedness directly from the saved SVG on disk (`svgin.py`).

## Layout Constraints (布局约束)

Authors compose publication figures freely in Python (`figkit/svgkit.py` `Canvas` + domain primitives + custom SVG paths, or emergency `fallback_grid.py`) while `figkit/dom_audit.py` enforces layout hygiene objectively after rendering:
- **Typography & perimeter anchoring**: Arial/Liberation/CJK font stack, relative-`dy` chemical/unit `<tspan>` sub/superscripts protecting gene/residue IDs (`GeneA1`, `S123`, `H3K4me3`), and exact perimeter anchoring on `rect`, `pill`, `ellipse`, `hexagon`, and `diamond` shapes.
- **DOM `getScreenCTM()` audit (`LY1`)**: single-pass headless Chromium measurement (with pure-Python XML fallback, `0 not_run`) detects text-to-text/node overlaps (`dx x dy pt`), text-box overflow/squish, canvas-edge clipping, detached connector ports, and broken `url(#...)` markers.
- **Source-preserving edits (`ED1`)**: provided SVGs are edited byte-preservingly via `figkit/patch.py` (`set` + `fit=shrink`, `style`, `style-rule`, `attr`, explicit opt-in `move reattach=true` / `swap-marker sync-color=true`, `rebar`, `add-box`, `add-arrow`, `remove`), verified with `ET.canonicalize()` protected-ID C14N hashing and numeric clip-magnitude diffing.

## Legend Mapping (图例映射)

Legends are generated strictly from active visual encodings and audited by `LG1`:
- **Schematic visual-grammar legend (`Canvas.legend`)**: emits swatches only for edge operators actually drawn on the canvas (zero phantom badges), matching dashed hedged styles and EN/CN labels.
- **Data chart legend (`plotkit`)**: derived directly from plotted table columns/categories using the colorblind-safe Okabe-Ito palette (`presets/palettes.json`).

## Export Compliance Checks (导出检查)

Every deliverable is measured directly on disk (`figkit/measure.py`, `figkit/verify.py`):
- **SVG & visual integrity (`EX1`, `RL1`, `LY1`)**: valid XML, unique element IDs, live selectable `<text>`, exact endpoint/head/dash parity, and DOM layout checks.
- **PNG & PDF audit (`EX1`)**: `IHDR`/`pHYs` DPI (`>= 300 DPI`), non-blank / non-over-black pixel checks, readable multi-page PDF verification, selectable text, and `EX4b` missing-glyph (`gid == 0`) detection.
- **Completeness & contract (`CP1`, `WO1`, `CT1`-`CT3`, `SC1`)**: required elements, directed causal chains (`fail` on missing step), work-order SHA-256 read integrity, honest `READY_PARTIAL` on declared `missing` gaps, contract deliverable mirroring, and `result.json <= 32 KB` with unclipped `content_map`.

## Parsing Entity-Relation Graphs from Text (从文字描述解析实体关系)

`figkit/ingest.py` performs uncapped-token stratified retrieval prioritizing target-figure captions, figure-reference prose, abstract sentences, work-order requirement hits, and perturbation cues. `/app/work/brief.md` (`<= 7,400 B`) summarizes constraints, table blocks, SVG element IDs, and ranked evidence units, while `brief_full.md` retains the full dump and `fig.py find` searches all units.

## Data-Table-Driven Legend and Panel Redrawing (数据表驱动图例重绘)

`figkit/plotkit.py` renders native editable-vector Matplotlib charts (`svg.fonttype='none'`, `pdf.fonttype=42`, hairline spines, pure-vector collections) bound directly to `tableio.py` multi-block tables:
- Every plotted bar/point/series group carries `data-mark="1"`, `data-key`, `data-col`, `data-row`, `data-value`, `data-err`, and `data-source`, paired with `plot_manifest.json`.
- `DT1` verifies exact row-key matching (preventing substring collisions such as `Sample-A` vs `Sample-A/B`), paired value/error column validation, and `Decimal` `ROUND_HALF_UP` derived calculations.
- `DT2` resolves work-order data edits, re-executes `/app/work/draw_figure.py` with `FIG_DATA_OVERRIDE` -> `versions/v2_data_update.svg`, verifies target marks moved to exact new values while untouched rows stayed invariant, and emits same-DPI `before_after.png` and `difference.png`.

## Pre-Export Compliance Verification (导出前合规检查)

`fig.py verify`, `fig.py patch`, `fig.py build`, and `fig.py check` execute all 16 full-schema checks (`pass | warn | fail`, `0 not_run`), mirror required contract filenames, and write `REPORT.md` (`<= 120` lines), `content_map.json`, and `result.json` (`<= 32 KB`).
- Export ladder: Playwright Chromium (`--no-sandbox`, offline guard) -> Chromium CLI -> CairoSVG/`rsvg-convert` (`svg_tools`, when `<marker>` is present) -> PyMuPDF -> generic SVG-driven Matplotlib renderer -> pure-Python stdlib fallback, plus same-source TIFF (Pillow) and EPS exports.
- `fig.py selftest` executes a `< 1 s` 15-defect verification suite proving all core scientific, data, SVG-edit, and structural defect detectors remain active.

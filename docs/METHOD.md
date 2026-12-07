# Methodology & Capabilities

This document summarizes the five core methodological stages and three specialized technical capabilities implemented in `schematic-ledger`.

## Entity Extraction (实体抽取)

`figkit/ingest.py` converts heterogeneous `/input` sources into normalized, stable-ID evidence units before any claim is written:
- **PDF, DOCX, and text** (`A:p<page>.s<idx>`): extracted via runtime-probed `PyMuPDF` (2-column reading order + span-geometry subscript joining) -> `pdftotext` -> `pypdf` -> `tesseract` OCR, plus pure-Python `.docx` XML parsing. Ligatures, soft hyphens, and line-wrap hyphens are normalized while preserving Greek symbols and Chinese/English punctuation.
- **Tables** (`B:r<row>`, `Bs3b6:r<row>`): CSV/TSV/JSON and pure-Python multi-sheet/multi-block `.xlsx` parsing (`<mergeCells>` multi-row headers, horizontal & vertical block partitioning, exact cell coordinates).
- **Work orders & provided SVGs** (`W:/<pointer>`, `S:#<id>`): JSON Pointer leaves and live SVG `<text>`, `<g>`, shapes, connectors, and `<marker>` inventories.

`figkit/evidence.py` audits every ledger entity:
- `PR1`: cited unit IDs must exist in `evidence_units.json`.
- `PR2`-`PR4`: substantive entity names (EN stem-aware + CN compound DP), numeric values (or `DT6`-verified `calc` results), and units must appear in source materials; fabricated IDs/numbers fail and are omitted, while grounded labels with minor prose glosses enter `human_confirmation`.
- `PR5`: paired quantitative values and conditions must co-occur in the same source sentence or table row.

## Relation Modeling (关系建模)

Relations use a strict 6-operator grammar (`->`, `-|`, `--`, `=>`, `..>`, `<->`) hydrated from `presets/grammar.json` and `presets/palettes.json`, with mandatory containment via `in=<group_id>`:
- `JD1` (Trigger word): `verb=` occurs in the cited sentence or immediate neighbor.
- `JD2` (Polarity & perturbation reversal): under `basis=perturbation`, loss-of-function cues near the source (KO/KD/deletion/inhibitor/shRNA/siRNA/敲除/敲低) invert expected polarity (loss raises target => `-|`; loss lowers target => `->`). Inverted LOF edges render cleanly as `inhibits (LOF)` / `promotes (LOF)`.
- `JD3` (Direction & voice): detects passive voice (`X is inhibited by Y`, `X被Y抑制`) and agent modifiers (`Y-induced X`) contradicting endpoint order.
- `JD4`-`JD6`: flags nearby negation (`did not`, `independent of`, `未`), unmarked hedging (`may`, `suggests`, `可能`), and missing perturbation rationale (`why="..."`) or unmarked LOF cues.
- `RL2`: rejects containment verbs (`located in`, `part of`, `位于`) drawn as edges.
- Explicit overrides (`ok=sign|direction|negation|hedge|perturbation` + `why="..."`) preserve an auditable decision trail.

## Layout Constraints (布局约束)

`figkit/layout.py` combines coarse grid hints (`at=row,col`) with deterministic publication layout and causal-rank auto-placement:
- **Typography & sizing (`LY2`, `LY6`)**: word-safe wrapping, `qty=` slab scaling, `>= 5.0 pt` printed fonts (`>= 6.0 pt` for Cell/ACS presets), and relative-`dy` chemical/unit `<tspan>` sub/superscripts protecting gene/site IDs (`svgout.py`).
- **Containers & routing (`LY1`, `LY3`-`LY5`, `LY7`-`LY10`)**: pastel-safe group borders rendered on top of headers, obstacle-avoiding orthogonal paths with `>= 22 pt` U-bracket standoff, coordinated top-entry header avoidance (`LY9`), `>= 11.5 pt` arrowhead lead-in (`LY10`), and `>= 0.5 pt` minimum strokes (`LY7`).
- **Source-preserving edits & visual refinement (`VE1`-`VE5`, `VE2b`, `SV1`)**: locked-layout v1 -> v2 edits isolate changes to target elements; provided SVGs are patched byte-preservingly by XML span with XML `c14n` SHA-256 protected-subtree locks (`VE2b`) and pixel-diff bounding-box visuals (`difference.png`). Optional transactional `fig.py refine` decouples bespoke domain vector authoring from verification via offline Chromium `getScreenCTM()` `LY1`-`LY10` + port audit (`figkit/inspect_dom.py`), immutable data-panel `c14n` locks, `SV1` anti-hallucination, and automatic atomic rollback to `versions/v1_base.svg` on any regression.

## Legend Mapping (图例映射)

Legends derive deterministically from active figure elements:
- **Schematic grammar legend**: lists only operators used in `ledger.edges` (matching dashed hedged strokes and localized CN/EN labels), embedded inside Panel `a`/`A` when data panels follow.
- **Data legend**: built strictly from plotted table categories using the colorblind-safe Okabe-Ito palette (`presets/palettes.json`).

## Export Compliance Checks (导出检查)

Every deliverable is measured objectively after writing (`figkit/measure.py`, `figkit/svgin.py`):
- **SVG editability & geometric read-back (`ED1`-`ED4`, `RL3`-`RL7`)**: live `<text>`, unique IDs, semantic layers, zero raster-only wrappers, verified endpoint/head geometry, group containment, and visible arrow/legend parity.
- **PNG & PDF audit (`EX1`-`EX7`, `FN1`)**: `IHDR`/`pHYs` DPI, RGB pixel-ink verification inside label boxes, MediaBox width vs target `width_mm`, embedded fonts (`pdffonts` CID TrueType + PDF stream check), selectable Unicode text per `content_map` element, honest RGB declaration (`EX6`), and format presence (`EX7`).
- **Completeness & contract (`LG1`, `SC1`, `CP1`-`CP6`, `CT1`-`CT3`)**: zero ledger errors, honest structure scale claims, work-order requirement coverage, per-item edit verification with `before_after.png`, data-panel fulfillment, and contract schema compliance.

## Parsing Entity-Relation Graphs from Text (从文字描述解析实体关系)

`figkit/ingest.py` runs stratified retrieval (`top_k=65`) prioritizing: (1) target-figure captions, normalized figure references, and target-page prose; (2) page-1 abstract sentences; (3) per-requirement matches; (4) perturbation cues; and (5) adjacent neighbor sentences (`s-1`, `s+1`). `brief.md` stays `<= 7,400 B` LF-only with pinned `required_edits` SVG IDs, full task/workorder constraints, top table blocks, and 4-stratum evidence units (`brief_full.md` stores the unclipped dump, and `fig.py find` searches all units).

## Data-Table-Driven Legend and Panel Redrawing (数据表驱动图例重绘)

`figkit/data.py` binds CSV/TSV/XLSX/JSON tables to bar/line panels (positive/negative values, multi-series, auto log10 X, error bars) and `map=fill` node colors without unauthorized statistical transforms:
- Plotted marks record `data-row`, `data-source`, `data-key`, `data-col`, `data-value`, and `data-err`.
- `DT1`-`DT6` verify legend/category/color parity, rendered mark & error-bar geometry against table cells, multi-panel single/multi-cell + paired-SD propagation (`versions/v2_data_update.svg` + `before_after.png`, `redrawn=false`), and `calc` arithmetic (`diff`, `ratio`, `fold`, `pct_change`, `pct_decrease`, `pp`).

## Pre-Export Compliance Verification (导出前合规检查)

`fig.py build` / `patch` / `check` emit a unified compliance profile (`compliance_report.json` and `result.json`) using strict `pass | warn | fail | not_run` verdicts:
- Export targets follow `workorder` -> live `presets/journals.json` (`panel_label_style`, width, min font) -> `default`.
- Export ladder: Playwright Chromium (`--no-sandbox`, offline route guard) -> Chromium CLI -> PyMuPDF (inline tspan/dash/marker preprocessors) -> matplotlib (Linux CJK + full parity) -> stdlib degraded fallback, plus same-source TIFF (Pillow from PNG) and EPS (`pdftops`/`gs` from PDF).
- `fig.py check` runs live SHA-256 disk re-verification, contract checks (`CT1`-`CT3`), and the `< 10 s` 20-defect in-run self-check (`selfcheck_record.json`) before syncing `REPORT.md` and `result.json`.

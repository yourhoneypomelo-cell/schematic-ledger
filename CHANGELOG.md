# Changelog

## 0.4.8 (2026-12-07)

- Cliff-immunity, multi-sheet/precision/patch P0 cures, PDF glyph-ID proof, audit-ready report upgrades, and Tier-A open-canvas polish cleanly built on `v0.4.7`:
  - **Multi-sheet Excel & CLI clarity (`ingest.py`, `fig.py`, `SKILL.md`)**: ranks `.xlsx` sheets by target figure & workorder terms before slicing so sheets `#9+` are never invisible, previews non-first blocks, emits accurate `sheet=`/`cols=` starter hints without bogus `edit rename` bait, prints `PARSE_ERRORS` in `cmd_patch`, expands `FAILED_CHECKS` & `cmd_find` snippets, and deduplicates `SKILL.md` (`7.1 KB` LF verbatim core standard) with concise-turn `max-tokens` pacing & vision-unavailable delivery rule.
  - **Data precision, patch safety & PyMuPDF/Matplotlib parity (`data.py`, `evidence.py`, `patch.py`, `measure.py`, `export.py`)**: serializes exact `:.10g` `data-value`/`data-err`/`data-y-min/max` & `<0.01` scientific tick formatting, Jaccard error-column tie-break, `JD3` nominalization guard, differential `ED2` duplicate-ID check on external SVGs, multi-`<tspan>` preservation, composite-`<g>` `translate()` move, quote-safe CSS style edits, non-text/unwrapped `content_map.json` provenance, PyMuPDF `<path>` dashed Bezier + CSS-first markers + marker-before-dash order, `black_frac > 0.55` rejection, `EX4b` PDF `gid==0` zero-tofu audit, and `layout`/`bound_panels` parity on `before_after.png`.
  - **Contract, report & Tier-A visual polish (`contract.py`, `report.py`, `layout.py`, `svgout.py`)**: edge-preserving `content_map` compaction with output-dir-only `_truncated` pointers, `CP1` bound-data metadata, `Liberation Sans` `FN1` parity, 160-char evidence quotes + `LG1`/`WO1` matrix + Source-to-SVG & `caught->fixed` rows in `REPORT.md`, header-align routing fix, flush `0.5 pt` structure slabs, inset workflow accent bar, inline arrow/formula typesetting, and open-canvas gridless styling across all 3 routes.

## 0.4.7 (2026-12-07)

- Scientific judgement accuracy, provenance traceability, and safe grouped-SVG text patching cleanly built on `v0.4.4` (`lexicon.json`, `evidence.py`, `layout.py`, `ledger.py`, `data.py`, `contract.py`, `measure.py`, `svgin.py`, `patch.py`, `fig.py`, `__init__.py`, `SKILL.md`, `templates/chart.ledger.txt`):
  - **Judgement & provenance (`lexicon.json`, `evidence.py`, `layout.py`, `ledger.py`)**: fixes LOF double-negation on knockdown/inhibitor source nodes + adds `loss-of-function`, `dn-`, and `-/-` cues; moves `phosphorylat`/`dephosphorylat`/`cleav` to neutral modification + adds `neutral_relation`; adds boundary-safe `JD6` perturbation-target mismatch check (with Greek-name/Chinese/multi-target/agent-modifier guards); merges `edit` `@sources` into v2 elements across all edit actions.
  - **Traceability, `DT6`, `WO1` & CLI hints (`data.py`, `contract.py`, `fig.py`, `measure.py`, `svgin.py`, `patch.py`)**: emits lossless per-mark `data_mark`/`error_bar` rows in `content_map.json` with `contract.py` Step 0.5 offload (preserving 100% 6-key checks & top-level `sources`), replaces all bare `"ok"` check stamps with measured counts, verifies visible-SVG `calc` presence (`DT6`), tracks workorder SHA-256 across stages (`WO1`), surfaces `raster_rebuild` declarations in `cmd_build`, appends inline `-> FIX:` hints on `FAILED_CHECKS`, and adds safe single-text `<g>` unwrap + `ED2` 0-ID guard in `patch.py`/`measure.py`.
  - **Templates & neutral styles (`__init__.py`, `SKILL.md`, `templates/chart.ledger.txt`)**: adds 9 discipline-neutral `NODE_STYLES` and multi-panel `templates/chart.ledger.txt`.

## 0.4.4 (2026-12-07)

- Brief/SVG-ID recall rescue, multi-panel data edits, live journal/palette presets, same-source TIFF/EPS, and audit/doc consistency on `v0.4.3`:
  - **Brief & SVG inventory (`ingest.py`, `SKILL.md`)**: pins 100% of `required_edits` target SVG IDs at Priority 0, caps `svg_inventory.json <= 28 KB`, expands `brief.md` task/Excel/evidence budgets (`<= 7,400 B` LF), adds `environment/resources.yaml` probe, and makes `source_pages/` crop checks conditional.
  - **Data edits, `calc` & validation (`data.py`, `patch.py`, `fig.py`, `ledger.py`)**: scores all `bound_panels` in `resolve_data_edit_request` and verifies non-target panels in `DT5`/`CP5`; adds `pct_decrease`/`pp` to `calc`; validates `panel chart=` (`INVALID_CHART`).
  - **Live presets & visual/export parity (`__init__.py`, `presets/`, `layout.py`, `export.py`)**: hydrates `EDGE_STYLES`/`GROUP_PALETTE`/`DATA_PALETTE` and `journals.json` (uppercase panel labels for Cell/Science/ACS), softens raw `group color=`, aligns hairline axes/borderless markers/workflow accent bars across all 3 routes, and derives same-source `.tiff`/`.eps`.
  - **Contract, report & docs (`contract.py`, `report.py`, `selfcheck.py`, `docs/`, `README.md`)**: fixes `selfcheck_record.json` pointer, Chinese `CP4`/`CP6`, `data_cell_propagation_proof` `redrawn=False`, `rebuilt_from_raster` banner, unclipped `REPORT.md`, compact `docs/METHOD.md < 8 KB`, and 20-defect sync.

## 0.4.3 (2026-12-07)

- Excel `<mergeCells>` multi-row headers, vertical block split, safe `sheet=` matching, CSV banner/delimiter/encoding handling, multi-cell & paired-SD `edit_request`, zero-space CN sentence split, 2-column PDF & subscript joining, bounded-DPI multi-PDF crops, word-boundary RNAi/CN `PR2` DP, JSON-Schema coercion, and `SKILL.md` cleanup.

## 0.4.2 (2026-12-07)

- Structured `add tag=`/`xml=`, property-only `required_edits`, stale `textLength` strip, composite `<g>` fill/protected-descendant guards, provided-SVG non-text DOM (`<marker>`/connectors/groups/shapes), float-normalized row keys (`1E-4`), `abs(ev)` error bars, all-negative `zero_y`, wrapped legends, and auto X-tick rotation.

## 0.4.0 - 0.4.1 (2026-12-06)

- Real-Linux 3-route visual, fallback, and SVG XML hardening on `v0.1.5`: matplotlib CJK font registration & parity, PyMuPDF `<tspan>`/dash/`<marker>` preprocessors & PDF font subsetting, `Liberation Sans` + CJK stack, bounded `brief.md <= 7,400 B` LF, Playwright offline route abort, group-coordinated `LY9`, and 20-defect Linux-safe `selfcheck`.

## 0.1.0 - 0.1.5 (2026-12-03)

- Initial `schematic-ledger` release and early hardening: stratified PDF/XLSX/DOCX ingestion, multi-block Excel parser, `PR1`-`PR5` & `JD1`-`JD6` auditing, deterministic layered SVG writer, CSV/XLSX charts (`DT1`-`DT6`), byte-preserving SVG patcher (`VE1`-`VE5`), multi-route export ladder, contract-adaptive `result.json`, and `RL7`/`DT4`/`DT5`/`CP5` verification closure.

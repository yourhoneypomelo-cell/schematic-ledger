# Changelog

## 0.4.5 (2026-12-07)

- Provided-SVG patch depth (`patch.py`, `svgin.py`, `ingest.py`, `SKILL.md`, `docs/USAGE.md`) on `v0.4.4`:
  - **Byte-preserving `swap-marker`, `rebar`, and `move reattach=true` (`patch.py`, `svgin.py`)**: CSS-shadow-proof & `&quot;`-safe `swap-marker` (reverse/explicit + PyMuPDF XML sync), linear-axis `rebar` for `<rect>` and strict 4-corner `<path>` bars (4-quadrant sign-flip, SVG default `x/y=0`, shape-derived omitted baseline + tight guard, `data-value` sync), `move reattach=true` for `<line>`, `<polyline>`, and absolute `<path>` (Bezier `C`/`S` tangent shift, `<g>` interior skip, protected-connector guard), `verify_raw_byte_preservation`, `T`/`t` endpoints, and non-text `content_map` provenance.
  - **`CP5` & starter hygiene (`patch.py`, `ingest.py`, `SKILL.md`)**: `CP5` audit for `swap-marker`/`rebar` and `_own_xml` protected checks, multi-panel schematic `edit_request` fix after synthetic `DT5`, quoted/shape-derived `work/patch.txt` stubs (unchanged `brief.md`/`svg_inventory.json`), and concise `SKILL.md` (`<= 7,200 B` LF).

## 0.4.4 (2026-12-07)

- Brief/SVG-ID recall rescue, multi-panel data edits, live presets, same-source TIFF/EPS, and audit/doc consistency on `v0.4.3`:
  - **Brief & inventory (`ingest.py`, `SKILL.md`)**: pins 100% of `required_edits` SVG IDs at Priority 0, caps `svg_inventory.json <= 28 KB`, expands `brief.md` task/Excel/evidence budgets (`<= 7,400 B` LF), adds `environment/resources.yaml` probe, and makes `source_pages/` crop checks conditional.
  - **Data edits, `calc` & validation (`data.py`, `patch.py`, `fig.py`, `ledger.py`)**: scores all `bound_panels` in `resolve_data_edit_request` and verifies non-target panels in `DT5`/`CP5`; adds `pct_decrease`/`pp` to `calc`; validates `panel chart=` (`INVALID_CHART`).
  - **Live presets & visual/export parity (`__init__.py`, `presets/`, `layout.py`, `export.py`)**: hydrates `EDGE_STYLES`/`GROUP_PALETTE`/`DATA_PALETTE` and `journals.json` (uppercase panel labels for Cell/Science/ACS), softens raw `group color=`, aligns hairline axes/borderless markers/workflow accent bars across all 3 routes, and derives same-source `.tiff`/`.eps`.
  - **Contract, report & docs (`contract.py`, `report.py`, `selfcheck.py`, `docs/`, `README.md`)**: fixes `selfcheck_record.json` pointer, Chinese `CP4`/`CP6`, `data_cell_propagation_proof` `redrawn=False`, `rebuilt_from_raster` banner, unclipped `REPORT.md`, compact `docs/METHOD.md < 8 KB`, and 20-defect sync.

## 0.4.3 (2026-12-07)

- Table-parsing, multi-cell/paired-SD edit, multi-PDF crop/2-col extraction, Chinese/RNAi evidence, and JSON-Schema hardening on `v0.4.2`:
  - **Excel/CSV & multi-cell/SD (`data.py`, `fig.py`, `patch.py`)**: `<mergeCells>` headers, vertical block split, normalized `sheet=` + `DT4=fail`, CSV banners/`;`/GB18030, and multi-cell/paired-SD `edit_request`.
  - **PDF crops, 2-col & CN/RNAi (`ingest.py`, `evidence.py`)**: Chinese `。！？` split, span-geometry subscript joining & 2-column reading order, bounded-DPI multi-PDF `source_pages/` crops (`brief.md <= 7,400 B` LF), case-sensitive `sh/si` RNAi, comma `ok=` tags, and Chinese `PR2` DP.
  - **JSON-Schema & `SKILL.md` (`contract.py`, `SKILL.md`)**: strips duplicate `output/`, adds JSON-Schema coercion, tries compact JSON before trimming `content_map`, and clarifies `edit_request`/`attr`/`remove`/`ok=perturbation`/`xlabel`/`ylabel`.

## 0.4.2 (2026-12-07)

- Surgical SVG patch, provided-SVG non-text DOM, numeric data-edit, and live-bug seal hardening on `v0.4.1`:
  - **SVG patch & CSS/text (`patch.py`, `svgin.py`, `export.py`)**: `add tag=`/`xml=`, property-only `required_edits`, stale `textLength` strip, multiline `<tspan>`, composite `<g>` fill separation, protected-descendant refusal, `attr` shorthand, comment-safe span lookup, entity-safe CSS (`&quot;`), and `<tspan>/<circle>/<path>` `move` audit.
  - **Non-text DOM & data robustness (`svgin.py`, `data.py`, `export.py`, `fig.py`, `layout.py`)**: `<marker>`/connectors/groups/shapes inventory, float-normalized keys (`1E-4`), scale-aware `DT5`/`CP5`, clamped error bars, all-negative `zero_y`, wrapped legends, `-28 deg` ticks, auto `log10` X, `cmd_check` unpack fix, and `edit relabel`.

## 0.4.1 (2026-12-07)

- Evidence-recall, multi-route fallback, and layout fixes on `v0.4.0`: bounded `brief.md <= 7,400 B` LF (`brief_full.md`), decimal/caption-safe sentence splitting, Playwright offline abort, matplotlib mathtext/unicode-minus/error-bars/negative-bars, PyMuPDF `<tspan>`/dash/marker preprocessors, `pdffonts` `CID TrueType` & `TJ` extraction, raw LF/CRLF patch bytes, group-coordinated `LY9`, full-schema `compliance_checks`, literal `\n` unescape, and `Ni(OH)2`/`Auδ+`.

## 0.4.0 (2026-12-06)

- Real-Linux multi-route visual, fallback, and source SVG XML hardening on `v0.1.5`: Linux CJK matplotlib fonts + full data-panel parity, PyMuPDF Unicode sub/sup + dash/marker expansion + PDF font subsetting, `Liberation Sans` + CJK stack, unique `legend-swatch-*` IDs, CJK-adjacent chemical sub/sup, Chinese grammar legend, header-safe routing, CRLF-preserving patch, and 20-defect Linux-safe `selfcheck`.

## 0.1.5 (2026-12-03)

- Closed three reproduced final-verification loopholes (`RL7`/`JD1`-`JD6` saved-SVG read-back, exact row-key `DT5` + paired error-column `DT4` + error-bar read-back, and per-item `CP5` SVG edit audit), added `P12` node clearance (`LY1`), and embedded Core Verification Standard in `SKILL.md`.

## 0.1.0 - 0.1.4 (2026-12-03)

- Initial `schematic-ledger` release and early hardening: stratified PDF/XLSX/DOCX ingestion (`ingest.py`), multi-block Excel parser, `PR1`-`PR5` & `JD1`-`JD6` auditing, deterministic layered SVG writer, CSV/XLSX charts (`DT1`-`DT6`), byte-preserving SVG patcher (`VE1`-`VE5`), multi-route export ladder, contract-adaptive `result.json`, strict checks (`LG1`, `RL6`, `CP1`-`CP6`, `LY6`-`LY10`), and bundled verification suite.

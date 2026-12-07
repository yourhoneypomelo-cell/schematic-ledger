# Changelog

## 0.5.1 (2026-12-07)

- Structured claim completeness & delivery-state consistency (`report.py`, `fig.py`, `SKILL.md`):
  - **Structured SVG Claim Read-Back (`CP1`)**: verify directed transfers/chains, binary polarity/hedging relations (with alias, compartment containment, multi-hop path, and LOF double-negation equivalence), before->after numeric transitions, and required unit-bearing quantities directly against visible saved SVG `<text>` and `<g id="rel-*">` elements (excluding hidden SVG text, XML coordinates, un-rendered `edge.why`, and stale `edit.before`); write per-claim traceability to `work/claim_audit.json` and re-evaluate `CP1` live inside `fig.py check`.
  - **Actionable Fix Routing**: point missing relations, reversed direction, or missing values directly to `work/ledger.txt` + `fig.py build` (incl. `refine` rollback hint), keeping ledger-SVG consistency, data-panel lock, and protected-ID checks intact.
  - **Honest Terminal Signal (`fig.py check`, `SKILL.md`)**: emit `READY_TO_FINISH` (`rc=0`) only for `status=complete`; emit `READY_PARTIAL` (`rc=0`) listing declared `missing_material` omissions when `status=partial` with zero check failures; exit `2` on any check/contract/format failure.

## 0.5.0 (2026-12-07)

- Monotonic visual refinement, Chromium DOM/XML geometry audit, and `v0.4.8` cliff fixes:
  - **DOM/XML Auditor (`figkit/inspect_dom.py`, `fig.py inspect`)**: offline Chromium `getScreenCTM()`/`getPointAtLength()` audit fused into export (XML fallback), printed-pt `LY1`-`LY10` & port gaps (`data-from`/`data-to`, header text, arrowhead lead-in, `textLength` squish, differential patch checks).
  - **Transactional Refine & Precision (`fig.py refine`, `svgin.py`, `export.py`, `report.py`, `SKILL.md`)**: `_refine_stage/` staging (`480 s` / 2-try breaker), ancestor-aware `<g data-kind="panel">` & protected XML `c14n` SHA-256 locks (`VE2b`), signed `SV1` anti-hallucination, CSS marker/non-rect read-back, RGBA-safe `difference.png` bounds, `Decimal` `ROUND_HALF_UP` `DT6`, live `cmd_check` parity, hard-gate rollback to `v1_base.svg`.
  - **Hotfixes (`ingest.py`, `export.py`, `measure.py`, `evidence.py`, `SKILL.md`)**: fix `want_supp` DOI/Serine false matches, quote multi-word Excel starter hints, rescue PDF missing glyphs via PyMuPDF fallback (`EX4b` warn), add plural `JD3` nominalization stems, drop `--no-export` and early-request rush.

## 0.4.8 (2026-12-07)

- Cliff-immunity, multi-sheet Excel ranking, exact `:.10g` precision & `<0.01` sci ticks, `JD3` nominalization guard, differential `ED2`, multi-`<tspan>` & composite-`<g>` patch moves, PyMuPDF dashed Bezier + CSS-first markers, `EX4b` PDF glyph audit, edge-preserving `result.json` compaction, `Liberation Sans` `FN1`, `REPORT.md` Source-to-SVG & `caught->fixed` tables, and Tier-A open-canvas styling.

## 0.4.7 (2026-12-07)

- Scientific judgement & traceability on `v0.4.4`: LOF double-negation & `phosphorylat` neutral bucket, `JD6` perturbation-target audit, v2 `ed.sources` merge, lossless `data_mark`/`error_bar` `content_map.json` + Step 0.5 offload, visible-SVG `DT6`, `WO1` workorder SHA-256, `FAILED_CHECKS` inline `FIX` hints, single-text `<g>` unwrap, 9 neutral `NODE_STYLES`, and `templates/chart.ledger.txt`.

## 0.4.4 (2026-12-07)

- Brief/SVG-ID recall rescue (`required_edits` Priority 0, `svg_inventory.json <= 28 KB`, `brief.md <= 7,400 B` LF, `resources.yaml` probe), multi-panel `DT5`/`CP5`, `calc` `pct_decrease`/`pp`, live presets (`journals.json`, uppercase panel labels), same-source TIFF/EPS, and 20-defect sync.

## 0.4.3 (2026-12-07)

- Excel `<mergeCells>` multi-row headers, vertical block split, safe `sheet=` matching, CSV banner/delimiter/encoding handling, multi-cell & paired-SD `edit_request`, zero-space CN sentence split, 2-column PDF & subscript joining, bounded-DPI multi-PDF crops, word-boundary RNAi/CN `PR2` DP, JSON-Schema coercion, and `SKILL.md` cleanup.

## 0.4.2 (2026-12-07)

- Structured `add tag=`/`xml=`, property-only `required_edits`, stale `textLength` strip, composite `<g>` fill/protected-descendant guards, provided-SVG non-text DOM (`<marker>`/connectors/groups/shapes), float-normalized row keys (`1E-4`), `abs(ev)` error bars, all-negative `zero_y`, wrapped legends, and auto X-tick rotation.

## 0.4.0 - 0.4.1 (2026-12-06)

- Real-Linux 3-route visual, fallback, and SVG XML hardening on `v0.1.5`: matplotlib CJK font registration & parity, PyMuPDF `<tspan>`/dash/`<marker>` preprocessors & PDF font subsetting, `Liberation Sans` + CJK stack, bounded `brief.md <= 7,400 B` LF, Playwright offline route abort, group-coordinated `LY9`, and 20-defect Linux-safe `selfcheck`.

## 0.1.0 - 0.1.5 (2026-12-03)

- Initial `schematic-ledger` release and early hardening: stratified PDF/XLSX/DOCX ingestion, multi-block Excel parser, `PR1`-`PR5` & `JD1`-`JD6` auditing, deterministic layered SVG writer, CSV/XLSX charts (`DT1`-`DT6`), byte-preserving SVG patcher (`VE1`-`VE5`), multi-route export ladder, contract-adaptive `result.json`, and `RL7`/`DT4`/`DT5`/`CP5` verification closure.

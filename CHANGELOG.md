# Changelog

## 0.2.8 (2026-12-05)

- **Evidence Recall & Scan Brief (`ingest.py`, `SKILL.md`)**:
  - Replaced linear `ranked[:25]` truncation in `work/brief.md` with 4-stratum round-robin interleaving (target figure captions, perturbation/LOF cues, page-1 abstract, general ranked) and tightened compact table previews/snippets (max 2 inline, full 4 in `brief_full.md`) so `>= 2.6–3.6 KB` stays reserved for evidence sentences within the `7,400 B` LF-only ceiling.
  - Hardened auto-generated `data`/`panel` snippets: case-sensitive `SD`/`SE` error detection (avoiding false matches on element column `"Se"`), strictly adjacent value-error pairing, same-unit column grouping (preventing mixed-unit Y axes), clamped `@prefix:r1-rN` ranges (`<=40` XLSX / `<=200` CSV), safe `xlabel="Category"` for synthetic blank-header `col_*` columns, expanded `edit_request` preview (`260 -> 620` chars), unit-tolerant `width_mm` parsing, and footer-preserving stdout slicing.
  - Restored concise noun-phrase, verbatim `verb="<1-2 words from sentence>"`, schematic `edit` trigger, `=> basis=hedged`, `attr`/`remove` patch actions, and `brief_full.md` / `source_pages/` pointers inside `SKILL.md` (`~7.1 KB`, 55 lines).
- **Result Traceability, Deliverable Mirroring & Reviewer Report (`contract.py`, `report.py`, `fig.py`)**:
  - Stripped redundant leading `output/` / `outputs/` prefixes in `resolve_contract_file_targets` (preventing double-nested `output/output/` copies), added string `case.json["workorder"]` path resolution and custom `result.json` mirroring, and re-ran `mirror_contract_deliverables` after post-`check` `REPORT.md`/`result.json` updates so mirrored targets are never stale.
  - Inverted 32 KB `result.json` overflow priority (after `indent=1` and deduplicating 4x repeated `workorder_audit.stages` hashes): passing `compliance_checks` compact to `{id, verdict, observed}` (full schemas in `compliance_report.json`) **before** evicting `source_excerpts`, `locator`, or schematic `content_map` rows; raised `human_confirmation` head cap (`10 -> 20`) and fixed Step 3 `_ind1_len` check.
  - Fixed `CT3` expected status on `missing_material` (`expected="partial"` instead of `"complete"`), corrected `_CHECK_FIX_HINTS["CT3"]`, skipped conditional `before_after`/`edit_record` in `CT2` on non-edit cases, added `raster_rebuild` `human_confirmation` entry, and enriched `REPORT.md` with `data_cell_propagation_proof` before/after values, `raster_rebuild` disclosure, non-zero-first warning metrics (preventing `LY1` trigger clipping), patch scope + `CP1` wording, expanded relations (`16 -> 24`), full caption (`480` chars), `stage=check` header sync, and `16` unique confirmation items.

## 0.2.7 (2026-12-05)

- **Contract Verification & 32 KB Result Integrity (`contract.py`, `report.py`, `fig.py`, `measure.py`)**:
  - Removed directory-prefix stripping from `saved_files` during 32 KB trimming and resolved relative deliverable paths against `out_dir` with non-empty (`> 0 B`) checks in `CT2`; added `case.json["deliverables"]` mirroring and moved `CT1`–`CT3` after live check merging so resolved failures cleanly restore `status="complete"`.
  - Preserved `export_check` strictly as a `dict` (never mutating to strings), raised `change_records` caps (`8 -> 25`), added `indent=1` multi-line JSON serialization prior to sidecar offloading, extended `content_map.json` sentence slices to 600-char word boundaries, attached `export_check` to `data_mark`/`error_bar` rows, and upgraded `CT1`, `CT2`, `CP1`, `ED2`, `EX2` (`label_ink`), `EX7`, and `VE2` (last bare `"ok"` removed) to quantitative observations.
  - Replaced `REPORT.md` double-ellipsis (`......`) fragments with ~104-char verb-centered snippets, added the figure caption block, expanded exception bullets to 140 chars, and deduplicated `human_confirmation` by `element_id`.
- **Compact Output Sizing, Fast Pacing & Text Ingestion (`SKILL.md`, `ingest.py`, `evidence.py`, `ledger.py`, `docs/GRAMMAR.md`, `templates/chart.ledger.txt`)**:
  - Trimmed `SKILL.md` (`6.8 KB`, 55 lines, verbatim Core Verification Standard preserved), `docs/GRAMMAR.md` (`6.7 KB`, 5 copy-paste recipes), `work/brief.md` (`<= 7.4 KB` with full overflow in `brief_full.md`), and `scan` stdout (`<= 5.5 KB`) so tool outputs stay intact under 8 KB limits; added `templates/chart.ledger.txt` and fixed `write_starter` `=|` -> `=>`.
  - Fixed decimal-digit truncation in `split_sentences` (e.g. `0.5 M`, `31.93 W`), raised XLSX scan cap (`8 -> 24` sheets), capped CSV/OCR blow-ups, added up to 4 copy-paste `data`/`panel` hints with duplicate-header column letters & `scale=log` detection, and auto-rendered up to 2 target-figure PDF page previews (`150 DPI`).
  - Added `neutral_relation` lexicon bucket (moving ambiguous stems out of strict polarity buckets), restored `allow_stem=True` for non-group nodes, allowed `ok=negation` on `-|`, added `find_units` single-phrase auto-split, numeric boundary matching, primary PDF boosting, and `step=` timing alongside `total_elapsed=`.
- **Data Propagation, Charts, Layout, Icons, Export & Patch (`data.py`, `layout.py`, `icons.py`, `svgout.py`, `export.py`, `patch.py`)**:
  - Normalized Excel scientific float jitter (`1.0000000000000001E-5 -> 1e-5`, `1E-4 -> 0.0001`), added `_num_keys_equal` float-equivalence matching with reference-prefix/sheet-alias guards and `old_value` tie-breaking, switched CSV loading to `csv.reader` with duplicate-header disambiguation, passed `<mergeCells>` with `cols=`, rendered `10^{k}` power-of-10 X-ticks, auto-enabled log-X on multi-decade `line` plots, prevented grouped-bar value-label overlap, suppressed redundant numeric single-series bar legends, and passed `bound_panels_after` to `export_verified_before_after`.
  - Switched `col_gaps` to per-group bounding spans (eliminating phantom ragged-cell gutters), deduplicated compaction search (`-31%` CPU), gated `can_lone_expand` against spanning multi-row groups, added gated 2-row workflow snake fallback, restored ASCII-CJK spacing, suppressed redundant workflow circle badges when labels start with `Step/Stage/Phase N`, guarded inorganic/MOF/polymer membranes against biological bilayers plus 5 node-icon false positives, restored 7 whitelisted chemical formulas (`HCO3`, `HNO3`, `HPO4`, `HSO4`, `KHCO3`, `MAPbI3`, `FAPbI3`) with `CoV2`/`NaV1.5`/`Type A-1`/`Day 10-5` guards, and added Inkscape layer metadata + `<title>`/`<desc>`.
  - Upgraded `VE5` to `el.getCTM()` tilted-tick detection & CJK-weighted squish, blocked external HTTP(S) in Playwright (`domcontentloaded`), reported real Playwright metadata version, supported unit-qualified `viewBox` injection, prioritized `WenQuanYi Zen Hei` in matplotlib with PyMuPDF pre-subset fallback retry, and fixed `patch.py` mixed text+`<tspan>`, per-slot `textLength` stripping, CSS class `<tspan>` & comma selectors, non-text edited shapes in `content_map.json`, multi-round `original.svg` protection, `move` `ValueError`, and real patched-SVG `FN1` font auditing.

## 0.2.6 (2026-12-05)

- Added differential local-bbox `VE5` squish checks, Chromium `Type3` PDF embedding recognition, TrueType CJK font priority, PyMuPDF `subset_fonts()`, numeric `=` coordinate key resolution, adaptive scientific `_format_num`, asymmetric tight-gap stubs, `source_excerpts` deduplication, quantitative compliance counts, inorganic stoichiometry typesetting, and CJK anti-widow wrapping.

## 0.2.5 (2026-12-05)

- Fixed Linux self-check fallback isolation (`chromium_cli`/`svg_tools`), matplotlib catalyst `KeyError`, PyMuPDF CSS gradient flattening, angled `-28 deg` tick `VE5` overlap, unescaped `\n` ledger labels, case-sensitive `sh`/`si` perturbation detection, multi-decade log `DT4`/`DT5` readback, `patch.py` multi-`<tspan>`/`inkpad:text`, pretty multi-line `result.json`, `WO1` hashing, and horizontal width compaction.

## 0.2.4 (2026-12-04)

- Stripped stale `textLength`/`lengthAdjust` attributes from edited `<text>`/`<tspan>` tags in `patch.py` and added `VE5` glyph-squish auditing in `export.py`/`fig.py`.
- Compressed sparse 2D `panel ... at=r1-r2,c1-c2` row coordinates into logical vertical bands (`layout.py`), preserved locked Panel `a` geometry in `v2_data_update` (`data.py`), added biological residue-position guards (`K63`/`K158`) and partial-charge superscripting (`svgout.py`).

## 0.2.3 (2026-12-04)

- Hardened 32 KB `result.json` size-cap preservation (`contract.py`), PyMuPDF gradient flattening, `pdffonts` `CID TrueType` & PDF `TJ`/`ToUnicode` decoding (`measure.py`), CJK font stacks & wrapping, surgical SVG CSS/transform patching, multi-series CSV/XLSX data binding, scientific evidence checks (`JD1`–`JD7`, `NT1`, `PR1`–`PR5`), and 20-defect in-run self-check (`selfcheck.py`).

## 0.2.2 (2026-12-04)

- Fused Chromium PNG/PDF export and `VE5` DOM auditing into a single Playwright session (`export.py`), hardened perturbation agent / resistance polarity / direction checks (`evidence.py`), and aligned `LY1`/`LY4` dense-mechanism layout gates.

## 0.2.1 (2026-12-04)

- Added `figkit/icons.py` (pure-SVG scientific vector iconography and sculpted membrane/nucleus/catalyst/workflow/device compartments), direct vertical cross-group routing, exact non-rectangular shape-perimeter anchoring (`diamond`/`ellipse`/`hexagon`/`pill`), smooth Bezier bends, and logarithmic minor ticks / `±SD` ribbons.

## 0.2.0 (2026-12-04)

- Adopted open-canvas publication chart styling (hairline L-axes, borderless solid shape+color markers, full IUPAC/ion subscript & superscript formatting, restrained editorial palettes, warm-stone lipid bilayers, and clean edge-label halos).

## 0.1.9 (2026-12-04)

- Added multi-row grouped Excel header parsing, 2D multi-panel grid composition, `hbar`/`scatter`/`heatmap`/`box`/`scale=log` charts, semantic node shapes & PTM badges, height-aware vertical compaction, and differential `ED2` duplicate-ID auditing.

## 0.1.8 (2026-12-04)

- Hardened perturbation double-negation & `JD7` checks, axis-title semantics (`DT7`), legend wrapping, X-tick decimation, CJK sentence splitting, and honest `raster_rebuild` declarations.

## 0.1.7 (2026-12-04)

- Unified Arial typography across presets and renderers, added property-only `required_edits` support, clause-level edit-request parsing (`work/edit_request_parse.json`), workorder SHA-256 auditing (`WO1`), identical-renderer `before_after` preview verification, and vertical top-to-bottom (`+90 deg`) corridor labels.

## 0.1.6 (2026-12-04)

- Added discipline-appropriate/neutral node types (`NT1`), `data_mark`/`error_bar` table provenance in `content_map.json`, perturbation-target correspondence (`JD6`), and raw-byte LF/CRLF SVG preservation (`VE1`).

## 0.1.5 (2026-12-03)

- Added live disk `RL3`–`RL5`/`RL7` SVG read-back, exact row-key & paired error-column data verification (`DT4`/`DT5`), per-item `verify_workorder_edits_on_svg` (`CP5`), and embedded the Core Verification Standard in `SKILL.md`.

## 0.1.0 – 0.1.4 (2026-12-03)

- Initial deterministic pipeline (`scan`, `find`, `build`, `patch`, `check`, `selftest`), evidence-grounded ledger grammar, grid auto-layout, multi-route export (`Chromium`/`PyMuPDF`/`matplotlib`/stdlib), byte-preserving SVG patcher, `PR5` condition-value co-occurrence, `SC1` scale honesty, and `LG1`/`CP1`–`CP6`/`RL6`/`LY6`–`LY10` strict compliance checks.

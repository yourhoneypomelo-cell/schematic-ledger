# Changelog

## 0.1.5 (2026-12-03)

- Closed three reproduced final-verification loopholes across `evidence.py`, `data.py`, `patch.py`, `svgin.py`, `report.py`, `fig.py`, `lexicon.json`, and `SKILL.md`:
  - **Scientific relation & visible legend audit**: added active-voice reversed-direction detection (`JD3`), extended `JD2` sign checks across `=>` and `--`, added `"infer"` / `"propose"` / `"hypothesize"` / `"推断"` / `"提出"` hedge cues (`JD5`), required `basis=perturbation` `why=` to name both what was perturbed and what outcome was measured (`JD6`), required participant presence in cited sentence windows (`JD1`), and added live disk `RL3`-`RL5` + `RL7` (visible arrow geometry, dashedness, and legend swatch consistency) inside `fig.py check`.
  - **Exact data-edit row resolution, paired error-column validation & error-bar endpoint read-back**: replaced substring row matching with longest-first boundary-safe resolution across English/Chinese edit requests (`resolve_data_edit_request`), removed silent fallback to row 0 on unresolved/ambiguous row keys (`DT5`), added generic semantic + positional value/error column pairing verification (`check_paired_error_column` -> `DT4`), and read back actual error-bar upper/lower SVG endpoints (`extract_error_bar_endpoints`) in `verify_data_svg`, `run_propagation_proof`, and live disk `fig.py check`.
  - **Per-item SVG edit verification against saved SVG**: added `verify_workorder_edits_on_svg` in `patch.py` wired into `fig.py patch`, `fig.py build`, and `fig.py check` (`CP5`), comparing every requested element, property (CSS/attribute/tspan normalized), final value, and protected ID directly against the saved SVG, listing all unmet requirements, and returning `status=partial` whenever any item is missing, ambiguous, or incorrect.
  - Embedded the generic Core Verification Standard into `SKILL.md`, removed case-specific numbers/examples from Skill docs and presets, and added a post-`READY_TO_FINISH` stop-extra-script guard.
  - **Edge-label vs node-box clearance (`LY1` / `layout.py`)**: separated hard node-box blockers from soft arrowhead halos, added compact multi-line wrap fallback and wider shift ladder in `_place_edge_labels`, and enforced `label_node_overlaps == 0` in `LY1`.

## 0.1.4 (2026-12-03)

- Closed all post-execution strictness loopholes across `fig.py`, `report.py`, `measure.py`, and `layout.py` so broken or incomplete outputs can never pass `complete` or `READY_TO_FINISH`:
  - Added **`LG1`** (fails on any ledger syntax/reference error such as `UNKNOWN_GROUP`) and **`RL6`** (fails whenever any authored group, node, or edge is silently dropped before rendering).
  - Upgraded **`CP1`** to audit **actually drawn figure elements** (nodes, groups, edges, bound panels, edits — never title/caption prose) with technical-ID coverage and behavioral `DT5`/color-map verification, upgrading uncovered requirements from `warn` to hard `fail`.
  - Upgraded **`CP4`** to hard `fail` on any work-order or structure figure missing a caption or omitting `"not to scale"` when `scale=none`.
  - Added **`CP5`** (hard `fail` when `workorder.edit_request` or `required_edits` was skipped or lacks live `edit_record.json` / `before_after.png` on disk) and **`CP6`** (hard `fail` when `/input` contains data tables and workorder asks for a chart/data panel yet 0 panels/marks are bound).
  - Upgraded **`LY6`/`LY7`** to measure **effective printed font and stroke size** after scaling to workorder `width_mm` (catching multi-column sprawl that shrinks printed fonts below 6 pt), added **`LY8`** (zero disconnected orphan nodes), **`LY9`** (zero edges crossing group header text), **`LY1`** edge-label overlap enforcement (`label_overlaps == 0` with elevated separation penalty), and **`LY10`** bent arrowhead standoff enforcement (`>= 11.5 pt` lead-in, default `15 pt` entry stub preventing squished arrowheads).
  - Fixed `_format_sci_label` (`data.py`) to preserve pre-braced `_{...}`/`^{...}` subscripts on chart axis titles, added verbatim `before` style capture in `patch.py`, printed `FAILED_CHECKS` directly in `fig.py build` stdout, removed all request-compression / no-image-inspection wording from `SKILL.md` and docs, added optional visual inspection of `figure.png` / `before_after.png` after `fig.py check`, scaled `matplotlib` & stdlib fallback PDF/PNG exports to workorder `target_width_mm` (with error-bar drawing), added CJK tokenization & bilingual anchor matching in `CP1` for Chinese workorders, and added `pdftoppm + tesseract` OCR fallback when `fitz` is unavailable.

## 0.1.3 (2026-12-03)

- Upgraded `.xlsx` table parser (`data.py`, `ingest.py`, `ledger.py`) for multi-block horizontal publisher Source Data sheets (side-by-side panels separated by blank columns): partitions blocks by empty separator columns, detects local headers, disambiguates repeated headers without cross-block clobbering, preserves exact Excel cell coordinates, adds `cols=` / `block=` selectors and column-letter resolution, and caps huge time-series sheet scan depth (`max_rows=120`) for fast `scan`.
- Added **`PR5` claim-level condition-value co-occurrence verification** (`evidence.py`): catches swapped operating conditions across rows or sentences even when every individual number appears elsewhere in the materials.
- Hardened **live file-truth `fig.py check`** (`fig.py`, `data.py`, `measure.py`, `export.py`): binds cached check measurements to SHA-256 `artifact_hashes` on disk, re-verifies modified/missing/0-byte PNG & PDF files live, fails `DT1`/`DT2`/`DT4` whenever a declared panel yields 0 marks or missing error bars (`class="error-bar"` / `data-expected-err-bars`), fits exported PDF/PNG physical page width to workorder `width_mm` (keeping provided SVGs 100% byte-preserving), and enforces strict `EX3` physical width auditing.
- Aligned hedged-polarity visual grammar (`layout.py`, `SKILL.md`, `docs/GRAMMAR.md`): polarity-preserving hedged edges (`-| basis=hedged` dashed T-bar, `-> basis=hedged` dashed arrow) now emit exact matching dashed swatches and labels in the visual grammar legend.
- Added **`SC1` structure scale-ratio honesty check** (`layout.py`, `measure.py`): computes true `qty` ratio vs rendered box height ratio and rejects misleading proportional claims when distortion exceeds `1.5x`, switching structure examples to explicit `scale=none` with labeled nominal thicknesses.

## 0.1.2 (2026-12-03)

- Upgraded target-figure retrieval (`ingest.py`): normalized `figure03` / `Fig. 03` / `Figure 3` / `图3` regex matching across workorder, `case_id`, and `task.md`; added full multi-sheet `.xlsx` indexing (`B`, `Bs2`, ...) for Nature/Cell Source Data workbooks; added pure-Python stdlib `.docx` text extraction.
- Hardened relation & provenance precision (`evidence.py`, `presets/lexicon.json`): expanded generic prose anchor protection in `PR2` (retaining grounded outcome nodes as `weak` while still strictly dropping fabricated IDs/numbers/units); scoped `JD3` passive-voice detection per individual cited sentence and clause window (eliminating cross-sentence false positives); scoped `JD5` hedge checks to a 75-character trigger-verb window and removed ambiguous `"could "` hard-fails.
- Upgraded publication layout & edit fidelity (`layout.py`, `export.py`, `report.py`): redirected cross-column top-entry edges on grouped nodes to side entry so edges never cross group header text (`P5`); rounded edge-segment sort keys to `1e-3 pt` to eliminate floating-point tie-flips during locked-layout v1 -> v2 edits (`VE1`/`VE2`); formatted loss-of-function perturbation edge labels clearly (`inhibits (LOF)` / `promotes (LOF)`) instead of printing inverted raw verbs on `-|` bars; normalized `before_after.png` left/right panels to identical display scale across mismatched DPIs; added a concise machine-measured Verification Matrix to `REPORT.md`.
- Streamlined live agent workflow (`SKILL.md`, `fig.py`, `patch.py`, `ledger.py`): auto-runs `DT5` data propagation (`versions/v2_data_update.svg` + `before_after.png`) inside `fig.py build`, adds CSS shorthand & hyphenated aliases to `patch.py`, accepts compact `at=r1-r2,c1-c2` and `@(id1, id2)` syntax in `ledger.py`, syncs `REPORT.md` inside `fig.py check` with `READY_TO_FINISH`, and avoids redundant source-code lookup turns.

## 0.1.1 (2026-12-03)

- Hardened Linux Docker headless rendering: added `--no-sandbox`, `--disable-setuid-sandbox`, `--disable-dev-shm-usage`, `--disable-gpu` to Playwright Chromium and added a system Chromium/Chrome CLI fallback route (`export.py`).
- Added pure-Python stdlib `.xlsx` workbook ingestion & chart binding (`data.py`, `ingest.py`) with multi-sheet and banner-row support.
- Fixed negative-value bar chart geometry (`y=0` baseline, downward label placement, `DT4` negative-bar geometry read-back, and multi-series/line/negative `matplotlib` fallback).
- Implemented `data ... map=fill` schematic node color binding and deterministic non-statistical derived-number arithmetic verification (`calc` / `DT6`: `diff`, `ratio`, `fold`, `pct_change`).
- Added custom `output_contract` / `workorder.output_files` deliverable filename mirroring (`contract.py`, `fig.py`, `CT2`).
- Upgraded `fig.py scan` with deterministic case-mode auto-routing (`provided_svg_patch`, `raster_rebuild`, `schematic_plus_data`, `locked_edit_v2`), auto-written `svg_inventory.json` & `patch.txt` starter, and table previews in `brief.md`.
- Upgraded `PR2` with morphological stem fallback and anchored-ID gloss downgrading to `weak` (preventing false drops on inflected scientific labels while strictly dropping fabricated IDs, numbers, and units).
- Added fail/warn-first priority retention in `result.json` size-cap trimming and a top-level crash guard writing an atomic fallback `result.json` on unexpected exceptions.

## 0.1.0 (2026-12-03)

- Initial complete release of `schematic-ledger` (`fig.py` + 13 pure-Python-core `figkit` modules).
- Implemented stratified target-figure evidence unit extraction (`ingest.py`) and contract-adaptive atomic `result.json` writer (`contract.py`).
- Added bilingual EN/ZH relation lexicon (`presets/lexicon.json`), provenance checks (`PR1`-`PR4`), and judgement checks (`JD1`-`JD6`, `RL1`-`RL2`) with loss-of-function perturbation reversal (`evidence.py`).
- Built deterministic layout engine (`layout.py`) with coarse grid hints, group-band automatic causal-rank fallback, locked-layout v1 -> v2 editing, typographic sub/superscripts (`svgout.py`), and obstacle-avoiding orthogonal edge routing.
- Built CSV/TSV/JSON data-bound bar and line panels with geometry-to-cell verification and single-cell propagation proof (`data.py`).
- Built byte-preserving span-level patcher for third-party SVGs with `old=` guards, protected IDs, dangling-connector detection, and raster-original declarations (`svgin.py`, `patch.py`).
- Implemented multi-route validated export ladder (Chromium -> PyMuPDF -> matplotlib -> stdlib degraded fallback, `export.py`) and pure-Python PNG/PDF/SVG measurement (`measure.py`).
- Added 3-class exceptions, `build_history`, `rework_record`, `<= 150`-line `REPORT.md` (`report.py`), and `< 10 s` 12-defect in-run self-check (`selfcheck.py`).
- Packaged 8 reference documents, 4 presets (publisher-verified journal specs), 4 starter templates, a minimal runnable example, and a 5-case synthetic verification suite.

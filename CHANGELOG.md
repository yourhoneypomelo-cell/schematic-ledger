# Changelog

## 0.1.2 (2026-12-03)

- Upgraded target-figure retrieval (`ingest.py`): normalized `figure03` / `Fig. 03` / `Figure 3` / `图3` regex matching across workorder, `case_id`, and `task.md`; added full multi-sheet `.xlsx` indexing (`B`, `Bs2`, ...) for Nature/Cell Source Data workbooks; added pure-Python stdlib `.docx` text extraction.
- Hardened relation & provenance precision (`evidence.py`, `presets/lexicon.json`): expanded generic prose anchor protection in `PR2` (retaining grounded outcome nodes as `weak` while still strictly dropping fabricated IDs/numbers/units); scoped `JD3` passive-voice detection per individual cited sentence and clause window (eliminating cross-sentence false positives); scoped `JD5` hedge checks to a 75-character trigger-verb window and removed ambiguous `"could "` hard-fails.
- Upgraded publication layout & edit fidelity (`layout.py`, `export.py`, `report.py`): redirected cross-column top-entry edges on grouped nodes to side entry so edges never cross group header text (`P5`); rounded edge-segment sort keys to `1e-3 pt` to eliminate floating-point tie-flips during locked-layout v1 -> v2 edits (`VE1`/`VE2`); formatted loss-of-function perturbation edge labels clearly (`inhibits (LOF)` / `promotes (LOF)`) instead of printing inverted raw verbs on `-|` bars; normalized `before_after.png` left/right panels to identical display scale across mismatched DPIs; added a concise machine-measured Verification Matrix to `REPORT.md`.
- Streamlined live agent workflow (`SKILL.md`, `fig.py`, `patch.py`, `ledger.py`): auto-runs `DT5` data propagation (`versions/v2_data_update.svg` + `before_after.png`) inside `fig.py build`, adds CSS shorthand & hyphenated aliases to `patch.py`, accepts compact `at=r1-r2,c1-c2` and `@(id1, id2)` syntax in `ledger.py`, syncs `REPORT.md` inside `fig.py check` with `READY_TO_FINISH`, and keeps agent turns in a healthy ~8-18 request range.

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

# Changelog

## 0.3.0 (2026-12-05)

- **Judge-First Lossless Provenance & `REPORT.md` Upgrade (`contract.py`, `report.py`, `fig.py`)**: Reordered `result.json` `<= 32 KB` compaction to apply lossless deduplication first (hoisting `source_excerpts` up to 260 chars, `source_files`, modal `export_check_summary`, and compact inline `data_marks` while preserving all 6 `compliance_checks` keys, `locator` fields, and `content_map.json` reload in `cmd_check`), expanded `REPORT.md` quote snippets to 260 chars, and added Section 2 Source-to-Element Traceability plus Section 4 Deliverable Compliance & Failure Modes Checked roll-ups.
- **Zero-Thrash Guardrails & Live-Trace Efficiency (`evidence.py`, `layout.py`, `svgout.py`, `measure.py`, `ledger.py`, `patch.py`, `data.py`, `ingest.py`, `fig.py`)**: Expanded `JD1` doubled-consonant/morphological stems + inline `@unit_id` snippets + fixed `JD2` `; ` splitting + unclipped `[:8]` `JD`/`PR` fails; auto-compensated wide-figure `LY7` group border strokes; exempted dense chart tick-tick pairs from `VE5` hard-fail + expanded `_CP1_STOP`; added offending element IDs to `LY1`/`LY2`/`LY3`/`LY5`/`LY9`; fixed node/group `edit relabel`, optional positional `edge <id>`, `patch.txt` `#id`/`from`/`to` aliases, `PATCH_ERRORS` & multi-item `CP5` stdout, `DT5` valid-keys-first errors, `fig.py find` `@unit_id` ±1 / `--kind` / 2-word split, and CSV `err=` + 16-ID SVG `brief.md` snippets.
- **Real-World SVG, Input & Linux Hardening (`svgin.py`, `patch.py`, `export.py`, `data.py`, `ingest.py`, `fig.py`, `docs/EVIDENCE.md`, `README.md`)**: Parsed CSS `#id`/tag rules with proper inline override & `CP5` specificity; fixed `_shift_xy_in_fragment` implicit/multi-coord `move`; stripped `<!DOCTYPE ...>` subsets and filtered hidden/`<defs>` `<text>` in Chromium DOM audits; added full CJK panel/caption font fallback & `xlabel` clamp; hardened CSV banners/quoted-comma `;`/`% ± %`/`Mean ± SD`, XLSX vertical `<mergeCells>` & missing-sheet errors, `fig_re` isolation from `task.md`, CJK bigram retrieval, and unit-suffixed workorder fields; added local ablation & scope boundary matrix to `docs/EVIDENCE.md`.

## 0.2.13 (2026-12-05)

- **Multi-Cell & Paired-Error Data Updates (`data.py`, `fig.py`, `patch.py`, `report.py`)**: Extended `parse_edit_request_clauses`, `resolve_data_edit_request`, `run_propagation_proof`, and `verify_workorder_edits_on_svg` to handle paired `±`/`+/-` value+SD updates, `"and SD from X to Y"` continuation clauses, multi-row text/dict `edits: [...]` requests, and multi-cell error-bar readback while keeping ambiguous single-value requests rejected and reporting accurate `elements_changed`.
- **Zero-Shift 2-Column PDF & Chemical Subscript Joining (`ingest.py`)**: Replaced raw `page.get_text("text")` with span-geometry PyMuPDF extraction joining lowered smaller-font subscript spans (`CO2`, `H2O`, `NH3`) without merging same-size axis ticks, plus triggered spanning-zone left-to-right column reordering only on genuinely row-interleaved 2-column pages (preserving native block order and sentence IDs on well-ordered PDFs).
- **JSON-Schema Coercion, Lossless 60-Row `content_map`, `VE6` & `calc` Ops (`contract.py`, `export.py`, `fig.py`, `report.py`, `ledger.py`, `data.py`, `SKILL.md`)**: Coerced `result.json` fields to declared JSON-Schema types (`CT1` type-checked; `CT2`/`CT3` handle string/list/dict paths); hoisted modal `export_check` into `export_check_summary` before row slicing so 60-row `content_map` + full 6-key `compliance_checks` fit losslessly inside 32 KB; added fused single-launch Chromium `getScreenCTM()` arrow-port landing audit (`VE6`, differential on `patch`, strictly `pass`/`warn`); added `pct_decrease` and `pct_points`/`pp` ops to `calc` (`DT6`) and documented nested `group [in=<gid>]` in `SKILL.md`.

## 0.2.12 (2026-12-05)

- **Verified-First Pacing, Crop/Caption Rescue & Patch Hardening (`SKILL.md`, `ingest.py`, `patch.py`)**: Replaced req-8 rushing with verified-first `<= request 14` pacing and Step 1 full-page + crop vision inspection; re-attached standalone EN/CN/plural/subpanel period-delimited caption headers in `split_sentences`; added prose/header-aware `<= 60 pt` multi-panel crop merging, poster DPI caps, dual `page_png` + `crop_png` brief links, and `brief.md` evidence floor; quoted/XML-escaped `patch.txt` style values, derived `rebar` baselines from `<rect>` geometry, supported SVG default `x/y=0` with tightened baseline detachment, `&quot;` CSS safety, and small/leaf `move reattach=true`.

## 0.2.11 (2026-12-05)

- **Provided-SVG Non-Text DOM & Multi-PDF Tight Crops (`svgin.py`, `patch.py`, `ingest.py`, `fig.py`, `export.py`, `contract.py`, `SKILL.md`)**: Extracted CSS-precedence `parse_svg_css_classes`/`_eff_prop` into `svgin.py`, inventoried `<marker>`/connectors/named `<g>`/shapes as searchable `S:#id` units and compact `brief.md` summaries, stubbed all patch ops in `patch.txt`, added rotation-aware multi-PDF 200 DPI tight crops (`*_crop.png`) and full `task.md` grounding, hardened `rebar`/`swap-marker`/`.tif` mirroring, and kept `SKILL.md` strictly on verified ledger/patch workflows.

## 0.2.10 (2026-12-05)

- **SVG Patch Depth, Live Presets & Same-Source TIFF/EPS (`patch.py`, `__init__.py`, `export.py`, `fig.py`)**: Added byte-preserving `swap-marker`, proportional `<rect>` `rebar`, cubic Bezier `C`/`S` tangent shifting on `move reattach=true`, live `presets/{palettes,grammar}.json` hydration, uppercase panel labels from `presets/journals.json`, and same-source Pillow TIFF & `pdftops`/`gs` EPS derivation.

## 0.2.7 – 0.2.9 (2026-12-05)

- Fixed negative error bars & all-negative axes, `scale=log` floor, cross-file edge dedup, `patch.py` kerning `<tspan>`/CSS comments/`<g>` style/`move reattach=true`, full 6-key `compliance_checks` preservation + dict `stages` + 4 inline `brief.md` snippets (`D62`), 4-stratum evidence interleaving, `CT2` path preservation, `1E-4 == 0.0001` float keys, `templates/chart.ledger.txt`, `neutral_relation` lexicon, offline Playwright, and tilted-tick `VE5`.

## 0.2.5 – 0.2.6 (2026-12-05)

- Added differential local-bbox `VE5` squish checks, Chromium `Type3` PDF embedding recognition, TrueType CJK font priority, PyMuPDF `subset_fonts()`, adaptive scientific `_format_num`, asymmetric tight-gap stubs, `source_excerpts` deduplication, inorganic stoichiometry typesetting, and CJK anti-widow wrapping.
- Fixed Linux self-check fallback isolation, matplotlib catalyst `KeyError`, PyMuPDF gradient flattening, angled `-28 deg` tick `VE5` overlap, unescaped `\n` labels, case-sensitive `sh`/`si` perturbation detection, multi-decade log `DT4`/`DT5` readback, multi-`<tspan>` patching, pretty multi-line `result.json`, `WO1` hashing, and horizontal width compaction.

## 0.2.0 – 0.2.4 (2026-12-04)

- Stripped stale `textLength`/`lengthAdjust` on edited SVG `<text>`/`<tspan>`, compressed sparse 2D panel row bands, preserved locked Panel `a` in `v2_data_update`, added amino-acid residue guards (`K63`/`K158`), fused single-session Chromium export + `VE5` DOM auditing, and introduced `figkit/icons.py` (24 pure-SVG icons, sculpted lipid bilayers, nuclear-pore envelopes, catalytic lattice slabs, exact non-rectangular perimeter anchoring, smooth Bezier routing, log minor ticks, and open-canvas publication chart styling).

## 0.1.5 – 0.1.9 (2026-12-03 – 2026-12-04)

- Added multi-row grouped Excel header parsing, 2D multi-panel grids, `hbar`/`scatter`/`heatmap`/`box`/`scale=log` charts, semantic node shapes & PTM badges, `DT7`/`JD6`/`JD7`/`NT1`/`WO1` checks, universal Arial typography, property-only `required_edits`, raw-byte LF/CRLF SVG preservation (`VE1`), live disk `RL3`–`RL7` SVG read-back, exact row-key & paired error-column verification (`DT4`/`DT5`), per-item `CP5` SVG audit, and embedded Core Verification Standard in `SKILL.md`.

## 0.1.0 – 0.1.4 (2026-12-03)

- Initial deterministic pipeline (`scan`, `find`, `build`, `patch`, `check`, `selftest`), evidence-grounded ledger grammar, grid auto-layout, multi-route export (`Chromium`/`PyMuPDF`/`matplotlib`/stdlib), byte-preserving SVG patcher, `PR5` condition-value co-occurrence, `SC1` scale honesty, and `LG1`/`CP1`–`CP6`/`RL6`/`LY6`–`LY10` strict compliance checks.

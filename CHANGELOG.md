# Changelog

## 0.2.5 (2026-12-05)

- **Cross-Platform Export, Self-Check & Fallback Reliability (`selfcheck.py`, `export.py`, `ingest.py`)**:
  - Disabled `chromium_cli` and `svg_tools` alongside `chromium`/`pymupdf`/`matplotlib` inside in-run self-check Defect #10 (`font_not_embedded`), eliminating false `19/20` check failures on Linux hosts with `cairosvg`/`rsvg-convert`.
  - Fixed `KeyError: 'bg'` in `_export_matplotlib` catalyst-group rendering (`cpal.get("base")`), expanded PyMuPDF gradient flattening to cover inline CSS `style="fill:url(#...)"` and `xlink:href` inheritance chains, passed `dpi=72` to `cairosvg.svg2pdf` and `-w`/`-h` to `rsvg-convert` with physical width validation in `_validate_pdf`.
  - Exempted angled rotated axis ticks (`-28 deg`) from `VE5` axis-aligned DOM overlap false positives, subtracted pre-existing author overlaps from differential patch `VE5`, broadened Playwright failure memoization, composited transparent PNGs over white in `make_before_after_png`, wrote failed `before_after` retries to a temp file so crisp Attempt-1 previews are never overwritten, and gated standalone `tesseract` OCR strictly to raster-only / `raster_rebuild` cases.
- **Evidence, Ledger, Data-Panel & Surgical-Patch Precision (`ledger.py`, `evidence.py`, `data.py`, `patch.py`, `layout.py`, `contract.py`, `report.py`, `fig.py`)**:
  - Unescaped `\n` / `\t` inside quoted ledger strings and added explicit newline handling in `wrap_node_label`/`wrap_plain_text` so labels never print literal `\n` or break `PR2`/`RL6`.
  - Switched `sh<Gene>`/`si<Gene>` RNAi perturbation detection to case-sensitive matching on raw text (with expanded stopword guards for lowercase inputs), preventing false `JD2`/`JD6` failures on `SILAC`, `SIRT1`, `SHP2`, `significantly`, `showed`, and similar tokens; added Chinese post-nominal perturbation targets, hyphenated `-deficient` stems, multi-gene lists, and biological guards in `NT1`.
  - Fixed multi-decade logarithmic panel readback (`_f_num` lossless `data-y-min`/`data-y-max`, scale-aware relative `DT4`/`DT5` tolerances, scientific-notation `[eE][+-]?\d+` data-edit regex, non-zeroing `< 2e-5` log auto-mutation, `<mergeCells>` support in Excel multi-row parser, numeric-column & group-letter `DT4` Jaccard pairing, and punctuation-bounded `keep_keys` windows).
  - Fixed `patch.py` inline sub/superscript `dy` detection, contiguous `<tspan>` text matching, first-property child `<tspan>` CSS updates, leading-whitespace `style="..."`, CSS last-wins reads, `url(#...)` paint inference, same-ID slot matching, `inkpad:text` synchronization, and unified `mode="raster_rebuild"`.
  - Restored pretty multi-line `indent=2` `result.json` (`<= 32 KB`) by offloading excess `data_mark`/`error_bar` rows and `selfcheck.results` to their full files in `output/`, merged `ed.sources` in `apply_ledger_edits` (`v2` check parity), added width-aware horizontal compaction (`_h_compact_level`) preventing `< 6 pt` font shrinkage, prevented CJK vertical pill rotation, removed orphan `legend-dot` entries, and fixed `WO1` (`workorder_sha256`), `verify_derived_values` arg order, `EditSummary` `after_value`, word-boundary `before_after` contract matching, and `REPORT.md` edit listing / `re.sub` safety.
- **Documentation & Workflow Alignment (`SKILL.md`, `docs/GRAMMAR.md`, `CHANGELOG.md`)**:
  - Restored post-check visual defect-fix guidance with generic vision-tool wording in `SKILL.md` Step 5 and cleaned internal/non-generic tokens from docs.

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

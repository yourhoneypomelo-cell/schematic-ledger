# Changelog

## 0.3.3 (2026-12-06)

- **Surgical SVG Group/Path Editing, Caption Retention & CSS Entity Safety (`patch.py`, `ingest.py`, `svgin.py`, `measure.py`, `fig.py`)**: Built directly on the stable `0.2.11` core engine, `contract.py` schema (preserving full `sources`, `target_source`, per-row `export_check`, and 6-key `compliance_checks`), and English documentation. Added linear comment/CDATA/quote-aware XML scanning for byte-preserving `set` unwrap on single-text `<g>` wrappers (e.g. grouped plot `text_N` and tooltip-bearing `<g><title>...<text>...</text></g>`) aligned with DOM-first `svgin.py` `text_descendants` counting and non-rendered container skipping (`defs`, `clipPath`, `mask`, `pattern`, `marker`, `symbol`, `foreignObject`, `title`, `desc`, `style`, `script`); added rectangular `<path>` and single-bar `<g>` (`patch_N`) proportional `rebar` resizing with `allow_degenerate=True` zero-height `CP5` read-back, child `data-value` verification, and ancestor XML/CSS `transform` refusal; added explicit `allow_zero_ids` `ED2` guard scoped strictly to patching pre-existing zero-ID valid originals (generated and audit SVGs still hard-fail `ED2` on zero IDs); re-attached standalone English/Chinese/decimal/subpanel caption headers (`Figure N.`, `Fig. 1. a.`, `Supp. Fig. 1.`, `图 1。`) in `split_sentences` with zero sentence-ID drift or body-prose range false positives; and added XML-entity/quote-safe CSS declaration splitting (`&quot;`, `&apos;`, numeric entities, trailing semicolons, `font-family` shorthand) and quoted `patch.txt` style stubs.

## 0.2.11 (2026-12-05)

- **Provided-SVG Non-Text DOM & Multi-PDF Tight Crops (`svgin.py`, `patch.py`, `ingest.py`, `fig.py`, `export.py`, `contract.py`, `SKILL.md`)**: Extracted CSS-precedence `parse_svg_css_classes`/`_eff_prop` into `svgin.py`, inventoried `<marker>`/connectors/named `<g>`/shapes as searchable `S:#id` units and compact `brief.md` summaries, stubbed all patch ops in `patch.txt`, added rotation-aware multi-PDF 200 DPI tight crops (`*_crop.png`) and full `task.md` grounding, hardened `rebar`/`swap-marker`/`.tif` mirroring, and kept `SKILL.md` strictly on verified ledger/patch workflows.

## 0.2.10 (2026-12-05)

- **SVG Patch Depth, Live Presets & Same-Source TIFF/EPS (`patch.py`, `__init__.py`, `export.py`, `fig.py`)**: Added byte-preserving `swap-marker`, proportional `<rect>` `rebar`, cubic Bezier `C`/`S` tangent shifting on `move reattach=true`, live `presets/{palettes,grammar}.json` hydration, uppercase panel labels from `presets/journals.json`, and same-source Pillow TIFF & `pdftops`/`gs` EPS derivation.

## 0.2.7 – 0.2.9 (2026-12-05)

- Fixed negative error bars & all-negative axes, `scale=log` floor, cross-file edge dedup, `patch.py` kerning `<tspan>`/CSS comments/`<g>` style/`move reattach=true`, full 6-key `compliance_checks` preservation + dict `stages` + 4 inline `brief.md` snippets, 4-stratum evidence interleaving, `CT2` path preservation, `1E-4 == 0.0001` float keys, `templates/chart.ledger.txt`, `neutral_relation` lexicon, offline Playwright, and tilted-tick `VE5`.

## 0.2.5 – 0.2.6 (2026-12-05)

- Added differential local-bbox `VE5` squish checks, Chromium `Type3` PDF embedding recognition, TrueType CJK font priority, PyMuPDF `subset_fonts()`, adaptive scientific `_format_num`, asymmetric tight-gap stubs, `source_excerpts` deduplication, inorganic stoichiometry typesetting, and CJK anti-widow wrapping.
- Fixed Linux self-check fallback isolation, matplotlib catalyst `KeyError`, PyMuPDF gradient flattening, angled `-28 deg` tick `VE5` overlap, unescaped `\n` labels, case-sensitive `sh`/`si` perturbation detection, multi-decade log `DT4`/`DT5` readback, multi-`<tspan>` patching, pretty multi-line `result.json`, `WO1` hashing, and horizontal width compaction.

## 0.2.0 – 0.2.4 (2026-12-04)

- Stripped stale `textLength`/`lengthAdjust` on edited SVG `<text>`/`<tspan>`, compressed sparse 2D panel row bands, preserved locked Panel `a` in `v2_data_update`, added amino-acid residue guards (`K63`/`K158`), fused single-session Chromium export + `VE5` DOM auditing, and introduced `figkit/icons.py` (24 pure-SVG icons, sculpted lipid bilayers, nuclear-pore envelopes, catalytic lattice slabs, exact non-rectangular perimeter anchoring, smooth Bezier routing, log minor ticks, and open-canvas publication chart styling).

## 0.1.5 – 0.1.9 (2026-12-03 – 2026-12-04)

- Added multi-row grouped Excel header parsing, 2D multi-panel grids, `hbar`/`scatter`/`heatmap`/`box`/`scale=log` charts, semantic node shapes & PTM badges, `DT7`/`JD6`/`JD7`/`NT1`/`WO1` checks, universal Arial typography, property-only `required_edits`, raw-byte LF/CRLF SVG preservation (`VE1`), live disk `RL3`–`RL7` SVG read-back, exact row-key & paired error-column verification (`DT4`/`DT5`), per-item `CP5` SVG audit, and embedded Core Verification Standard in `SKILL.md`.

## 0.1.0 – 0.1.4 (2026-12-03)

- Initial deterministic pipeline (`scan`, `find`, `build`, `patch`, `check`, `selftest`), evidence-grounded ledger grammar, grid auto-layout, multi-route export (`Chromium`/`PyMuPDF`/`matplotlib`/stdlib), byte-preserving SVG patcher, `PR5` condition-value co-occurrence, `SC1` scale honesty, and `LG1`/`CP1`–`CP6`/`RL6`/`LY6`–`LY10` strict compliance checks.

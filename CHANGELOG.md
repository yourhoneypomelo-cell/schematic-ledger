# Changelog

## 1.0.5 - Proportional Narrow Chemical Scripts & 600 s Post-READY Stop Guard

- **Proportional Chemical Sub/Superscript Scaling (`svgkit.py`)**: Replaced hardcoded `sub_fs = max(4.8, font_size * 0.72)` in `render_sci_tspans()` with strictly proportional `round(max(2.2, font_size * 0.72), 2)` so narrow single-column (`3.5-6.6 pt`) chemical sub/superscripts (`¹³CO₂`, `Bi³⁺/Cs⁺`, `HCO₃⁻`) stay `0.72x` smaller than their base text with zero diff on standard `>= 6.7 pt` figures.
- **600 s 1st-`READY` `HARD STOP` & Post-`READY` Overwrite Guard (`fig.py`, `SKILL.md`)**: Lowered 1st-`READY` `HARD STOP` from `720 s` to `600 s` and explicitly prohibited manually regenerating `before_after.png` via `rsvg-convert` or Playwright after `fig.py verify` passes.

## 1.0.4 - Narrow-Box Subtitle Scaling, Proportional Overflow Audit & Top-Aligned Diff Fix

- **Proportional Node Subtitle & Auto-Fit (`svgkit.py`)**: Replaced hardcoded `sub_fs = max(6.4, font_size - 1.3)` with proportional `min(fs_eff * 0.86, max(6.4, fs_eff - 1.3))` plus gentle auto-shrink when wrapped text exceeds box height `h - 1.5`, and compact pill padding for narrow `< 28 pt` boxes (100% byte-identical on standard boxes).
- **Proportional Box-Overflow Audit (`dom_audit.py`)**: Scaled Chromium `LY1` node-overflow threshold to `min(4.5, max(1.8, nb_h * 0.12))` for `>= 12 pt` nodes so narrow `18 pt` boxes catch `>= 2.2 pt` text overflow.
- **Top-Aligned Height-Padded Diff (`export.py`)**: Updated `make_difference_png` to scale both images proportionally to common width and top-align pad the shorter canvas with white instead of stretching vertically when `v2` auto-expands taller than `v1`.

## 1.0.3 - Caption Auto-Expand, Multi-Line/Cross-Group DOM Audit & Anti-Preview-Loop Patch

- **Caption Auto-Expand Height (`svgkit.py`)**: Computed lowest bottom coordinate across all Canvas primitives, embedded panels, and raw SVG shapes in `to_svg()`, automatically expanding `self.h` / `self.height_mm` whenever multi-line `fig-caption` would collide with diagram content (`>= 10 pt` clearance).
- **Multi-Line & Cross-Group Overlap Detection (`dom_audit.py`)**: Fixed line 201 vertical-stack exemption so tall multi-line captions and overlapping same-group `<text>` elements are never skipped, and stopped exempting `fig-caption` and foreign `label-group-*` titles from `border_hits` checks.
- **Anti-Preview-Loop & 1st-Inspect Protection (`SKILL.md`, `fig.py`)**: Explicitly prohibited rendering per-panel `/app/work/*.png` previews before `fig.py verify`, and raised 1st-`READY` `HARD STOP` threshold from `540 s` to `720 s` (keeping 2nd+ `READY` always `HARD STOP`) to preserve 1 visual inspection pass when `>= 180 s` remain.

## 1.0.2 - Stop-Rule, Ion-Hyphen Typography, Stale-v2 Sync & Deliverable Mirror Hotfix

- **Stop-Rule & Time Discipline**: Added `work/.ready_count` tracking and `HARD STOP` signaling on the 2nd `READY_TO_FINISH` / `READY_PARTIAL` or `elapsed >= 540 s` in `fig.py` (reset on `scan`), and tightened `SKILL.md` to require first `fig.py verify` before Step 20 / 360 s with at most 1 visual polish pass.
- **Ion-Hyphen & Mixed-Unicode Chemical Typography**: Guarded `+-` -> `±` in `svgkit.py` so ion hyphens (`Ca2+-permeable`, `H+-ATPase`, `NAD+-dependent`) render as real superscript charges followed by hyphens instead of `±`, and normalized mixed-Unicode `1³CO₂` -> `¹³CO₂` and `•O²⁻` -> `•O₂⁻`.
- **Stale `v2_data_update.svg` Sync Guard**: Updated `verify.py` (`DT2` + `copy2` mtime preservation) to auto-refresh via `FIG_V2=1` or flag stale `versions/v2_data_update.svg` older than `figure.svg` by `> 2.0 s`.
- **Root `before_after.png` Mirror**: Extended `contract.py` to discover `required_outputs`/`outputs`/`expected_files` and mirror generated `versions/before_after.png` to `<out>/before_after.png` whenever requested at output root.

## 1.0.1 - Heterogeneous Real-Input Hardening & Verification Polish

- **Heterogeneous Contracts & Formats**: Expanded workorder/spec discovery (`brief/drawing_spec.json`, `spec.json`), JSON-Schema `export_artifact` coercion, status synonyms, `changes.md` mirror, `allow_nan=False`, workorder aliases, and `EPS`/`TIFF` `EX1` validation.
- **Real-Tool SVG Patching (Illustrator & Matplotlib)**: Added ID-less selectors (`text:"exact"`, `match="matrix(...)"`, `path:/i/j`), CRLF/LF & `v1_original.svg` preservation, `rotate(-0)`/`matrix(...)` move pivots, composite `ED1` verification, and targeted `url(#id)` hashing.
- **Charting, Tables & Typography**: Fixed `NaN` gap breaks & negative error-bar rejection; added `x_scale="log"`, `invert_y`, `right_y_cols`, `open_markers`, `plot_bar` log-Y, multi-row Excel parent headers, PyMuPDF `find_tables()`, stale-`v1` drift checks, LCA DOM nesting, `57 mm` scaling, and expanded chemical/isotope/radical/hydrate typography.
- **Runtime Evidence & UX**: Default fast in-run `SC1` selfcheck, top-level `uncertainty`/`change_records`/`human_confirmation`/`build_history`/`rework_record`, `input_sha256`/`preview_sha256`, `groups`/`calcs` in `content_map`, `page`/`locator` in `sources` within 32 KB `result.json`, system Chromium fallback, `fonts.ready`, cumulative `[elapsed Xs/900s]`, `fig.py compare`, and `< 4 KB` `docs/API_CARD.md`.

## 1.0.0 - Decoupled Hybrid Architecture

- **Author-Free, Verify-Hard Refactor**: Replaced the closed box-grid compiler with composable free-coordinate illustration (`figkit/svgkit.py`), native editable-vector Matplotlib charting (`figkit/plotkit.py`, `svg.fonttype='none'`, automatic `v2_data_update.svg`), multi-block `tableio.py`, universal 16-check `verify.py` (`0 not_run`, `<= 32 KB` `result.json`), SVG-driven 3-route+stdlib `export.py`, and emergency `fallback_grid.py`.
- **Precision & Stability**: Fixed `ingest.py` query tokenization (`64 -> 320`) & CN `"可编辑"` guard, `dom_audit.py` numeric clip delta & 0-node fallback, `verify.py` CN passive/agent guard & `Decimal` `ROUND_HALF_UP`, `patch.py` opt-in `sync-color`/`reattach` & `fit=shrink`, `contract.py` multi-deliverable mirroring, and Arial-first `journals.json`.

## 0.1.x - 0.8.x - Foundational Series

- Established evidence-unit ingestion, bilingual scientific judgement checks, multi-block `.xlsx` parsing, exact perimeter anchoring, byte-preserving SVG patching with C14N protected-ID auditing, Chromium DOM auditing, and multi-route export with fallbacks.

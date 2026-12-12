# Usage Guide

## CLI Commands (`fig.py`)

All commands accept `--input DIR`, `--work DIR`, `--out DIR` (defaulting to `FIG_INPUT=/input`, `FIG_WORK=/app/work`, `FIG_OUT=/app/output`).

1. **`fig.py scan`**:
   Scans `/input` (PDFs, DOCX, TXT/MD, CSV/TSV/XLSX/JSON, SVGs, `case.json`, `task.md`, `figure-workorder.json`), writes `/app/work/evidence_units.json`, `brief.md`, `brief_full.md`, `source_pages/`, `svg_inventory.json`, and a pre-wired `/app/work/draw_figure.py` (or `patch.txt`) starter.
2. **`fig.py find QUERY [--top 12]`**:
   Searches `/app/work/evidence_units.json` by bilingual keywords and prints ranked `[ID]` snippets.
3. **`fig.py verify [SVG] [--claims PATH] [--manifest PATH] [--script PATH] [--no-export] [--dpi N] [--width-mm W]`**:
   Exports PNG/PDF (and requested TIFF/EPS), runs single-pass Chromium `getScreenCTM()` DOM auditing (or XML fallback), executes all 16 scientific/data/SVG/export checks, re-runs `--script` with `FIG_DATA_OVERRIDE` when a numeric data edit is requested (`versions/v2_data_update.svg` + `before_after.png` + `difference.png`), and writes `result.json`, `content_map.json`, and `REPORT.md`.
4. **`fig.py patch [PATCH_FILE] [--svg ORIGINAL_SVG] [--no-export]`**:
   Applies byte-preserving edits from `/app/work/patch.txt` to a provided SVG, writes `/app/output/figure.svg` and `edit_record.json`, generates `versions/before_after.png` + `difference.png`, and runs full verification (`ED1` C14N + per-item completeness + `LY1` differential DOM audit).
5. **`fig.py build [LEDGER_FILE] [--no-export]`**:
   Emergency/compatibility builder converting a concise `ledger.txt` through `figkit/fallback_grid.py` into `svgkit.Canvas` (+ optional `plotkit` panels) and immediately verifying via `verify.py`.
6. **`fig.py check [--svg PATH] [--script PATH]`**:
   Re-verifies `/app/output/figure.svg` on disk cleanly (auto-detecting `patch` vs `verify` mode from `edit_record.json`).
7. **`fig.py selftest [--test-export] [--disable-route ROUTE]`**:
   Runs the 15-defect verification self-check + clean positive control (and optional export fallback probe).

## Authoring From Scratch (`/app/work/draw_figure.py`)

Use `figkit.svgkit.Canvas` for bespoke schematics/mechanisms/structures/workflows and `figkit.plotkit` for publication Matplotlib charts:
- Import `Canvas` from `figkit.svgkit`; set `width_mm` and `height_mm` matching `journal` preset (`nature`, `science`, `cell`, `acs`).
- Compose compartments (`style="compartment"|"bilayer"|"nucleus"|"slab"`), domain primitives (`lattice_slab`, `nanoparticle`, `molecule`, `membrane_bilayer`, `dna_promoter`, `callout_card`, `add_raw`), nodes (`shape="rect"|"pill"|"ellipse"|"hexagon"|"diamond"`), and perimeter-anchored `arrow(...)` connectors with `sources="A:p1.s1"`.
- For data panels, load tables via `load_plot_table(...)` (auto-applies `FIG_DATA_OVERRIDE`), render editable vector SVGs via `plot_bar`, `plot_lines`, `plot_box_swarm` (or raw `matplotlib` axes + `save_chart_svg`), register via `append_plot_manifest(work_dir, mf)`, and embed via `cv.embed_svg(...)` (auto-namespaces XML IDs).
- Call `cv.legend(x, y)` and `cv.save("/app/output/figure.svg")` (which also writes `figure.claims.json`).

## Patching Provided SVGs (`/app/work/patch.txt`)

- Protect untouched elements first: `protect id1 id2`
- Replace text safely in tight boxes: `set id1 old="Old" new="Longer Label" fit=shrink @A:p1.s1,W:/required_edits`
- Restyle inline or CSS classes: `style id1 fill=#DCECF7 stroke=#1E5582 @W:/required_edits`, `style-rule .cls fill=#B91C1C @W:/required_edits`
- Move/swap markers with explicit opt-in side effects only: `move id1 dx=10 dy=0 reattach=true`, `swap-marker e1 from=#a to=#b sync-color=true`, `rebar bar1 ticks="0:0,100:100" value=78.5`.

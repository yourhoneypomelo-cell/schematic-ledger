# Usage Guide

## Directory & Environment Conventions

All commands default to the standard sandbox paths and can be overridden with environment variables for local execution:

| Variable | Default Path | Purpose |
| --- | --- | --- |
| `FIG_INPUT` | `/input` | Read-only case materials (`case.json`, `task.md`, work order, PDFs, tables, SVGs) |
| `FIG_WORK` | `/app/work` | Intermediate workspace (`brief.md`, `evidence_units.json`, `ledger.txt`, `patch.txt`, `tools.json`, `build_history.json`) |
| `FIG_OUT` | `/app/output` | Final deliverables (`figure.svg`, `figure.png`, `figure.pdf`, `versions/`, `content_map.json`, `compliance_report.json`, `edit_record.json`, `REPORT.md`, `result.json`) |
| `FIG_DISABLE_ROUTES` | *(unset)* | Optional comma-separated export routes to disable during degradation tests (`chromium,pymupdf,matplotlib,fallback`) |

## Command Reference

### 1. `fig.py scan`
Inventories `/input`, reads `case.json` in list, mapping, schema, or absent shapes, slices every document/table (`.csv`, `.tsv`, `.xlsx`, tabular `.json`)/work-order/SVG into stable evidence units, auto-detects workflow mode (`provided_svg_patch`, `raster_rebuild`, `schematic_plus_data`, `locked_edit_v2`, `schematic_generate`), ranks target-figure units and table chart hints into `/app/work/brief.md`, probes installed tools and fonts into `/app/work/tools.json`, writes starter `/app/work/ledger.txt` (and `svg_inventory.json` + `patch.txt` when an editable SVG is supplied), records `.scan_start_ts`, and writes a valid partial `/app/output/result.json`. Prints <= 80 lines ending with `Elapsed:` and `Next:`.

### 2. `fig.py find TERM1 [TERM2 ...] [--limit N]`
Ranked search across `/app/work/evidence_units.json` when an entity, condition, or numerical value does not appear in the top ranked units of `brief.md`. Prints <= 40 lines ending with `Elapsed:` and `Next:`.

### 3. `fig.py build [--ledger PATH ...] [--dpi 300] [--no-export]`
Reads all `/app/work/ledger*.txt` files in sorted name order (or explicit `--ledger` paths), executes syntax (`LG1`), provenance (`PR1`-`PR5`), derived-value arithmetic (`DT6`: `diff`/`ratio`/`fold`/`pct_change`/`pct_decrease`/`pp`), and judgement (`JD1`-`JD6`, `RL1`-`RL2`, `RL6`) checks, omits ungrounded lines (`RL6=fail`), lays out the schematic & 2D multi-panel grid (plus locked-layout v1 -> v2 on `edit` lines), binds data tables (`DT1`-`DT5` across `bar`/`hbar`/`line`/`scatter`/`box`/`stacked_bar`, `scale=log`, `hline`/`vline`, `sig`, and explicit `map=fill` legends), writes deterministic layered `figure.svg`, exports PNG/PDF (plus TIFF/EPS when requested) and mirrors custom `output_contract` filenames, performs DOM & geometric SVG read-back (`VE6`, `RL3`-`RL5`, `RL7`), measures PNG/PDF/SVG (`LY1`-`LY10`, `SC1`, `ED1`-`ED4`, `EX1`-`EX7`, `CP1`-`CP6`, `WO1`, `FN1`), updates `build_history.json`, and writes `content_map.json`, `compliance_report.json`, `REPORT.md`, and atomic `result.json`. Prints <= 40 lines including `FAILED_CHECKS`, `DATA_EDIT_PROOF`, grid map, metrics, elapsed seconds, and next action.

### 4. `fig.py svg FILE`
Inspects a provided third-party SVG (`FILE` absolute or relative to `FIG_INPUT`), lists live `<text>` IDs, coordinates, fills, groups, shapes, connectors, and whether the file is raster-only. Saves full inventory to `/app/work/svg_inventory.json`.

### 5. `fig.py patch [--svg PATH] [--patch PATH] [--dpi 300] [--no-export]`
Applies `/app/work/patch.txt` operations (`protect`, `set`, `style`, `style-rule`, `attr`, `move [reattach=true]` incl. Inkscape relative `m/l/h/v/c/s/q/t` paths, `swap-marker [stroke=..|sync-color=true]`, `rebar`, `add`, `add-box`, `add-arrow`, `remove`) byte-preservingly to the provided SVG, verifies syntax (`PA0`), `old=` text, protected IDs (`VE1`, rule-scoped `VE2b` `ET.canonicalize()`), and differential DOM geometry (`VE6`), caches unchanged `original_preview.png`, generates `before_after.png` and `difference.png`, exports PNG/PDF, maps every element to `#id` or source unit, and updates all audit records (`sources`, `uncertainty`, `edit_record.json`).

### 6. `fig.py package SVG [--claims ledger.txt] [--orig original.svg] [--script draw.py] [--dpi 300]`
Single-pass export, Chromium/XML DOM audit (`VE6`), claims/arithmetic audit (`PR1`-`PR5`, `JD1`-`JD6`, `DT6`), completeness (`CP1`-`CP6`), and contract packaging for specialized custom vector SVGs (e.g., heatmaps, dual-axis plots, or ElementTree edits when `patch.txt` refuses an operation). Automatically falls back to deterministic `fig.py build` if hard failures persist past 480 s.

### 7. `fig.py check`
Re-audits actual files on disk (SHA-256 `artifact_hashes` cache invalidation, live PNG/PDF physical width & selectable label coverage, SVG marks/error bars/legend, `edit_record.json` & `before_after.png` presence), verifies `/app/output/result.json` against `case.json` (`CT1`-`CT3`), executes the `< 10 s` 20-defect in-run self-check in a temporary directory, syncs `result.json`, `compliance_report.json`, `selfcheck_record.json`, and `REPORT.md` Verification Matrix, and prints `READY_TO_FINISH` (`complete`, `fail=0`) or `READY_PARTIAL` (`partial`, `fail=0` with declared `gap missing`). When an image-reading tool is available, visually inspect `/app/output/figure.png` (and `before_after.png` if present) before finalizing.

### 8. `fig.py selftest`
Runs the 20-defect self-check and deterministic rebuild of the bundled minimal example inside a temporary folder. Used for installation verification, not during case runs.

## Reviewer Audit Path (Under 3 Minutes)

1. Open `/app/output/result.json`: read the first 10 lines (`summary`), `status`, `compliance_checks`, `exceptions`, `build_history`, `rework_record`, and `selfcheck`.
2. Open `/app/output/REPORT.md` (<= 150 lines): verify the relation table with verbatim evidence snippets, traceable decisions, completeness table (`CP1`-`CP6`), Verification Matrix (`CT1`-`CT3`), and `human_confirmation` items.
3. Spot-check 3-5 element IDs in `/app/output/content_map.json`: confirm each ID matches `<g id="...">` in `figure.svg`, cites a valid `source_id`, and shows `pdf_text_found: true` and `png_ink_present: true`.
4. For any edit case, inspect `/app/output/edit_record.json` and `/app/output/before_after.png` alongside `versions/v1.svg` (or `versions/original.svg`).

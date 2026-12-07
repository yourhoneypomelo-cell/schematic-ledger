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
Inventories `/input`, reads `case.json` in list, mapping, schema, or absent shapes, slices every document/table (`.csv`, `.tsv`, `.xlsx`)/work-order/SVG into stable evidence units, auto-detects workflow mode (`provided_svg_patch`, `raster_rebuild`, `schematic_plus_data`, `locked_edit_v2`, `schematic_generate`), ranks target-figure units and table previews into `/app/work/brief.md`, probes installed tools and fonts into `/app/work/tools.json`, writes starter `/app/work/ledger.txt` (and `svg_inventory.json` + `patch.txt` when an editable SVG is supplied), records `.scan_start_ts`, and writes a valid partial `/app/output/result.json`. Prints <= 80 lines ending with `Elapsed:` and `Next:`.

### 2. `fig.py find TERM1 [TERM2 ...] [--limit N]`
Ranked search across `/app/work/evidence_units.json` when an entity, condition, or numerical value does not appear in the top ranked units of `brief.md`. Prints <= 40 lines ending with `Elapsed:` and `Next:`.

### 3. `fig.py build [--ledger PATH ...] [--dpi 300] [--no-export]`
Reads all `/app/work/ledger*.txt` files in sorted name order (or explicit `--ledger` paths), executes syntax (`LG1`), provenance (`PR1`-`PR5`), derived-value arithmetic (`DT6`: `diff`/`ratio`/`fold`/`pct_change`/`pct_decrease` with `a=new b=base`, `(b-a)/b*100`/`pp`), and judgement (`JD1`-`JD6`, `RL1`-`RL2`, `RL6`) checks, omits ungrounded lines (marking `RL6=fail` on any dropped element), lays out the schematic (plus locked-layout v1 -> v2 if `edit` lines exist), binds data tables (`DT1`-`DT5`, positive/negative bars & lines, and `map=fill` node colors), writes deterministic layered `figure.svg`, exports PNG/PDF (plus TIFF/EPS when requested) and mirrors any custom filenames named in `output_contract`, performs geometric SVG read-back (`RL3`-`RL5`, `RL7`), measures PNG/PDF/SVG (`LY1`-`LY10`, `SC1`, `ED1`-`ED4`, `EX1`-`EX7`, `CP1`-`CP6`, `FN1`), updates `build_history.json`, and writes `content_map.json`, `compliance_report.json`, `REPORT.md`, and atomic `result.json` (with crash-safe fallback on unexpected exceptions). Prints <= 40 lines including `FAILED_CHECKS`, a text grid map, metrics, elapsed seconds, and next action.

### 4. `fig.py svg FILE`
Inspects a provided third-party SVG (`FILE` absolute or relative to `FIG_INPUT`), lists live `<text>` IDs, coordinates, fills, groups, shapes, connectors, and whether the file is raster-only. Saves full inventory to `/app/work/svg_inventory.json`.

### 5. `fig.py patch [--svg PATH] [--patch PATH] [--dpi 300] [--no-export]`
Applies `/app/work/patch.txt` ops byte-preservingly to the provided SVG, verifies `old=` and protected subtrees via XML `c14n` SHA-256 (`VE2`/`VE2b`), preserves `versions/original.svg`, generates `before_after.png` + `difference.png`, exports PNG/PDF, and updates audit records.

### 6. `fig.py inspect [SVG] [--width-mm FLOAT]` & `fig.py refine [SVG] [--mode auto|build|patch] [--data-script PATH] [--reason TEXT]`
- `inspect`: offline Chromium DOM (`getScreenCTM()`/`getPointAtLength()`) or XML fallback geometry audit (`LY1`-`LY10`, ports in printed `pt`) saved to `/app/work/inspect_report.json`.
- `refine`: optional monotonic visual polish staged in `_refine_stage/` (after `build` `fail=0`, `<480 s`, max 2 tries). Runs full verification (`PR`/`JD`/`RL`/`SV1`/`LY1`-`LY10`/`DT1`-`DT6`/`VE1`-`VE4`/`VE2b`/`CP1`-`CP6`/`EX1`-`EX7`/`WO1`), locks data panels via `c14n` SHA-256 unless `--data-script` is given, renders `before_after.png` + `difference.png`, and auto-rolls back to `versions/v1_base.svg` on regression.

### 7. `fig.py check`
Re-audits files on disk (SHA-256 invalidation, live PNG/PDF width & ink, SVG marks/error bars/legend, live `LY1`-`LY10`/`SV1`/`VE2b` on refined SVGs, `Decimal` `DT6`, `edit_record.json` & `before_after.png`), verifies `result.json` (`CT1`-`CT3`), runs the `<10 s` 20-defect self-check, and prints the summary (<= 40 lines). Visually inspect `figure.png` (and `before_after.png`) when image tools are available.

### 8. `fig.py selftest`
Runs the 20-defect self-check and deterministic rebuild of the bundled minimal example inside a temporary folder. Used for installation verification, not during case runs.

## Reviewer Audit Path (Under 3 Minutes)

1. Open `/app/output/result.json`: read the first 10 lines (`summary`), `status`, `compliance_checks`, `exceptions`, `build_history`, `rework_record`, and `selfcheck`.
2. Open `/app/output/REPORT.md` (<= 150 lines): verify the relation table with verbatim evidence snippets, traceable decisions, completeness table (`CP1`-`CP4`), and `human_confirmation` items.
3. Spot-check 3-5 element IDs in `/app/output/content_map.json`: confirm each ID matches `<g id="...">` in `figure.svg`, cites a valid `source_id`, and shows `pdf_text_found: true` and `png_ink_present: true`.
4. For any edit case, inspect `/app/output/edit_record.json` and `/app/output/before_after.png` alongside `versions/v1.svg` (or `versions/original.svg`).

# Exceptions, Partial Status & Fallback Policy

## Honest Status Computation (`figkit/contract.py`)

`compute_status()` never reports `complete` when required facts are missing or verification checks fail:

| Condition | `result.json` Status | CLI Conclusion |
| --- | --- | --- |
| All 16 checks pass/warn (`fail=0`), deliverables present, 0 `missing_material` | `complete` | `READY_TO_FINISH` |
| `fail=0`, deliverables present, explicit `missing` gap declared | `partial` | `READY_PARTIAL` |
| Any check has `verdict="fail"` or required deliverable missing | `partial` | `FAILED_CHECKS=... FIX_AND_REVERIFY` |
| `scan` stage only (no figure built yet) | `partial` | `SCAN_OK` |
| No figure SVG produced | `failed` | Error exit `1` |

## Exception Classes (`result.json["exceptions"]`)

1. **`missing_material`**: Declared via `cv.add_gap("missing", about, note, sources)` (or `gap missing` in emergency `ledger.txt`). Triggers honest `partial` status rather than inventing data or dropping requirements silently.
2. **`undecidable`**: Declared via `cv.add_gap("conflict", ...)` or `cv.add_gap("undecidable", ...)` when two sources contradict each other or experimental details remain ambiguous.
3. **`run_failure`**: Automatically populated from any failing check (`PR1`-`SC1`), export route failure, or subprocess error in `v2_data_update` propagation.
4. **`notes`**: Non-blocking contract/environment notes (such as fallback export route usage or absent `case.json` defaulting to the 7-field schema).

## Raster-Original & Degraded-Environment Handling

- **Raster-only provided input**: When `/input` supplies only a raster image (`.png`/`.jpg`) for an edit request (and no editable `.svg`), `ingest.py` flags `raster_rebuild` mode (carefully avoiding false triggers on Chinese phrases like `"可编辑"`). The agent authors a clean editable SVG rebuild, declares the rebuild transparently in `caption` and `REPORT.md`, and suppresses misleading pixel-diff overlays.
- **Degraded export routes**: If Chromium is unavailable (`--disable-route chromium` or headless container without browser), `export.py` steps down automatically through Chromium CLI -> CairoSVG/`rsvg-convert` (`svg_tools`) -> PyMuPDF -> generic SVG Matplotlib -> pure-Python stdlib fallback, logging `degraded=true` and `EX1=warn` while still delivering valid PNG and PDF files.
- **Tight time budget (`> 540 s`)**: If bespoke scripting runs short on time, `fig.py build /app/work/ledger.txt` compiles a valid editable `svgkit` figure and runs the full 16-check verification pipeline in under 5 seconds.

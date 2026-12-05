# Exception Handling Matrix

Every exception encountered during `scan`, `build`, `patch`, or `check` is classified strictly into one of three categories in `result.json["exceptions"]` (`missing_material`, `undecidable`, `run_failure`), and status is computed honestly from observed verdicts without hiding failures.

## Exception Classification

| Class | Meaning | Effect on `status` |
| --- | --- | --- |
| `missing_material` | Required primary files are missing/unreadable, or a required element has no supporting evidence in `/input`. | `partial` (or `failed` if no figure can be produced) |
| `undecidable` | Primary statements conflict (`gap conflict`), or evidence is ambiguous and cannot support a definite directed relation. | Keeps conflict out of definite arrows; logged with all source IDs |
| `run_failure` | An export route, external converter, or tool failed or timed out during execution. | `partial` if any requested format is missing |

## Operational Exception Matrix

| Scenario | Detection Mechanism | Automated Action | Recorded Where |
| --- | --- | --- | --- |
| **1. Source missing or unreadable** (empty `/input` or scanned PDF with zero text layer) | `fig.py scan` (`extract_pdf_units` yields 0 text units) | Attempts OCR via `tesseract` if installed; otherwise records unread page/file, draws only claims grounded in other sources, and asks for `gap missing` lines. | `exceptions.missing_material`; `status="partial"` |
| **2. Contradictory source statements** | Model reads opposing candidate sentences in `brief.md` + `JD2`/`JD4` judgement checks | Authored as `gap conflict about=<id> note="..." @id1,id2`. No definite arrow is drawn for the disputed relation. | `exceptions.undecidable` (with both source IDs); `uncertainty` |
| **3. Data table and legend disagree** | `DT1` (legend vs. plotted categories) and `DT2` (plotted categories vs. source rows) | Data-panel legend and colors are always derived directly from the table (`figkit/data.py`). Any contradictory work-order legend is overridden by table truth and flagged for human review. | `compliance_checks` (`DT1`, `DT2`); `human_confirmation` |
| **4. Requested font missing** | `fig.py scan` font probe (`/app/work/tools.json`) + `FN1` check during `build` | Applies universal Arial fallback stack (`Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif`, plus CJK sans-serif fallbacks when Chinese text is present) and records requested vs. substituted font. | `compliance_checks` (`FN1=warn`); `human_confirmation` |
| **5. Export route fails** | Post-export validation (`measure_png`, `measure_pdf`) on Chromium -> PyMuPDF (with gradient flattening) -> `svg_tools` (`cairosvg`/`rsvg-convert`/`inkscape`) -> matplotlib -> stdlib fallback | Automatically memoizes broken Playwright binary and falls through to next route. If all routes fail or are disabled, editable `figure.svg` is still delivered; missing exports are logged honestly and dependent checks are marked `not_run` (never `pass`). | `exceptions.run_failure`; `EX1`/`EX7=fail`; `EX2`-`EX5=not_run`; `status="partial"` |
| **6. Required element absent from materials** | `PR1`-`PR5` (nonexistent unit ID, out-of-material term/number/unit, or swapped condition) + `CP1` | Failed ledger line is omitted from `figure.svg` (`filter_drawable_ledger`) and reported with line number; missing requirement recorded as `gap missing`. | `compliance_checks` (`PR1`-`PR5=fail`); `exceptions.missing_material`; `status="partial"` |
| **7. Provided source is raster-only** | `figkit/svgin.py` detects `<image>` with 0 live `<text>` (or raster-only `/input`) | Refuses to claim original vector preservation; routes to evidence-based editable rebuild with `rebuilt_from_raster: true` and `original_preserved: false`. | `edit_record.json`; `human_confirmation` |
| **8. Unknown `output_contract` shape** | `figkit/contract.py` (`list`, `mapping`, `json-schema`, or absent) | Adapts field names/types dynamically, preserves unknown keys, and records shape note. | `exceptions.notes` |
| **9. Time budget nearly exhausted** | Elapsed seconds from `.scan_start_ts` printed at the end of every command | `< 420 s`: refine; `420-660 s`: fix `FAIL` items only; `>= 660 s`: stop editing and run `fig.py check` immediately. Every command writes atomic `result.json` so interruption leaves a valid partial output. | `run_record.elapsed_s`; `result.json` |

## Human-Confirmation Policy

`result.json["human_confirmation"]` is kept concise and contains only items that automated verification cannot settle on its own: weak-evidence claims, overridden judgement checks (`ok=...`), unknown trigger verbs (`JD2=warn`), font substitutions (`FN1=warn`), CMYK color requests (`EX6=warn`), dangling connectors after a `move` patch, and raster-rebuilt figures.

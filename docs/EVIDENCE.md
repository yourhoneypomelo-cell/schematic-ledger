# Evidence Grounding & Verification Checks

## Evidence Indexing (`figkit/ingest.py`, `figkit/tableio.py`)

`fig.py scan` extracts normalized evidence units into `/app/work/evidence_units.json` with stable IDs:
- Text / PDF / DOCX sentences (`A:p<page>.s<idx>`, `T:s<idx>`)
- Multi-block Excel / CSV / TSV / JSON table previews (`B:r<row>`) with exact sheet, block range, header row, and cell coordinates
- Work-order JSON pointers (`W:/...`) with SHA-256 tamper-detection hash in `scan_state.json`
- Provided SVG text, shape, connector, and `<marker>` inventories (`S:#<id>`, `svg_inventory.json`)

## The 16 Universal Verification Checks (`figkit/verify.py`)

Every verification run executes all 16 full-schema checks (`id`, `target`, `method`, `expected`, `observed`, `verdict`) with `0 not_run`:

| ID | Scope | Failure Condition |
| --- | --- | --- |
| `PR1` | Citation & locator validity | Nonexistent unit ID or uncited scientific edge/calc |
| `PR2` | Visible quantity grounding | Quantitative number+unit in visible SVG absent from inputs/calcs |
| `JD1` | Scientific judgement | Polarity inversion, passive/active direction reversal (EN+CN), LOF double-negation error, perturbation-target mismatch, negated relation |
| `RL1` | Disk SVG relation readback | Visible arrowhead/dash mismatch vs `data-op`/`data-basis`, or containment drawn as an edge |
| `CP1` | Work-order completeness | Missing `required_elements`, broken causal chain step, or missing numeric transition |
| `DT1` | Data-table cell & calc fidelity | Plotted value/error disagrees with live exact row key, mismatched paired error column, or wrong `Decimal` calc |
| `DT2` | `v2_data_update` propagation | Data edit script fails, target mark does not reach new value, or non-target marks drift |
| `ED1` | Provided-SVG patch integrity | Parse/refused patch op, unmet `required_edits`, dangling connector, or C14N protected-ID mutation |
| `LY1` | DOM `getScreenCTM()` layout | Broken `url(#...)` marker, detached port, text overflow/squish, overlap, or canvas clip |
| `LG1` | Legend consistency | Phantom `[LOF]` badge or dashed edge missing a dashed legend swatch |
| `EX1` | Multi-format export audit | Invalid SVG / dup ID, blank/low-DPI PNG, unreadable PDF or `gid==0` missing glyph |
| `WO1` | Work-order integrity & gaps | Post-scan work-order SHA-256 mismatch (or `warn` on declared `missing` gap) |
| `CT1` | Deliverable existence | Required contract deliverable file missing on disk |
| `CT2` | `result.json` contract cap | Invalid JSON or exceeds 32 KB cap |
| `CT3` | `content_map` coverage | Empty element-to-source mapping |
| `SC1` | Self-check / guard coverage | In-run 15-defect `selfcheck` guard failure |

## Audit Deliverables

- `result.json` (`<= 32 KB`): Summary first, top-level `sources`, unclipped `content_map`, all 16 full-schema `compliance_checks`, `dom_audit`, and `exceptions`.
- `content_map.json`: Full element/mark/edit-to-source provenance array.
- `REPORT.md` (`<= 120` lines): Deliverables table, 16-row verification matrix, clean OCR-filtered Source-to-SVG provenance table, and exceptions list.

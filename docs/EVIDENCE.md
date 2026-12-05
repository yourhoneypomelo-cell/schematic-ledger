# Verification Evidence & Defect-Detection Protocol

All measurements documented here were collected locally on synthetic and open-access benchmark cases during development. They are **local engineering checks**, not platform evaluation grades. Every live case run also produces its own in-run evidence (`build_history`, `rework_record`, `compliance_checks`, and `selfcheck`).

## In-Run Evidence Produced Automatically

1. **`build_history`**: appends every `build` / `patch` invocation within a run, recording `pass_count`, `warn_count`, `fail_count`, `failed_checks`, and `fixed_since_prev` so iterative error resolution is directly verifiable without self-reported scores.
2. **`rework_record`**: records the human-confirmation item count, the ratio of edited elements to total elements (`redrawn: false` for locked-layout edits and byte-preserving patches), and the single-command rebuild path (`DT5` data propagation when a table is bound).
3. **`selfcheck` (`fig.py check`)**: runs inside a temporary directory in the live sandbox (`< 3 s`), verifies a clean synthetic baseline passes all checks, then injects all 20 defects below and records exact observed verdicts.

## 20-Defect Injection Matrix (Local & In-Run Self-Check)

| # | Injected Defect | Injection Point | Check ID(s) | Expected Verdict | Local Result |
| --- | --- | --- | --- | --- | --- |
| 1 | Inverted sign | Ledger operator vs. sentence (`->` for `"inhibits"`); drawn head `<polygon>` vs. `-|` | `JD2`, `RL4` | `fail`, `fail` | Detected (`fail`, `fail`) |
| 2 | Reversed direction | Ledger order vs. passive voice (`"is activated by"`); reversed `<polyline>`/`<path>` points | `JD3`, `RL3` | `fail`, `fail` | Detected (`fail`, `fail`) |
| 3 | Containment drawn as edge | Ledger edge with verb `"located in"` | `RL2` | `fail` | Detected (`fail`, dropped) |
| 4 | Arrow ending off target | `<polyline>`/`<path>` endpoints shifted off target node perimeter | `RL3` | `fail` | Detected (`fail`) |
| 5 | Node overlap | Two node boxes shifted to intersect | `LY1` | `fail` | Detected (`fail`) |
| 6 | Text overflow | Unwrapped label wider than its containing box | `LY2` | `fail` | Detected (`fail`) |
| 7 | Legend/data mismatch | SVG legend category mutated relative to plotted table | `DT1` | `fail` | Detected (`fail`) |
| 8 | Color count mismatch | Two distinct categories assigned the same fill color | `DT3` | `fail` | Detected (`fail`) |
| 9 | Raster-only output | SVG containing only `<image>` and 0 live `<text>` | `ED4` | `fail` | Detected (`fail`) |
| 10 | Font not embedded | PDF using unembedded Base14 Helvetica | `EX4` | `fail` | Detected (`fail`) |
| 11 | Low DPI | PNG rasterized at 72 DPI for a 300 DPI target | `EX1` | `fail` | Detected (`fail`) |
| 12 | Blank PNG | All-white 300 DPI PNG with zero ink in label boxes | `EX2` | `fail` | Detected (`fail`) |
| 13 | Swapped condition-value pairing | Node combines two quantities from separate source sentences | `PR5` | `fail` | Detected (`fail`) |
| 14 | Negated verb on positive arrow | `edge a -> b verb="does not activate"` | `JD4` | `fail` | Detected (`fail`) |
| 15 | Perturbation-target mismatch | Cited sentence perturbs `Delta`, not edge source `Alpha` | `JD6` | `fail` | Detected (`fail`) |
| 16 | Inorganic/protein type mismatch | Inorganic `TiO2 Active Site` tagged `type=protein` | `NT1` | `fail` | Detected (`fail`) |
| 17 | Swapped paired error column | Series `Alpha_val` paired with `err_Beta` instead of `err_Alpha` | `DT4` | `fail` | Detected (`fail`) |
| 18 | Propagation row miss | `run_propagation_proof` targeting nonexistent row key | `DT5` | `fail` | Detected (`fail`) |
| 19 | Derived arithmetic mismatch | `calc op=ratio` claiming `20 / 10 = 5.0` | `DT6` | `fail` | Detected (`fail`) |
| 20 | Protected SVG ID mutation | Patch attempting to overwrite a `protect`ed SVG element ID | `VE1` | `fail` | Detected (`fail`, refused) |

## Local Verification Gates Summary (Measured Locally, Synthetic & Open-Access)

| Gate | Scope | Local Observed Result |
| --- | --- | --- |
| **Read-back stress (Gate B)** | 200 seeded random ledgers (all 4 figure kinds, 6 operators, 25% automatic causal-rank layout) | 200/200 passed `LY1=0`, `LY2=0`, `LY5=0`, `RL3=pass`, `RL4=pass`, `RL5=pass` |
| **40-node layout stress** | Dense 40-node graph | 0 node overlaps, 0 group overlaps, 0 text overflows, 0 bounds violations |
| **Defect injection (Gate C)** | 20 defects above + clean baseline | 20/20 detected in `< 2 s` locally |
| **Data propagation (`DT1`-`DT7`)** | CSV/XLSX-bound bar, line, hbar, scatter, heatmap, box & log panels; single-cell value change | Geometry & error-bar endpoints match cells; single-cell change updates only target mark |
| **Byte-preserving SVG patch** | Real Inkscape SVG (`Signal_transduction_pathways.svg`, 5 edits, 6 protected IDs) | 100% of bytes outside edited spans identical; wrong `old=` & protected ID edits refused |
| **Route degradation (Gate F)** | Progressive disable: Chromium -> PyMuPDF -> matplotlib -> stdlib fallback -> none | Valid `result.json` at every stage; `not_run` reported honestly when export absent |

## Comparison Protocol (With vs. Without Skill)

When evaluating agent runs with and without `schematic-ledger` on the same benchmark cases:
1. Run each case multiple times under identical model and prompt budgets.
2. Score relation precision, relation recall (requiring exact sign and direction), cross-run relation-set agreement, evidence recall, out-of-material label count, request count, and wall-clock seconds against independently spot-checked gold ledgers.
3. Compare error counts per named failure mode (inverted sign, reversed direction, containment-as-edge, ungrounded labels, missing exports, layout overlaps, non-source-preserving redraws).

## Tool-Boundary Comparison (Capability & Scope)

The table below states concrete architectural boundaries relative to existing workflows and plotting tools (factual capability coverage only; no self-assigned scores):

| Dimension | Base Agent (No Skill) | BioRender / Illustrator | Matplotlib / Graphviz | `schematic-ledger` |
| --- | --- | --- | --- | --- |
| **Sentence/cell provenance & polarity audit** | Manual prose; frequent inverted KO sign or passive-voice flips | No automated source-sentence binding | No scientific text/negation/perturbation audit | Mandatory `@unit_id` citations + deterministic `PR1`-`PR5`, `JD1`-`JD7`, `NT1`, `RL1`-`RL7` |
| **Table-driven charts & propagation proof** | Ad-hoc plotting scripts; silent column/error-bar swaps | Manual redrawing on data updates | Plots data, no automated SVG geometry read-back or single-cell diff proof | 6 chart types + 2D grids + `DT1`-`DT7` geometry/error-bar read-back & `DT5` single-cell diff |
| **Source-preserving third-party SVG editing** | Often rewrites or re-serializes entire SVG | Manual GUI editing; no scripted byte audit | Cannot patch third-party Inkscape/Illustrator SVGs in place | Raw-byte span patching (`set`/`style`/`attr`/`move reattach`/`swap-marker`/`rebar`), `protect`, differential DOM `VE5` |
| **Post-export physical compliance & self-check** | Rarely verifies PNG DPI/blankness or PDF embedded fonts | Visual export; no automated `result.json` compliance profile | Single backend; no physical PDF/PNG audit or defect self-check | Multi-route ladder + pure-Python `EX1`-`EX7`, `ED1`-`ED4`, `WO1`, `< 3 s` 20-defect live `selfcheck` |
| **Where other tools lead (explicit scope boundary)** | Ad-hoc exploratory scripting | Freeform organic art, 3D anatomy, CMYK prepress | Custom statistical modeling & arbitrary non-standard plots | Freeform bespoke SVGs use `fig.py audit`; statistical inference & CMYK prepress are explicitly out of scope |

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

## Local Ablation: Unassisted Baseline vs. `schematic-ledger`

All measurements below are **local engineering checks** recorded during development under identical model settings on real open-access scientific papers, publisher Source Data tables, and third-party SVGs (never platform evaluation grades):

| Dimension (Local Dev Benchmark) | Unassisted Baseline (No Skill, 2 Cases) | With `schematic-ledger` (9 Runs Across 3 Cases) | Measured Local Shift |
| --- | --- | --- | --- |
| Model requests per case (64-request budget) | 85–91 requests (0/2 within budget) | Median 35 requests (8/9 within 64; max 67 pre-tuning) | ~59% fewer requests; survives 64-request cap |
| Wall-clock time per case | 687–755 s (1/2 incomplete on stop) | 163–490 s (9/9 completed) | -35% to -60% latency |
| Evidence retrieval recall (5 open-access cases, 45-unit cap) | 0.657 (naive top-K) | 0.800 (stratified) -> 0.900 (with caption-block & window expansion) | +0.243 recall |
| Ledger syntax experiment (same model, 4 arms) | JSON blank: 0.737 F1, 132.4 s, 6,921 B | Line starter (`ledger.txt`): 0.889 F1, 76.0 s, 2,437 B, 0/3 distractors | +0.152 F1, 1.74x faster, 65% smaller |
| Scientific / visual / audit defects per run | 9–12 counted defects (broken `<marker>` T-bars, clipped legend, misread subtitle, 0/2 `before_after.png`, 0/2 `REPORT.md`, 0/2 self-check) | 0 out-of-material/condition-swap fails (`PR2`-`PR5`), 0 live-disk/width/orphan fails, 100% byte-preserving SVG edits, 20/20 self-check | Eliminates silent `complete` false passes |
| Cross-run stability (rendered SVG Jaccard) | Unmeasured (ad-hoc scripts per run) | 0.926 on molecular mechanism; 0.794 on SVG patch; 1.000 SVG edit recall | Deterministic byte-identical SVG output |

Honest local limits observed in development:
- On data-heavy multi-panel figures with sparse mechanism prose, diagram-only relation recall lagged table-driven panels (0.400 vs. 1.000 table-mark fidelity) until figure-caption and source-page visual inspection were added.
- Dense graphs above ~30 nodes still benefit from explicit `at=row,col` layout hints; unhinted auto-layout may produce advisory edge crossings (`LY4=warn`).

## Scope & Boundary Matrix

| Capability Area | Supported & Verified Automatically | Explicit Boundary / Honest Handling |
| --- | --- | --- |
| Editable vector generation | Layered Inkscape-compatible SVG (`workflow`, `structure`, `mechanism`, `concept`), 24 vector icons, chemical sub/superscripts, explicit arrowheads | No arbitrary 3D molecular surface rendering or freehand hand-drawn illustration meshes |
| Data-bound scientific charts | 6 chart types (`bar`, `line`, `hbar`, `scatter` + optional OLS `fit=linear`, `heatmap`, `box`), linear & `scale=log`, paired error bars, `DT1`-`DT7` | No unauthorized statistical tests, smoothing, or imputation; plots source cells verbatim |
| Provided-SVG editing | Raw-byte span-level `set`/`style`/`attr`/`move`/`reattach`/`swap-marker`/`rebar`/`hide`/`remove`, protected IDs, differential `VE5`/`VE6`, `before_after.png` | Raster-only inputs are never falsely claimed as original-vector edits (`rebuilt_from_raster=true` + human confirmation) |
| Export & color | Chromium -> PyMuPDF -> `svg_tools` -> matplotlib -> stdlib ladder; 300+ DPI PNG, TrueType vector PDF, same-source TIFF/EPS | RGB only; CMYK prepress separation is out of scope and flagged (`EX6=warn` + `human_confirmation`) |

## Comparison Protocol (With vs. Without Skill)

When evaluating agent runs with and without `schematic-ledger` on the same benchmark cases:
1. Run each case multiple times under identical model and prompt budgets.
2. Score relation precision, relation recall (requiring exact sign and direction), cross-run relation-set agreement, evidence recall, out-of-material label count, request count, and wall-clock seconds against independently spot-checked gold ledgers.
3. Compare error counts per named failure mode (inverted sign, reversed direction, containment-as-edge, ungrounded labels, missing exports, layout overlaps, non-source-preserving redraws).

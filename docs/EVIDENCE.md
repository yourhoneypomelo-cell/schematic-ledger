# Verification Evidence & Defect-Detection Protocol

All measurements documented here were collected locally on synthetic and open-access benchmark cases during development. They are **local engineering checks**, not platform evaluation grades. Every live case run also produces its own in-run evidence (`build_history`, `rework_record`, `compliance_checks`, and `selfcheck`).

## In-Run Evidence Produced Automatically

1. **`build_history`**: appends every `build` / `patch` invocation within a run, recording `pass_count`, `warn_count`, `fail_count`, `failed_checks`, and `fixed_since_prev` so iterative error resolution is directly verifiable without self-reported scores.
2. **`rework_record`**: records the human-confirmation item count, the ratio of edited elements to total elements (`redrawn: false` for locked-layout edits, data propagation updates, and byte-preserving patches), and the single-command rebuild path (`DT5` data propagation when a table is bound).
3. **`selfcheck` (`fig.py check`)**: runs inside a temporary directory in the live sandbox (`< 10 s`), verifies a clean synthetic baseline passes all checks, then injects all 20 defects below and records exact observed verdicts into `selfcheck_record.json`.

## 20-Defect Injection Matrix (Local & In-Run Self-Check)

| # | Injected Defect | Injection Point | Check ID(s) | Expected | Local Result |
| --- | --- | --- | --- | --- | --- |
| 1 | Inverted sign | Ledger `->` vs `"inhibits"`; drawn head vs `-|` | `JD2`, `RL4` | `fail` | Detected |
| 2 | Reversed direction | Passive `"is activated by"`; reversed `<polyline>` | `JD3`, `RL3` | `fail` | Detected |
| 3 | Containment as edge | Edge with verb `"located in"` | `RL2` | `fail` | Detected |
| 4 | Arrow off target | `<polyline>` endpoints shifted off node perimeter | `RL3` | `fail` | Detected |
| 5 | Node overlap | Two node boxes shifted to intersect | `LY1` | `fail` | Detected |
| 6 | Text overflow | Unwrapped label wider than its containing box | `LY2` | `fail` | Detected |
| 7 | Legend/data mismatch | SVG legend category mutated relative to table | `DT1` | `fail` | Detected |
| 8 | Color count mismatch | Two distinct categories assigned same fill color | `DT3` | `fail` | Detected |
| 9 | Raster-only output | SVG containing only `<image>` and 0 live `<text>` | `ED4` | `fail` | Detected |
| 10 | Font not embedded | PDF using unembedded Base14 Helvetica | `EX4` | `fail` | Detected |
| 11 | Low DPI | PNG rasterized at 72 DPI for 300 DPI target | `EX1` | `fail` | Detected |
| 12 | Blank PNG | All-white 300 DPI PNG with zero label ink | `EX2` | `fail` | Detected |
| 13 | Condition-value swap | Paired condition & metric from different sentences | `PR5` | `fail` | Detected |
| 14 | Negated positive edge | `"does not activate"` drawn as solid `->` | `JD4` | `fail` | Detected |
| 15 | Perturbation mismatch | LOF perturbation cue left unmarked as `direct` | `JD6` | `fail` | Detected |
| 16 | Unmarked hedged claim | `"may activate"` drawn as solid `->` | `JD5` | `fail` | Detected |
| 17 | Mismatched error col | Value column paired with another series' error col | `DT4` | `fail` | Detected |
| 18 | Unresolved row key | Data edit request targeting nonexistent row key | `DT5` | `fail` | Detected |
| 19 | Wrong derived calc | `calc` value contradicting source arithmetic | `DT6` | `fail` | Detected |
| 20 | Protected SVG edit | Patch targeting an ID listed in `protect` | `VE1` | `fail` | Detected |

## Local Verification Gates Summary

| Gate | Scope | Local Observed Result |
| --- | --- | --- |
| **Read-back stress** | 200 seeded ledgers (4 figure kinds, 6 operators, 25% auto causal-rank) | 200/200 passed `LY1=0`, `LY2=0`, `LY5=0`, `RL3`-`RL5=pass` |
| **40-node stress** | Dense 40-node graph | 0 node/group overlaps, 0 text overflows, 0 bounds errors |
| **Defect injection** | All 20 defects above + clean baseline | 20/20 detected in `< 2 s` locally |
| **Data propagation** | CSV/XLSX bar & line panels; multi-cell & paired-SD mutation | Geometry & error bars match cells; only target marks move |
| **SVG patch** | Real Inkscape SVG (`Signal_transduction_pathways.svg`) | 100% untouched bytes preserved; wrong `old=` & protected IDs refused |
| **Route degradation** | Disable Chromium -> PyMuPDF -> matplotlib -> stdlib -> none | Valid `result.json` at every step; absent exports marked `not_run` |

## Comparison Protocol (With vs. Without Skill)

1. Run each benchmark case multiple times under identical model and prompt budgets.
2. Score relation precision/recall (exact sign and direction), cross-run agreement, evidence recall, out-of-material labels, request count, and elapsed seconds against spot-checked gold ledgers.
3. Compare error counts per named failure mode (inverted sign, reversed direction, containment-as-edge, ungrounded labels, missing exports, layout overlaps, non-source-preserving redraws).

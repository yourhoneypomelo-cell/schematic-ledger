# Expected Outcome: Minimal Synthetic Example (`EXAMPLE-MINIMAL-01`)

This folder is a self-contained synthetic example for verifying installation and demonstrating the workflow (`fig.py scan` -> `build` or bespoke `draw_figure.py` + `verify` -> `check`).

## Commands

```bash
FIG_INPUT=examples/minimal FIG_WORK=/tmp/ex_work FIG_OUT=/tmp/ex_out python3 fig.py scan
cp examples/minimal/ledger.txt /tmp/ex_work/ledger.txt
FIG_INPUT=examples/minimal FIG_WORK=/tmp/ex_work FIG_OUT=/tmp/ex_out python3 fig.py build
FIG_INPUT=examples/minimal FIG_WORK=/tmp/ex_work FIG_OUT=/tmp/ex_out python3 fig.py check
```

## Expected Deliverables & Checks

- `/tmp/ex_out/figure.svg` (byte-identical across repeated runs, editable layered SVG with `TF4 (repressor)`)
- `/tmp/ex_out/figure.png` (300 DPI, non-blank, verified pixel ink)
- `/tmp/ex_out/figure.pdf` (embedded fonts, selectable text, 0 missing glyphs `EX4b`)
- `/tmp/ex_out/content_map.json`, `REPORT.md` (`<= 120` lines), `result.json` (`<= 32 KB`, `status: "complete"`, unclipped `content_map`, top-level `sources`)
- All 16 compliance checks (`PR1`, `PR2`, `JD1`, `RL1`, `CP1`, `DT1`, `DT2`, `ED1`, `LY1`, `LG1`, `EX1`, `WO1`, `CT1`-`CT3`, `SC1`) have `fail=0` (`READY_TO_FINISH`).
- `JD1=pass` confirms perturbation loss-of-function double-negation (`KIN3 knockdown raised TF4` -> `kin3 -| tf4`).

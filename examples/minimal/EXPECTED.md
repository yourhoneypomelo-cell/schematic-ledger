# Expected Outcome: Minimal Synthetic Example (`EXAMPLE-MINIMAL-01`)

This folder is a self-contained synthetic example for verifying installation and demonstrating the 5-step workflow.

## Commands

```bash
FIG_INPUT=examples/minimal FIG_WORK=/tmp/ex_work FIG_OUT=/tmp/ex_out python3 fig.py scan
cp examples/minimal/ledger.txt /tmp/ex_work/ledger.txt
FIG_INPUT=examples/minimal FIG_WORK=/tmp/ex_work FIG_OUT=/tmp/ex_out python3 fig.py build
FIG_INPUT=examples/minimal FIG_WORK=/tmp/ex_work FIG_OUT=/tmp/ex_out python3 fig.py check
```

## Expected Deliverables & Checks

- `/tmp/ex_out/figure.svg` (byte-identical across repeated runs, version 2 with `TF4 (repressor)`)
- `/tmp/ex_out/versions/v1.svg` (`TF4`) and `/tmp/ex_out/versions/v2.svg` (`TF4 (repressor)`)
- `/tmp/ex_out/figure.png` (300 DPI, non-blank, ink verified inside all label boxes)
- `/tmp/ex_out/figure.pdf` (embedded fonts, selectable text matching all labels)
- `/tmp/ex_out/before_after.png`, `edit_record.json`, `content_map.json`, `compliance_report.json`, `REPORT.md` (`<= 150` lines), `result.json` (`<= 32 KB`, `status: "complete"`, `selfcheck.defects_detected: 20`)
- `JD2=pass` confirms perturbation loss sign reversal (`KIN3 knockdown raised TF4` -> `kin3 -| tf4`).
- `VE1`-`VE4=pass` confirms only `tf4` changed between `v1.svg` and `v2.svg`.

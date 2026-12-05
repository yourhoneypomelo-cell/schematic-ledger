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

## Sample Output (示意输出 — Synthetic Example Only, Not a Formal Case Result)

*Note: The excerpts below are sample outputs captured locally from this synthetic minimal fixture (`EXAMPLE-MINIMAL-01`) to illustrate deliverable schemas only; they are not formal evaluation results.*

```text
CHECK: case=EXAMPLE-MINIMAL-01 status=complete size=16842B
Contract: CT1=pass CT2=pass CT3=pass
SelfCheck: detected=20/20 clean_ok=True (1.42s)
Totals: pass=57 warn=0 fail=0
Deliverables: pdf=figure.pdf, png=figure.png, svg=figure.svg(15459B), before_after.png=ok
READY_TO_FINISH: live disk audit, contract checks & selfcheck passed; compliance_report.json, REPORT.md & result.json are synced.
```

Compact `result.json` + `edit_record.json` sample excerpt:

```json
{
  "case_id": "EXAMPLE-MINIMAL-01",
  "status": "complete",
  "editable_source": {"path": "/tmp/ex_out/figure.svg", "live_text_count": 15, "version": "v2"},
  "change_records": {"mode": "generated_v2_locked_layout", "redrawn": false, "changed_elements": ["label-node-tf4", "node-tf4"], "total_elements": 70},
  "exceptions": {"missing_material": [], "undecidable": [], "run_failure": []},
  "selfcheck": {"executed": true, "clean_baseline_ok": true, "defects_detected": 20, "defects_tested": 20}
}
```

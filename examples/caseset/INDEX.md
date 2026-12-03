# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases covering every figure category in the workflow: experimental workflow, layered device structure, epigenetic signaling mechanism with perturbation sign reversal and locked-layout v2 edit, data-table-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** from their gold ledgers/patches using `fig.py`.

## Deterministic SVG Checksums (Verified Locally)

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 11526 | `387587585ebc78ce83c485efcfc37ead9c4317ca34fa04528dd93cb6d06b1138` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 11933 | `4843a67d9872fd80f29dfb5bb77b638c9962b7f1b6c4491665ea4d7e84b1b630` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure (`proportional`) | `build` | 14830 | `01397d5b87d511d494f22b4a23f42158841e21877b38f2a3ddffe24fb4a4b861` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism + perturbation + v2 edit | `build` | 18192 | `184ae09516558534d54bc251ed516d76af5f00f5a74c2fc78cca64f4a6082fda` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism + CSV bar panel | `build` | 19562 | `08fbf53a74d58a689124ec7536b4fe1588f32aa0b5434d4cbd1351ed4e3387bf` |
| `case05_svg_edit.json` | `SYN-CASE05-SVGEDIT` | provided SVG patch | `patch` | 1205 | `d4753dc1f68e70f9ab4a95027537b7e4fab0259320a3f3aa8f6cfa24066cfca0` |

## How to Rebuild Any Case

Unpack the JSON case's `materials` and `workorder` into a temporary input directory (with a `case.json`), write `gold_ledger` to `$FIG_WORK/ledger.txt` (or `gold_patch` to `$FIG_WORK/patch.txt`), and run:

```bash
FIG_INPUT=/tmp/in FIG_WORK=/tmp/work FIG_OUT=/tmp/out python fig.py scan
FIG_INPUT=/tmp/in FIG_WORK=/tmp/work FIG_OUT=/tmp/out python fig.py build   # or `patch` for case05
FIG_INPUT=/tmp/in FIG_WORK=/tmp/work FIG_OUT=/tmp/out python fig.py check
```

Or run the built-in self-test command from the package root:

```bash
python fig.py selftest
```

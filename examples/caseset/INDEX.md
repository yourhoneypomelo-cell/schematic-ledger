# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases plus the minimal example covering workflow, structure, signaling mechanism with perturbation sign reversal, data-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** using `fig.py`.

## Deterministic SVG Checksums

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 9684 | `71b126ca639188f60203beb17f83729c669636e7d63217f5464f8d0ac461b48a` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 9671 | `dfaf198b21e794f188fe5224c1a6bf8dadfc129e1d5dcebc4b3b0b2d1475c3ff` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure | `build` | 12687 | `5ece56278c599d6ca9578d95ccbbd4a53b044b8311033c57a7d0e99903eedc1b` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism | `build` | 15192 | `25374107ab3f890a0212c2d780604685317852f12522e3d9bbf8bd6320210d1e` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism | `build` | 22151 | `1f61c754ac8986f6f3084ddf482d1e850e3d2c897f4aed756d73769d2017816d` |
| `case05_svg_edit.json` | `SYN-CASE05-SVGEDIT` | svg_edit | `patch` | 1191 | `8590140e0a00d99c7b4d0caad5ab6ed4f9baf01423493e2915e205d73e39b9e4` |

## How to Rebuild Any Case

Unpack the JSON case `materials` and `workorder` into a temporary input directory (with `case.json`), write `gold_ledger` to `$FIG_WORK/ledger.txt` (or `gold_patch` to `$FIG_WORK/patch.txt`), and run:

```bash
FIG_INPUT=/tmp/in FIG_WORK=/tmp/work FIG_OUT=/tmp/out python3 fig.py scan
FIG_INPUT=/tmp/in FIG_WORK=/tmp/work FIG_OUT=/tmp/out python3 fig.py build   # or `patch` for case05
FIG_INPUT=/tmp/in FIG_WORK=/tmp/work FIG_OUT=/tmp/out python3 fig.py check
```

Or run the fast built-in verification self-check:

```bash
python3 fig.py selftest
```

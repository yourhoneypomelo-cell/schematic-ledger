# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases covering every figure category in the workflow: experimental workflow, layered device structure, epigenetic signaling mechanism with perturbation sign reversal and locked-layout v2 edit, data-table-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** from their gold ledgers/patches using `fig.py`.

## Deterministic SVG Checksums (Verified Locally)

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 13186 | `d5c0ecae41978f88587a71a3f2bfde8d3672d637b0153c65ee3a6b584e889719` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 13111 | `2b4bdb1f8cb084138b6954e452b069fe32060a80ea26a9d6b63ede4880013678` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure (`not to scale`) | `build` | 16985 | `f6724e8d58e0e88535eff8121bb1124fbf4ad9a1dea7e3d9e7f1fc2876cba408` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism + perturbation + v2 edit | `build` | 20472 | `ae652488b261a397ab386d40456c2824a7b06c66ec80c474602375a9306cbd5a` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism + CSV bar panel | `build` | 22564 | `07f40e2be50365252b4f9b8eaaf10c8c5cc10b297a5f5ebc1cf5b00ba56f55bc` |
| `case05_svg_edit.json` | `SYN-CASE05-SVGEDIT` | provided SVG patch | `patch` | 1191 | `8590140e0a00d99c7b4d0caad5ab6ed4f9baf01423493e2915e205d73e39b9e4` |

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

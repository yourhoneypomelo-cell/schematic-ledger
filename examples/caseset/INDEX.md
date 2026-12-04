# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases covering every figure category in the workflow: experimental workflow, layered device structure, epigenetic signaling mechanism with perturbation sign reversal and locked-layout v2 edit, data-table-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** from their gold ledgers/patches using `fig.py`.

## Deterministic SVG Checksums (Verified Locally)

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 14923 | `42fd83b04e7b03484eda153ca074c6a74345cd26ca337f9a463ace118aa1aca7` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 18330 | `57dd38dc07fd6f4d42d45ca8302f5a8dbd47130899cd3ea94adac824cd85cc80` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure (`not to scale`) | `build` | 21858 | `d9f5368c4f5c9b654b8e744c884c63e4d3fb42680f455b1d8f35eb47ed0da29c` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism + perturbation + v2 edit | `build` | 25329 | `3a4e31ad2820fd160f584bd5b7416d259fbdeffa8f8f1b3096834e953afa8242` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism + CSV bar panel | `build` | 24322 | `5041186f488da64dbcfcfc7e005f27fb621bf8ea2d7e0e3557bec23a4e3b44d5` |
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

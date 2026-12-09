# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases covering every figure category in the workflow: experimental workflow, layered device structure, epigenetic signaling mechanism with perturbation sign reversal and locked-layout v2 edit, data-table-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** from their gold ledgers/patches using `fig.py`.

## Deterministic SVG Checksums (Verified Locally)

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 13108 | `e89e822efa22ff086bb88d2d64f7735c4592e66f4dd59f9a1af28157e4dd272f` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 13024 | `2e3919dc1b28621109ba95659e045208d8b3b374771837f032dded4d0f2dfaf0` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure (`not to scale`) | `build` | 16693 | `2f0caa47a2b8639a3bfee756ec060d06b0888d7838ffc5508690bdb60df381cd` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism + perturbation + v2 edit | `build` | 20331 | `42c33867f266131fa762f83218bfce169e913553a9b202bdbf0b6ba6efe72224` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism + CSV bar panel | `build` | 22537 | `04cf71d3da881edc9835e93047b8f54c6fc7689baa3027117e81aedbbe60c3dc` |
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

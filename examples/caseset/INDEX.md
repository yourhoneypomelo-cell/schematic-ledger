# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases covering every figure category in the workflow: experimental workflow, layered device structure, epigenetic signaling mechanism with perturbation sign reversal and locked-layout v2 edit, data-table-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** from their gold ledgers/patches using `fig.py`.

## Deterministic SVG Checksums (Verified Locally)

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 11607 | `55a225d0d5c9d5c4e105753566d6b6740982752750d77e2c13ba1b03d5dd08cc` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 11935 | `dfceee75a065b58bbcd3617f36ffeb5f12444d778e67ac66b6d5b4e4eab81b32` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure (`not to scale`) | `build` | 15007 | `2da7d535134f477124e13f0f5655688d3fcdf44358aa3d55ea266de0043c1af9` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism + perturbation + v2 edit | `build` | 18239 | `a7002c04dda236c1296e63e94f0c93ba149044f6c27733d648787d190ecd09b0` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism + CSV bar panel | `build` | 19655 | `a67ceb51c190c15b7c6b44b3bbe56fd3578299b44638243c2e819d5c6fb640d5` |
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

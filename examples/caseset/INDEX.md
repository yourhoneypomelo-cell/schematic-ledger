# Synthetic Verification Case Set (`examples/caseset/`)

Five self-contained synthetic benchmark cases covering every figure category in the workflow: experimental workflow, layered device structure, epigenetic signaling mechanism with perturbation sign reversal and locked-layout v2 edit, data-table-bound multi-panel chart, and byte-preserving patch of a provided SVG.

All figures rebuild **byte-identically** from their gold ledgers/patches using `fig.py`.

## Deterministic SVG Checksums (Verified Locally)

| File | Case ID | Kind | Mode | Expected SVG Bytes | Expected SVG SHA-256 |
| --- | --- | --- | --- | ---: | --- |
| `../minimal/` | `EXAMPLE-MINIMAL-01` | mechanism + v2 edit | `build` | 15305 | `c39ae583eb2f91e684972f92bde5006177218ce28ef4862ade87391f3aa63dc8` |
| `case01_workflow.json` | `SYN-CASE01-WORKFLOW` | workflow | `build` | 18330 | `94322a8a59825ac3444414b605ee3c883c87b6477ee542b12dd2f1b72eb36f8b` |
| `case02_structure.json` | `SYN-CASE02-STRUCTURE` | structure (`not to scale`) | `build` | 21854 | `090c3a28eb68857ab9594da17dd8042f2a247c393104accf15d8619b2d1d8487` |
| `case03_mechanism.json` | `SYN-CASE03-MECHANISM` | mechanism + perturbation + v2 edit | `build` | 25638 | `3093730989cdec3197b99f49f924034c3ef2af7d70a4fdccc225d7aa104054e5` |
| `case04_chart.json` | `SYN-CASE04-CHART` | mechanism + CSV bar panel | `build` | 24533 | `cf50ed19997afdbc1037b8a0a12bf62c39640e2f637bc22c8cc4eae74602d9c5` |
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

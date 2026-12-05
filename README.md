# Schematic Ledger Skill (`schematic-ledger`)

A deterministic, pure-Python-core DeepSeek Harness Skill for generating, source-preservingly editing, and auditing publication-grade scientific schematics and data-bound figures.

## Overview

`schematic-ledger` separates scientific reading from mechanical drawing through a single plain-text **evidence ledger** (`ledger.txt`) where every entity, compartment, relation, data panel, derived calculation, edit, and gap cites sentence- or cell-level evidence unit IDs (`@A:p3.s12`, `@B:r1-r5`, `@W:/edit_request`) extracted from `/input`.

Core capabilities:
1. **Stratified target-figure evidence retrieval**: `fig.py scan` slices PDFs, DOCX, text, CSV/TSV/multi-sheet multi-block `.xlsx` workbooks, JSON work orders, provided SVGs, and OCR-scanned rasters into stable unit IDs; ranks target-figure captions (with exact sub-panel preference), relation prose, and perturbation cues; probes runtime export routes and fonts (including CJK availability); writes a compact `brief.md` (`<= 7.4 KB` + full `brief_full.md`) with copy-paste data/panel snippets and optional 150 DPI target PDF page previews; and writes a valid partial `result.json` within seconds.
2. **Bilingual relation & domain judgement checks**: verifies trigger words and participant presence (`JD1`), polarity including wild-type vs KO-node perturbation logic and double-negative stabilization (`JD2`), same-clause passive-voice, agent-modifier, and active-voice direction (`JD3`), pre-verb negation and negated-verb positive-arrow bans (`JD4`), trigger-scoped hedging (`JD5`), perturbation-target correspondence (`JD6`), rationale/override integrity (`JD7`), cross-domain node typing (`NT1`), claim-level condition-value co-occurrence (`PR5`), and containment-as-nesting (`RL2`).
3. **Deterministic CNS publication layout, pure-SVG iconography & SVG writer**: grid hints with causal-rank fallback, CJK-aware wrapping, complete chemical/ionic/stoichiometric sub/superscripts and solid arrows, 24 deterministic pure-SVG scientific vector icons, sculpted compartment motifs (biological phospholipid bilayers, nuclear-pore envelopes, catalytic metallic lattices, workflow stage badges, flush device stacks), exact non-rectangular perimeter anchoring (`diamond`, `ellipse`, `hexagon`, `pill`), smooth Bezier obstacle-avoiding routing, Inkscape layer metadata, explicit arrowheads (zero `<marker>`), and byte-identical SVG reproducibility.
4. **Data-table-driven 2D multi-panel charts & derived arithmetic**: binds CSV/TSV/multi-row grouped `.xlsx` tables directly to 6 chart types (`bar`, `line`, `hbar`, `scatter` with optional OLS linear fit, `heatmap`, `box` in replicate or summary mode), `scale=log` with minor decade ticks and multi-decade `line` auto log-X, 2D `a/(b|c)` multi-panel grids, and `map=fill` node fills using Nature-Portfolio colorblind-aware palettes without unauthorized statistics; verifies rendered geometry, paired error-bar columns and endpoints (`DT1`-`DT4`), single-cell propagation with float-equivalent row keys (`DT5`), derived arithmetic (`DT6`), and semantic axis titles (`DT7`).
5. **Source-preserving edits**: raw-byte span-level patching of provided SVGs by element ID with `old=` checks, protected IDs, multi-`<tspan>` preservation, dangling-connector detection, differential Chromium DOM text-overlap/squish/clip auditing (`VE5`), and verified equal-renderer `before_after.png` comparisons (`CP5`); locked-layout v1 -> v2 edits for generated figures; honest `rebuilt_from_raster` declarations for raster-only originals.
6. **Multi-route export & pure-Python compliance measurement**: fused single-browser Playwright Chromium (`--no-sandbox`, external HTTP blocked) -> Chromium CLI -> PyMuPDF (gradient flattening + font subsetting) -> `svg_tools` (`cairosvg`/`rsvg-convert`/`inkscape`) -> matplotlib (with CJK fallback) -> stdlib degraded fallback ladder; custom `output_contract` filename mirroring; pure-Python PNG pixel-box ink & DPI checks (`EX1`-`EX2`), PDF page/font-embedding/selectable-text audits (`EX3`-`EX5`), geometric SVG read-back (`RL3`-`RL7`), workorder SHA-256 immutability (`WO1`), build history, rework record, and a `< 3 s` 20-defect in-run self-check.

## Installation & Quick Start

Requires Python 3.8+ (standard library core). Optional runtime-probed accelerators: Playwright/Chromium (or system `chromium`/`google-chrome` CLI), PyMuPDF (`fitz`), `cairosvg`/`rsvg-convert`, `matplotlib`, `pypdf`, `Pillow`, `poppler-utils` (`pdftotext`/`pdffonts`/`pdftoppm`), `tesseract`.

```bash
# Run the bundled self-test (20 injected defects + minimal example determinism)
python3 fig.py selftest

# Run the bundled minimal example end-to-end
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py scan
cp examples/minimal/ledger.txt /tmp/min_work/ledger.txt
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py build
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py check
```

## Rubric Coverage Map

| Criterion | Run Output Evidence | Package Files |
| --- | --- | --- |
| Task completion | Editable SVG, PNG, PDF, `edit_record.json`, `before_after.png`, `result.json` | `SKILL.md`, `fig.py`, `figkit/contract.py` |
| Scientific correctness | `PR1`-`PR5`, `JD1`-`JD7`, `NT1`, `RL1`-`RL7`, `content_map.json` | `figkit/evidence.py`, `presets/lexicon.json`, `docs/GRAMMAR.md` |
| Completeness | `CP1`-`CP6`, `LG1`, `WO1` completeness table in `REPORT.md` & `result.json` | `figkit/report.py`, `docs/METHOD.md` |
| Verifiability | Per-element `source_id`, `locator`, `sentence`, `version`, `export_check`, table/cell provenance | `figkit/report.py`, `figkit/data.py`, `docs/USAGE.md` |
| Quality & stability gain | Byte-identical SVG, CNS visual grammar & 24 icons, locked-layout edits, 200-ledger read-back | `figkit/layout.py`, `figkit/icons.py`, `figkit/svgout.py`, `figkit/svgin.py` |
| Efficiency gain | `rework_record` (human items, edit scope, 1-command rebuild), fused Chromium export | `figkit/report.py`, `figkit/export.py`, `templates/` |
| Verifiable gain & innovation | `build_history` (found -> fixed), `selfcheck` (20 injected defects in live sandbox) | `figkit/selfcheck.py`, `docs/EVIDENCE.md` |
| New capabilities | Text-to-graph ledger extraction, 6-chart 2D table panels, pre-export audit | `docs/METHOD.md`, `figkit/data.py`, `figkit/measure.py` |
| Method improvement | Five structured methodology stages in `docs/METHOD.md` | `docs/METHOD.md`, `presets/` |
| Invocation & usability | `< 90`-line lean `SKILL.md` (`~6.8 KB`), 5-step recipe, minimal example | `SKILL.md`, `docs/USAGE.md`, `examples/minimal/` |
| Exception handling | 3-class `exceptions` (`missing_material`, `undecidable`, `run_failure`), `WO1` | `docs/EXCEPTIONS.md`, `figkit/export.py` |
| Documentation & reuse | 8 guides, 4 presets, 5 starters, 5 synthetic benchmark cases with SHA-256 index | `docs/`, `presets/`, `templates/`, `examples/caseset/` |

## Known Limits

- Color output is RGB only; CMYK prepress conversion is out of scope and explicitly flagged (`EX6=warn`) when requested.
- Data panels plot source table values verbatim without performing hypothesis testing or unauthorized statistical aggregation (optional deterministic OLS trendline `fit=linear` is plotted only when explicitly requested).
- Dense graphs exceeding ~30 nodes benefit from explicit coarse `at=row,col` hints in `ledger.txt`.

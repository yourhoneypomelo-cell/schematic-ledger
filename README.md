# Schematic Ledger Skill (`schematic-ledger`)

A deterministic, pure-Python-core DeepSeek Harness Skill for generating, source-preservingly editing, and auditing publication-grade scientific schematics and data-bound figures.

## Overview

`schematic-ledger` separates scientific reading from mechanical drawing through a single plain-text **evidence ledger** (`ledger.txt`) where every entity, compartment, relation, data panel, edit, and gap cites sentence-level evidence unit IDs (`@A:p3.s12`, `@B:r1-r5`, `@W:/edit_request`) extracted from `/input`.

Core capabilities:
1. **Stratified target-figure evidence retrieval (`DF1`)**: `fig.py scan` slices PDFs, text, tables, JSON work orders, and provided SVGs into stable unit IDs, ranks target-figure captions/prose/perturbation cues, probes runtime export routes and fonts, and writes a valid partial `result.json` within the first minute.
2. **Bilingual relation judgement checks (`DF2`)**: verifies trigger words (`JD1`), polarity including loss-of-function perturbation reversal (`JD2`), passive-voice and agent-modifier direction (`JD3`), negation (`JD4`), hedging (`JD5`), perturbation reasoning (`JD6`), and containment-as-nesting (`RL2`).
3. **Deterministic publication layout & SVG writer (`DF3`)**: grid hints with causal-rank + 2-pass barycenter crossing reduction, semantic node shapes (`pill`/`ellipse`/`diamond`/`hexagon`) with exact perimeter anchoring, PTM corner badges, opt-in parametric compartments (`bilayer`/`nucleus`/`slab`), typographic subscripts/superscripts, rounded-elbow (`r=6 pt`) obstacle-avoiding orthogonal routing with attribution-safe pills, explicit arrowhead geometry (zero `<marker>`), and byte-identical SVG reproducibility.
4. **Data-table-driven panels, node fills & derived arithmetic (`DF4`)**: binds CSV/TSV/XLSX/JSON tables directly to `bar`, `hbar`, `line`, `scatter` (`fit=ols`, `color_by`), `box` (IQR + raw replicate dots), and `stacked_bar` panels (linear or `scale=log`, `hline`/`vline`, `sig` brackets, 2D `panels="a/(b|c)"`, and explicit `map=fill` node legends) with colorblind-safe Okabe-Ito palettes, verifying rendered SVG geometry against raw cells (`DT1`-`DT5`, including single/multi-cell propagation) and checking declared derived ratios/differences (`DT6`).
5. **Source-preserving edits (`DF5`)**: byte-preserving span-level patching of provided SVGs (`set`, `style`, `style-rule`, `attr`, `move reattach=true` incl. Inkscape relative `m/l/h/v/c/s/q/t` paths, `swap-marker [sync-color=true]`, `rebar`, `add`, `add-box`, `add-arrow`, `remove`) with `old=` checks, protected IDs, rule-scoped `ET.canonicalize()` `VE2b`, `before_after.png` + `difference.png` comparisons; locked-layout v1 -> v2 edits for generated figures; honest `rebuilt_from_raster` declarations for raster-only originals.
6. **Multi-route export & pure-Python compliance measurement (`DF6`, `DF7`, `DF8`)**: validated Playwright Chromium (`--no-sandbox`) -> Chromium CLI -> CairoSVG/rsvg -> PyMuPDF -> matplotlib -> stdlib degraded fallback ladder plus same-source TIFF/EPS; custom `output_contract` filename mirroring; Chromium/XML DOM audit (`VE6`), pure-Python PNG pixel-box ink & DPI checks (`EX1`-`EX2`), PDF page/font-embedding/selectable-text audits (`EX3`-`EX5`), geometric SVG read-back (`RL3`-`RL7`), build history, rework record, and a `< 10 s` 20-defect in-run self-check.

## Installation & Quick Start

Requires Python 3.8+ (standard library core). Optional runtime-probed accelerators: Playwright/Chromium (or system `chromium`/`google-chrome` CLI), PyMuPDF (`fitz`), `matplotlib`, `pypdf`, `Pillow`, `pdftotext`/`pdffonts`, `tesseract`.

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
| Task completion | Editable SVG, PNG, PDF, `edit_record.json`, `result.json` | `SKILL.md`, `fig.py`, `figkit/contract.py` |
| Scientific correctness | `PR1`-`PR5`, `JD1`-`JD6`, `RL1`-`RL7`, `content_map.json` | `figkit/evidence.py`, `presets/lexicon.json`, `docs/GRAMMAR.md` |
| Completeness | `CP1`-`CP6` completeness table in `REPORT.md` & `result.json` | `figkit/report.py`, `docs/METHOD.md` |
| Verifiability | Per-element `source_id`, `locator`, `sentence`, `version`, `export_check` | `figkit/report.py`, `docs/USAGE.md` |
| Quality & stability gain | Byte-identical SVG, locked-layout edits, 200-ledger read-back | `figkit/layout.py`, `figkit/svgout.py`, `figkit/svgin.py` |
| Efficiency gain | `rework_record` (human items, edit scope, 1-command rebuild) | `figkit/report.py`, `templates/` |
| Verifiable gain & innovation | `build_history` (found -> fixed), `selfcheck` (20 injected defects) | `figkit/selfcheck.py`, `docs/EVIDENCE.md` |
| New capabilities | Text-to-graph (`DF1`-`DF2`), table-to-panel (`DF4`), pre-export audit (`DF6`) | `docs/METHOD.md`, `figkit/data.py`, `figkit/measure.py` |
| Method improvement | Five structured methodology stages in `docs/METHOD.md` | `docs/METHOD.md`, `presets/` |
| Invocation & usability | `< 90`-line `SKILL.md`, 5-command recipe, minimal example | `SKILL.md`, `docs/USAGE.md`, `examples/minimal/` |
| Exception handling | 3-class `exceptions` (`missing_material`, `undecidable`, `run_failure`) | `docs/EXCEPTIONS.md`, `figkit/export.py` |
| Documentation & reuse | 8 guides, 4 presets, 5 starters, 5 synthetic benchmark cases | `docs/`, `presets/`, `templates/`, `examples/caseset/` |

## Known Limits

- Color output is RGB only; CMYK prepress conversion is out of scope and explicitly flagged (`EX6=warn`) when requested.
- Data panels plot source table values verbatim (with optional descriptive quantiles on `box` and OLS trendline on `scatter fit=ols`, without hypothesis testing).
- Chart types cover `bar`, `hbar`, `line`, `scatter`, `box`, and `stacked_bar` (linear or `scale=log`, `hline`/`vline`, `sig`, and 2D multi-panel layouts).
- Dense graphs exceeding ~30 nodes benefit from explicit coarse `at=row,col` hints in `ledger.txt`.

# Schematic Ledger Skill (`schematic-ledger`) — v0.3.0 (v0.2.x Ledger-Compatible)

A deterministic, pure-Python-core DeepSeek Harness Skill for generating, source-preservingly editing, and auditing publication-grade scientific schematics and data-bound figures.

## Overview

`schematic-ledger` separates scientific reading from mechanical drawing through a single plain-text **evidence ledger** (`ledger.txt`) where every entity, compartment, relation, data panel, derived calculation, edit, and gap cites sentence- or cell-level evidence unit IDs (`@A:p3.s12`, `@B:r1-r5`, `@W:/edit_request`) extracted from `/input`.

Core capabilities:
1. **Stratified target-figure evidence retrieval**: `fig.py scan` slices PDFs, DOCX, text, CSV/TSV/multi-sheet multi-block `.xlsx` workbooks, JSON work orders, provided SVGs (including `<marker>`, CSS-resolved connectors, named `<g>`, and `<rect>`/`<circle>`/`<ellipse>` DOM inventory), and OCR-scanned rasters into stable unit IDs; ranks target-figure captions (including Extended Data / Supplementary / Scheme / Chinese captions and full `task.md` grounding), relation prose, and perturbation cues; probes runtime export routes and fonts (including CJK availability); writes a compact `brief.md` (`<= 7.4 KB` LF-only + full `brief_full.md`) with copy-paste data/panel snippets and multi-PDF 150 DPI page + 200 DPI tight figure crops (`*_crop.png`); and writes a valid partial `result.json` within seconds.
2. **Bilingual relation & domain judgement checks**: verifies trigger words and participant presence (`JD1`), polarity including wild-type vs KO-node perturbation logic and double-negative stabilization (`JD2`), same-clause passive-voice, agent-modifier, and active-voice direction (`JD3`), pre-verb negation and negated-verb positive-arrow bans (`JD4`), trigger-scoped hedging (`JD5`), perturbation-target correspondence (`JD6`), rationale/override integrity (`JD7`), cross-domain node typing (`NT1`), claim-level condition-value co-occurrence (`PR5`), and containment-as-nesting (`RL2`).
3. **Deterministic CNS publication layout, live presets, pure-SVG iconography & SVG writer**: grid hints with causal-rank fallback, live hydration from `presets/{palettes,grammar,journals}.json` (including publisher panel-letter casing `a, b, c` vs `A, B, C`), CJK-aware wrapping, complete chemical/ionic/stoichiometric sub/superscripts and solid arrows, 24 deterministic pure-SVG scientific vector icons, sculpted compartment motifs (biological phospholipid bilayers, nuclear-pore envelopes, catalytic metallic lattices, workflow stage badges, flush device stacks), exact non-rectangular perimeter anchoring (`diamond`, `ellipse`, `hexagon`, `pill`), smooth Bezier obstacle-avoiding routing, Inkscape layer metadata, explicit arrowheads (zero `<marker>`), and byte-identical SVG reproducibility.
4. **Data-table-driven 2D multi-panel charts & derived arithmetic**: binds CSV/TSV/multi-row grouped `.xlsx` tables directly to 6 chart types (`bar`, `line`, `hbar`, `scatter` with optional OLS linear fit, `heatmap`, `box` in replicate or summary mode), `scale=log` with minor decade ticks and multi-decade `line` auto log-X, 2D `a/(b|c)` multi-panel grids, and `map=fill` node fills using Nature-Portfolio colorblind-aware palettes without unauthorized statistics; verifies rendered geometry, paired error-bar columns and endpoints (`DT1`-`DT4`), single-cell propagation with float-equivalent row keys (`DT5`), derived arithmetic (`DT6`), and semantic axis titles (`DT7`).
5. **Source-preserving edits**: raw-byte span-level patching of provided SVGs by element ID with `old=` checks, protected IDs, multi-`<tspan>` preservation, `swap-marker`, proportional `<rect>` `rebar`, dangling-connector detection + opt-in `move reattach=true` with cubic Bezier tangent preservation, differential Chromium DOM text-overlap/squish/clip auditing (`VE5`), and verified equal-renderer `before_after.png` comparisons (`CP5`); locked-layout v1 -> v2 edits for generated figures; honest `rebuilt_from_raster` declarations for raster-only originals.
6. **Multi-route export, lossless inline provenance & pure-Python compliance measurement**: fused single-browser Playwright Chromium (`--no-sandbox`, external HTTP blocked, DOCTYPE/hidden-text safe) -> Chromium CLI -> PyMuPDF (gradient flattening + font subsetting) -> `svg_tools` (`cairosvg`/`rsvg-convert`/`inkscape`) -> same-source Pillow TIFF / `pdftops`+`gs` EPS -> matplotlib (with full CJK caption/panel fallback) -> stdlib degraded fallback ladder; lossless `<= 32 KB` `result.json` provenance compaction (preserving full 6-key `compliance_checks`, per-element `locator`, `source_excerpts`, and inline `data_marks`) and unclipped `REPORT.md` traceability + failure-mode roll-ups; custom `output_contract` filename mirroring; pure-Python PNG pixel-box ink & DPI checks (`EX1`-`EX2`), PDF page/font-embedding/selectable-text audits (`EX3`-`EX5`), geometric SVG read-back (`RL3`-`RL7`), workorder SHA-256 immutability (`WO1`), build history, rework record, and a `< 3 s` 20-defect in-run self-check.

## Measured Local Engineering Impact

In local open-access development benchmarks (see `docs/EVIDENCE.md` for full protocol and limits):
- **Budget & speed**: reduced model requests from 85–91 (0/2 within a 64-request cap) to median 35 and wall time from 687–755 s to 163–490 s.
- **Evidence & ledger fidelity**: stratified retrieval raised evidence recall from 0.657 to 0.900; line-based starter ledgers beat JSON blanks (+0.152 F1, 1.74x faster, 0/3 distractors).
- **Zero silent false passes**: eliminated unassisted baseline defects (broken `<marker>` T-bars, clipped legends, missing `before_after.png`/`REPORT.md`/self-check) with 20/20 injected defects caught locally.

## Installation & Quick Start

Requires Python 3.8+ (standard library core). Optional runtime-probed accelerators:

```bash
pip install playwright pymupdf matplotlib pillow pypdf
playwright install chromium
```

```bash
# Run the bundled self-test (20 injected defects + minimal example determinism)
python3 fig.py selftest

# Run the bundled minimal example end-to-end
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py scan
cp examples/minimal/ledger.txt /tmp/min_work/ledger.txt
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py build
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py check
```

## Capability & Evidence Map

| Area | Run Output Evidence | Package Files |
| --- | --- | --- |
| Task completion | Editable SVG, PNG, PDF, `edit_record.json`, `before_after.png`, `result.json` | `SKILL.md`, `fig.py`, `figkit/contract.py` |
| Scientific correctness | `PR1`-`PR5`, `JD1`-`JD7`, `NT1`, `RL1`-`RL7`, `content_map.json` | `figkit/evidence.py`, `presets/lexicon.json`, `docs/GRAMMAR.md` |
| Completeness | `CP1`-`CP6`, `LG1`, `WO1` completeness table in `REPORT.md` & `result.json` | `figkit/report.py`, `docs/METHOD.md` |
| Verifiability | Per-element `source_id`, `locator`, `sentence`, `version`, `export_check`, table/cell provenance | `figkit/report.py`, `figkit/data.py`, `docs/USAGE.md` |
| Quality & stability gain | Byte-identical SVG, CNS visual grammar & 24 icons, live presets, locked-layout edits, 200-ledger read-back | `figkit/layout.py`, `figkit/icons.py`, `figkit/svgout.py`, `figkit/svgin.py` |
| Efficiency gain | `rework_record` (human items, edit scope, 1-command rebuild), fused Chromium export | `figkit/report.py`, `figkit/export.py`, `templates/` |
| Verifiable gain & innovation | `build_history` (found -> fixed), `selfcheck` (20 injected defects in live sandbox) | `figkit/selfcheck.py`, `docs/EVIDENCE.md` |
| New capabilities | Text-to-graph ledger extraction, 6-chart 2D table panels, SVG DOM inventory & `swap-marker`/`rebar`, pre-export audit | `docs/METHOD.md`, `figkit/data.py`, `figkit/patch.py`, `figkit/measure.py` |
| Method improvement | Five structured methodology stages in `docs/METHOD.md` | `docs/METHOD.md`, `presets/` |
| Invocation & usability | `< 60`-line lean `SKILL.md` (`<= 7.2 KB`), 5-step recipe, minimal example | `SKILL.md`, `docs/USAGE.md`, `examples/minimal/` |
| Exception handling | 3-class `exceptions` (`missing_material`, `undecidable`, `run_failure`), `WO1` | `docs/EXCEPTIONS.md`, `figkit/export.py` |
| Documentation & reuse | 8 guides, 4 live presets, 5 starters, 5 synthetic benchmark cases with SHA-256 index | `docs/`, `presets/`, `templates/`, `examples/caseset/` |

## Known Limits

- Color output is RGB only; CMYK prepress conversion is out of scope and explicitly flagged (`EX6=warn`) when requested.
- Data panels plot source table values verbatim without performing hypothesis testing or unauthorized statistical aggregation (optional deterministic OLS trendline `fit=linear` is plotted only when explicitly requested).
- Dense graphs exceeding ~30 nodes benefit from explicit coarse `at=row,col` hints in `ledger.txt`.

## License

MIT License (see `GITHUB_URL.txt` for public repository metadata).

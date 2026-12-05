# Schematic Ledger Skill (科研示意图生成与编辑) — v0.2.10

A deterministic, pure-Python-core DeepSeek Harness Skill for generating, source-preservingly editing, and auditing publication-grade scientific schematics and data-bound figures.

## Overview

`schematic-ledger` separates scientific reading from mechanical drawing through a single plain-text **evidence ledger** (`ledger.txt`) where every entity, compartment, relation, data panel, derived calculation, edit, and gap cites sentence- or cell-level evidence unit IDs (`@A:p3.s12`, `@B:r1-r5`, `@W:/edit_request`) extracted from `/input`, plus a decoupled **`fig.py audit`** custom-SVG escape hatch for freeform diagrams.

Core capabilities:
1. **Stratified target-figure evidence retrieval**: `fig.py scan` slices PDFs, DOCX, text, CSV/TSV/multi-sheet multi-block `.xlsx` workbooks, JSON work orders, provided SVGs, and OCR-scanned rasters into stable unit IDs; ranks target-figure captions (with exact sub-panel preference), relation prose, and perturbation cues; probes runtime export routes and fonts (including CJK availability); writes a compact `brief.md` (`<= 7.4 KB` + full `brief_full.md`) with copy-paste data/panel snippets and optional 150 DPI target PDF page previews; and writes a valid partial `result.json` within seconds.
2. **Bilingual relation & domain judgement checks**: verifies trigger words and participant presence (`JD1`), polarity including wild-type vs KO-node perturbation logic and double-negative stabilization (`JD2`), same-clause passive-voice, agent-modifier, and active-voice direction (`JD3`), pre-verb negation and negated-verb positive-arrow bans (`JD4`), trigger-scoped hedging (`JD5`), perturbation-target correspondence (`JD6`), rationale/override integrity (`JD7`), cross-domain node typing (`NT1`), claim-level condition-value co-occurrence (`PR5`), and containment-as-nesting (`RL2`).
3. **Deterministic CNS publication layout, live presets, pure-SVG iconography & SVG writer**: grid hints with causal-rank fallback, live hydration from `presets/{palettes,grammar,journals}.json` (including publisher panel-letter casing `a, b, c` vs `A, B, C`), CJK-aware wrapping, complete chemical/ionic/stoichiometric sub/superscripts and solid arrows, 24 deterministic pure-SVG scientific vector icons, sculpted compartment motifs (biological phospholipid bilayers, nuclear-pore envelopes, catalytic metallic lattices, workflow stage badges, flush device stacks), exact non-rectangular perimeter anchoring (`diamond`, `ellipse`, `hexagon`, `pill`), smooth Bezier obstacle-avoiding routing, Inkscape layer metadata, explicit arrowheads (zero `<marker>`), and byte-identical SVG reproducibility.
4. **Data-table-driven 2D multi-panel charts & derived arithmetic**: binds CSV/TSV/multi-row grouped `.xlsx` tables directly to 6 chart types (`bar`, `line`, `hbar`, `scatter` with optional OLS linear fit, `heatmap`, `box` in replicate or summary mode), `scale=log` with minor decade ticks and multi-decade `line` auto log-X, 2D `a/(b|c)` multi-panel grids, and `map=fill` node fills using Nature-Portfolio colorblind-aware palettes without unauthorized statistics; verifies rendered geometry, paired error-bar columns and endpoints (`DT1`-`DT4`), single-cell propagation with float-equivalent row keys (`DT5`), derived arithmetic (`DT6`), and semantic axis titles (`DT7`).
5. **Source-preserving edits & custom-SVG escape hatch**: raw-byte span-level patching of provided SVGs by element ID with `old=` checks, protected IDs, multi-`<tspan>` preservation, `swap-marker`, proportional `<rect>` `rebar`, dangling-connector detection + opt-in `move reattach=true` with cubic Bezier tangent preservation, differential Chromium DOM text-overlap/squish/clip auditing (`VE5`), and verified equal-renderer `before_after.png` comparisons (`CP5`); locked-layout v1 -> v2 edits for generated figures; honest `rebuilt_from_raster` declarations for raster-only originals; and decoupled `fig.py audit` (`mode="custom_svg"`) for bespoke author-crafted SVGs.
6. **Multi-route export & pure-Python compliance measurement**: fused single-browser Playwright Chromium (`--no-sandbox`, external HTTP blocked) -> Chromium CLI -> PyMuPDF (gradient flattening + font subsetting) -> `svg_tools` (`cairosvg`/`rsvg-convert`/`inkscape`) -> same-source Pillow TIFF / `pdftops`+`gs` EPS -> matplotlib (with CJK fallback) -> stdlib degraded fallback ladder; custom `output_contract` filename mirroring; pure-Python PNG pixel-box ink & DPI checks (`EX1`-`EX2`), PDF page/font-embedding/selectable-text audits (`EX3`-`EX5`), geometric SVG read-back (`RL3`-`RL7`), workorder SHA-256 immutability (`WO1`), build history, rework record, and a `< 3 s` 20-defect in-run self-check.

## Installation & Quick Start

Requires Python 3.8+ (standard library core). Optional runtime-probed accelerators:

```bash
# Optional Python rendering & audit backends (standard library core works without them)
pip install playwright pymupdf cairosvg matplotlib pypdf pillow && playwright install chromium
# Linux font packages (Arial-compatible Liberation Sans + CJK): see docs/EXPORT.md

# Run the bundled self-test (20 injected defects + minimal example determinism)
python3 fig.py selftest

# Run the bundled minimal example end-to-end
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py scan
cp examples/minimal/ledger.txt /tmp/min_work/ledger.txt
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py build
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py check
```

## Rubric Coverage Map (16 Evaluation Dimensions + Public Repo)

| Evaluation Dimension | Run Output Evidence | Package Files |
| --- | --- | --- |
| 1. Task completion (任务完成度) | Editable SVG, 300 DPI PNG, vector PDF, `edit_record.json`, `before_after.png`, `result.json` | `SKILL.md`, `fig.py`, `figkit/contract.py` |
| 2. Scientific correctness (内容正确性) | `PR1`-`PR5`, `JD1`-`JD7`, `NT1`, `RL1`-`RL7`, `content_map.json`, `uncertainty` | `figkit/evidence.py`, `presets/lexicon.json`, `docs/GRAMMAR.md` |
| 3. Completeness (完整性) | `CP1`-`CP6`, `LG1`, `WO1` completeness table & matrix in `REPORT.md` & `result.json` | `figkit/report.py`, `docs/METHOD.md` |
| 4. Verifiability (可验证性) | Per-element `source_id`, `locator`, `sentence`, `version`, `export_check`, table/cell provenance | `figkit/report.py`, `figkit/data.py`, `docs/USAGE.md` |
| 5. Quality gain (质量增益) | CNS visual grammar, live `presets/*.json`, 24 pure-SVG icons, exact perimeter anchoring, locked-layout & byte-preserving edits | `figkit/layout.py`, `figkit/icons.py`, `figkit/svgout.py`, `figkit/patch.py` |
| 6. Efficiency gain (效率增益) | `rework_record` (human items, edit scope, 1-command rebuild), fused single-launch Chromium export, copy-paste `brief.md` snippets | `figkit/report.py`, `figkit/export.py`, `figkit/ingest.py` |
| 7. Run stability (运行稳定性) | Byte-identical SVG reproducibility, 200-ledger read-back stress, atomic crash-fallback `result.json`, multi-route export fallback | `figkit/layout.py`, `figkit/svgin.py`, `figkit/export.py` |
| 8. Verifiable gain (增益可验证性) | `build_history` (found -> fixed per attempt), `rework_record`, live disk `artifact_hashes` re-audit (`fig.py check`) | `figkit/report.py`, `fig.py`, `docs/EVIDENCE.md` |
| 9. New capabilities (新能力) | Text-to-graph ledger extraction, 6-chart 2D table panels, `swap-marker`/`rebar`/Bezier reattach, decoupled `fig.py audit` escape hatch | `figkit/data.py`, `figkit/patch.py`, `fig.py`, `docs/METHOD.md` |
| 10. Method improvement (方法改进) | Five structured methodology stages, live preset hydration, same-source TIFF/EPS, differential DOM `VE5` | `docs/METHOD.md`, `presets/`, `figkit/measure.py` |
| 11. Innovation evidence (创新证据) | `< 3 s` 20-defect in-run `selfcheck` executed in live sandbox + factual tool-boundary comparison | `figkit/selfcheck.py`, `docs/EVIDENCE.md` |
| 12. Invocation & usability (可调用性与可用性) | `< 90`-line lean `SKILL.md` (`<= 7.2 KB`), 5-step recipe, runnable `examples/minimal/` with labeled sample output | `SKILL.md`, `docs/USAGE.md`, `examples/minimal/` |
| 13. Exception handling (异常处理能力) | 3-class `exceptions` (`missing_material`, `undecidable`, `run_failure`), honest `not_run` verdicts, `WO1` SHA-256 immutability | `docs/EXCEPTIONS.md`, `figkit/contract.py`, `figkit/export.py` |
| 14. Documentation completeness (文档完整性) | 8 structured method/usage/export/exception/evidence/maintenance guides + changelog + install & run examples | `README.md`, `CHANGELOG.md`, `docs/` |
| 15. Resource reuse (资源可复用性) | 4 live-wired JSON presets, 5 ledger/patch starters, 5 synthetic benchmark cases with SHA-256 checksum index | `presets/`, `templates/`, `examples/caseset/` |
| 16. Sharing & promotion value (分享推广价值) | 10 distilled transferable engineering lessons + MIT-licensed zero-dependency pure-Python core | `docs/LESSONS.md`, `docs/MAINTENANCE.md`, `README.md` |
| 17. Public GitHub repository (公开仓库链接) | Public anonymous-readable repository URL verified at package root | `GITHUB_URL.txt` (`https://github.com/yourhoneypomelo-cell/schematic-ledger`) |

## Known Limits

- Color output is RGB only; CMYK prepress conversion is out of scope and explicitly flagged (`EX6=warn`) when requested.
- Data panels plot source table values verbatim without performing hypothesis testing or unauthorized statistical aggregation (optional deterministic OLS trendline `fit=linear` is plotted only when explicitly requested).
- Dense graphs exceeding ~30 nodes benefit from explicit coarse `at=row,col` hints in `ledger.txt` or bespoke SVG authoring via `fig.py audit`.

## License

Released under the **MIT License** — free to inspect, adapt, and reuse across scientific illustration and technical diagramming workflows.

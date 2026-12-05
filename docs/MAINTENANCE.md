# Maintenance, Extension & Limits

## Package Structure

- `fig.py`: CLI entry point (`scan`, `find`, `build`, `svg`, `patch`, `audit`, `check`, `selftest`), elapsed-time guidance, and output line caps.
- `figkit/`: 14 single-purpose pure-Python-core modules (`contract`, `ingest`, `evidence`, `ledger`, `layout`, `icons`, `data`, `svgout`, `svgin`, `patch`, `export`, `measure`, `report`, `selfcheck`).
- `presets/`: live-wired declarative JSON configurations (`journals.json`, `palettes.json`, `grammar.json`, `lexicon.json`).
- `templates/`: 5 ready-to-edit starters for mechanism, workflow, structure, chart, and SVG patch tasks.
- `examples/`: `minimal/` runnable walkthrough and `caseset/` synthetic gold-ledger suite.

## Extending Declarative Resources

### Adding Relation Verbs or Bilingual Cues (`presets/lexicon.json`)
- Add English stem prefixes (e.g., `"acetyla"`, `"ubiquitinat"`) or Chinese phrases under `polarity_stems.positive`, `negative`, `binding`, `conversion`, or `containment`.
- Avoid overly broad reporting verbs (`indicate`, `show`, `demonstrate`) in `hedge_cues`, and avoid epigenetic mechanism words (`silencing`) in `perturbation_loss_cues`.
- Run `python fig.py selftest` after any lexicon edit.

### Adding a Journal Preset (`presets/journals.json`)
- Look up official author guidelines directly from the publisher's site before adding any numeric values; never enter widths or DPIs from memory.
- Record `width_mm`, `max_height_mm`, `font`, `min_font_pt`, `min_stroke_pt`, `dpi_raster`, `formats`, `color_mode`, and `source_url`, and update `verified_date`.

### Adding a New Export Route or Compliance Check
- Any new route in `figkit/export.py` MUST pass post-export measurement (`measure_png` / `measure_pdf`) before acceptance and support disabling via `FIG_DISABLE_ROUTES` for Gate F testing.
- Any new compliance check MUST follow the `{id, target, target_source, method, expected, observed, verdict}` schema (`pass | warn | fail | not_run`) and NEVER emit `pass` without running.

## Scope Boundaries & Current Limits

1. **Python compatibility**: core logic runs on Python 3.8+ standard library with zero mandatory third-party dependencies.
2. **Chart types**: data panels support 6 chart types (`bar`, `line`, `hbar`, `scatter` with optional deterministic OLS `fit=linear`, `heatmap`, and `box` in replicate or summary mode), `scale=linear|log` with minor decade ticks, multi-series paired error bars, and 2D multi-panel grid composition (`at=r1-r2,c1-c2`), with full `matplotlib` fallback parity.
3. **Move patches with connectors**: `move` detects and reports dangling connectors (`dangling_connectors`) by default, and supports opt-in byte-preserving `move <id> dx=.. dy=.. reattach=true` (with cubic Bezier `C`/`S` tangent handle shifting) plus `swap-marker` and `rebar`.
4. **Color space**: RGB only; CMYK prepress conversion remains out of scope and is flagged honestly via `EX6=warn`.
5. **Statistical computation**: strictly out of scope; tables are plotted verbatim.

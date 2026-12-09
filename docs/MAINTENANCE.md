# Maintenance, Extension & Limits

## Package Structure

- `fig.py`: CLI entry point (`scan`, `find`, `build`, `svg`, `patch`, `check`, `selftest`), elapsed-time guidance, and output line caps.
- `figkit/`: 14 single-purpose pure-Python-core modules (`contract`, `ingest`, `evidence`, `ledger`, `layout`, `data`, `svgout`, `svgin`, `patch`, `export`, `measure`, `dom_audit`, `report`, `selfcheck`).
- `presets/`: declarative JSON configurations (`journals.json`, `palettes.json`, `grammar.json`, `lexicon.json`).
- `templates/`: 5 ready-to-edit starters (`mechanism`, `workflow`, `structure`, `chart`, and `patch`).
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
2. **Chart types**: data panels support `bar` (single/grouped multi-series), `hbar`, `line`, `scatter` (`fit=ols`, `color_by`), `box` (IQR + raw replicate dots), and `stacked_bar` with `scale=log`, `hline`/`vline`, `sig` brackets, and 2D multi-panel grids.
3. **Move patches with connectors**: `move` supports `reattach=true` (shifting attached line, polyline, and cubic Bezier endpoints while skipping internal group connectors) and detects/reports remaining dangling connectors (`dangling_connectors`).
4. **Color space**: RGB only; CMYK prepress conversion remains out of scope and is flagged honestly via `EX6=warn`.
5. **Statistical inference**: hypothesis testing is out of scope; raw tables are plotted verbatim (with optional descriptive quantiles for `box` and OLS trendline for `scatter fit=ols`).

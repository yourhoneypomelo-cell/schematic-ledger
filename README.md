# Schematic Ledger (`v1.0.0`)

Decoupled scientific figure generation, data-bound chart authoring, byte-preserving SVG editing, and renderer-agnostic compliance verification toolkit for DeepSeek Harness and CLI workflows.

## Architecture ("Author Free, Verify Hard")

Instead of forcing scientific illustrations into a closed box-grid DSL, `v1.0.0` separates **free publication authoring** from **strict independent verification**:

1. **Evidence Ingestion (`figkit/ingest.py`, `figkit/tableio.py`)**: Extracts normalized, stable-ID sentence units (`A:p<page>.s<idx>` / `T:s<idx>`), multi-block Excel/CSV/JSON tables (`B:r<row>`), work-order JSON pointers (`W:/...`), provided-SVG inventories (`S:#<id>`), and bounded-DPI PDF page/figure crops into `/app/work/brief.md` and `evidence_units.json`.
2. **Composable Authoring (`figkit/svgkit.py`, `figkit/plotkit.py`)**:
   - `svgkit.Canvas`: Free-coordinate layered SVG authoring with Inkscape semantic layers, Arial/Liberation sans-serif typography, chemical/unit `<tspan>` sub/superscripts protecting gene/residue IDs, exact perimeter-anchored connectors, domain-native primitives (`compartment`, `lattice_slab`, `nanoparticle`, `molecule`, `membrane_bilayer`, `dna_promoter`, `callout_card`, `embed_svg`), data-driven legends (zero phantom badges), and automatic `claims.json` export.
   - `plotkit`: Native editable-vector Matplotlib (`svg.fonttype='none'`, `pdf.fonttype=42`) chart builders (`plot_bar`, `plot_lines`, `plot_box_swarm`) plus direct Matplotlib axes hooks (`save_chart_svg`), injecting `data-mark`/`data-value`/`data-err`/`data-row`/`data-source` onto SVG groups and supporting automatic `FIG_DATA_OVERRIDE` `v2_data_update` re-execution.
   - `fallback_grid.py`: Compact `ledger.txt` emergency/compatibility builder (`fig.py build`) for rapid fallback under tight time budgets.
3. **Byte-Preserving SVG Editing (`figkit/svgin.py`, `figkit/patch.py`)**: Raw-span in-place edits (`set` with optional `fit=shrink`, `style`, `style-rule`, `attr`, explicit opt-in `move reattach=true` and `swap-marker sync-color=true`, `rebar`, `add-box`, `add-arrow`, `remove`) with `ET.canonicalize()` protected-ID C14N hashing.
4. **Universal Verification & Multi-Route Export (`figkit/verify.py`, `figkit/dom_audit.py`, `figkit/export.py`, `figkit/measure.py`, `figkit/selfcheck.py`)**:
   - Single-pass Chromium `getScreenCTM()` layout/overlap/port/marker audit with pure-Python XML fallback (`0 not_run`).
   - 16 crisp full-schema checks (`PR1`, `PR2`, `JD1`, `RL1`, `CP1`, `DT1`, `DT2`, `ED1`, `LY1`, `LG1`, `EX1`, `WO1`, `CT1`-`CT3`, `SC1`) keeping `result.json <= 32 KB` with unclipped `content_map` and `REPORT.md <= 120` lines.
   - Multi-route export ladder (Playwright Chromium -> Chromium CLI -> CairoSVG/`rsvg-convert` (`svg_tools`, when `<marker>` is present) -> PyMuPDF -> generic SVG-driven Matplotlib renderer -> pure-Python stdlib fallback) plus same-DPI `before_after.png` and `difference.png`.

## Quick Start

```bash
python3 fig.py scan --input /input --work /app/work --out /app/output
# Write /app/work/draw_figure.py (or /app/work/patch.txt) and execute:
python3 /app/work/draw_figure.py
python3 fig.py verify /app/output/figure.svg --script /app/work/draw_figure.py
# Or for provided-SVG edits:
python3 fig.py patch /app/work/patch.txt
# Run fast 15-defect verification self-check (< 1 s):
python3 fig.py selftest
```

## Repository Layout

- `SKILL.md`: Concise agent workflow, verbatim verification standard, and copy-pasteable API card.
- `fig.py`: Thin CLI router (`scan`, `find`, `verify`, `patch`, `build`, `check`, `selftest`).
- `figkit/`: Core Python 3.8+ modules (`__init__`, `contract`, `ingest`, `tableio`, `svgkit`, `plotkit`, `svgin`, `patch`, `dom_audit`, `measure`, `export`, `verify`, `fallback_grid`, `selfcheck`).
- `presets/`: Publisher width/font presets (`journals.json`), colorblind-safe palettes (`palettes.json`), visual grammar (`grammar.json`), and bilingual scientific lexicon (`lexicon.json`).
- `templates/`: Runnable starters (`draw_schematic.py`, `draw_chart.py`, `svg.patch.txt`).
- `docs/`: Methodology, usage, visual grammar, export ladder, exceptions, evidence, maintenance, and lessons learned.
- `examples/`: Deterministic minimal example and 5-case synthetic verification set (`INDEX.md` SHA-256).

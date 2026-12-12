---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Scientific Figure Generation & Verification Skill

Turns `/input` into publication-grade editable SVG, high-DPI PNG/PDF/TIFF/EPS, byte-preserving SVG edits, and `result.json`. CLI: `python3 /skills/weekly-skill/fig.py` (fallback: dir of `SKILL.md`; `python` on Windows).

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## 4-Step Workflow & Time Discipline
1. **Scan**: run `python3 /skills/weekly-skill/fig.py scan`, read `/app/work/brief.md` (work order, ranked evidence IDs, PDF/Excel tables, SVG selectors; full dump in `brief_full.md`, crops in `source_pages/`). Use `fig.py find TERMS` for extra details.
2. **Author & verify fast (1st `fig.py verify` before Step 20 / 360 s)**:
   - **From-scratch schematic / mechanism / workflow / structure / chart**: write `/app/work/draw_figure.py` using `figkit.svgkit.Canvas` + `figkit.plotkit` (editable-vector Matplotlib `svg.fonttype='none'`), run -> `/app/output/figure.svg` + `figure.claims.json`. Keep each file `<= 120` lines; **NEVER render panel/preview PNGs in `/app/work/` (`rsvg-convert`/`cairosvg`) before running `fig.py verify`**. Fallback if `elapsed > 540 s`: `fig.py build /app/work/ledger.txt`.
   - **Provided-SVG edit**: write `/app/work/patch.txt` covering every `W:/required_edits` with `@<src>,W:/required_edits` (supports `#id`, parent `<g id>`, `text:"exact" [match="matrix(...)"]`, `path:/i/j`), then run `python3 /skills/weekly-skill/fig.py patch /app/work/patch.txt`.
3. **Verify & export**: run `python3 /skills/weekly-skill/fig.py verify /app/output/figure.svg --script /app/work/draw_figure.py` (or `fig.py check`). Fix every printed `FAIL` until `fail=0`.
4. **Visual audit & stop (<=1 polish pass)**: inspect `/app/output/figure.png` (and `versions/before_after.png` if present) ONCE for: (a) zero overlap/clipping, (b) exact polarity, direction, chemical scripts, units, (c) exact data, error bars, scales, v2 captions, (d) clean contrast. Re-run `fig.py check` once if edited; NEVER overwrite `before_after.png` via `rsvg-convert`/Playwright after `verify`; on `HARD STOP` (`>=600 s` or 2nd `READY`) or clean PNG, STOP immediately with zero extra tool calls.

## Composable Authoring Essentials (`docs/API_CARD.md`)
- **Units**: `Canvas(width_mm, height_mm)` is in **mm**; all drawing coords (`x, y, w, h`) are in **pt** (`1 mm = 2.83465 pt`; read `cv.w`, `cv.h`; e.g. `57 mm = 161.6 pt`, `89 mm = 252.3 pt`, `180 mm = 510.2 pt`).
```python
import sys; sys.path.insert(0, "/skills/weekly-skill")
from figkit.svgkit import Canvas
from figkit.plotkit import load_plot_table, plot_bar, plot_lines, plot_box_swarm, save_chart_svg
cv = Canvas(180, 115, title="Title", kind="mechanism", journal="nature", caption="...", caption_sources="A:p1.s1")
cv.compartment("nuc", "Nucleus", 18, 28, 220, 140, style="nucleus", sources="A:p1.s1")
cv.node("A", "Kinase A", 36, 62, 86, 32, kind="kinase", shape="pill", ptm="P", parent="nuc", sources="A:p1.s1")
cv.node("B", "Factor B", 142, 62, 86, 32, kind="tf", parent="nuc", sources="A:p1.s1")
cv.arrow("A", "B", op="->", label="activates", basis="direct", cond="stress", sources="A:p1.s1")
tbl, ovs = load_plot_table("data.xlsx", sheet="S1", cols="A:C", key_col="Sample")
mf = plot_bar(tbl, "Sample", "Metric", "/app/work/panel_b.svg", err_col="Metric_sd", overrides_applied=ovs, work_dir="/app/work")
cv.embed_svg("/app/work/panel_b.svg", 260, 26, 235, 165, panel_id="b", data_meta=mf); cv.legend(18, 200); cv.save("/app/output/figure.svg")
```
- **Relation rules**: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next | `..>` hedged | `<->` mutual. Loss perturbation raising target => `-|`, lowering => `->` (`basis="perturbation"`). Speculative => `basis="hedged"` (dashed). Containment => nest with `parent=`, never an edge.
- **Data edits & comparisons**: never clone tables; `verify --script` re-runs with `FIG_DATA_OVERRIDE` -> `versions/v2_data_update.svg` + `before_after.png` + `difference.png` (for any two SVGs, run `fig.py compare v1.svg v2.svg`). Use `cv.add_calc(...)` for derived deltas and `cv.add_gap("missing"|"conflict", ...)` for honest partial status.

## Guardrails & Reference Docs
- Never invent citations, numbers, or data; never skip `fig.py verify` / `fig.py check`; never read `figkit/*.py`.
- Quick reference (1 read, <4 KB): `docs/API_CARD.md` | Full docs: `docs/{USAGE,METHOD,GRAMMAR,EXPORT,EXCEPTIONS,EVIDENCE,MAINTENANCE,LESSONS}.md` | Starters: `templates/{draw_schematic.py,draw_chart.py,svg.patch.txt}`

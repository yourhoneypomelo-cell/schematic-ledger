---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Deterministic pipeline turning `/input` material into an evidence-grounded editable SVG, 300 DPI PNG, embedded-font PDF, source-preserving edits, and `result.json`. Scripts live at `/skills/weekly-skill/fig.py` (fallback: the folder holding this `SKILL.md`; use `python3` on Linux, `python` on Windows). Every check runs in code; if an image-reading tool is available, inspect `/app/output/figure.png` (and `before_after.png`) once after `fig.py check`.

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## Execution Discipline (Quality First, Safely Within 64-Request / 900 s Cap)
- **Start with `fig.py scan`**, then read `/app/work/brief.md` (task, work order, Excel/table block previews with cell coordinates, SVG IDs, ranked PDF sentences). Run `fig.py find TERMS` for any required entity, perturbation outcome, compartment, or condition missing from `brief.md`.
- **Verify source tables BEFORE binding**: for multi-block or multi-row `.xlsx` sheets, verify worksheet, `cols="A:C"`, row key, value column(s), and **paired error column(s)** from `brief.md` — never mix columns across series or blocks.
- **Keep grids compact (`<= 4` cols double-column, `<= 2` single-column)** for `>= 6.0 pt` printed font (`LY6`), zero orphan nodes (`LY8`), zero header crossings (`LY9`), and clean arrowheads (`LY10`).
- **Direct authoring & zero input tampering**: NEVER edit `/input` or `/skills` files (`WO1` audits SHA-256). Do NOT read `figkit/*.py` or `examples/` before your first build, and do NOT spend a long reasoning turn hand-optimizing coordinates (auto-layout routes from coarse `at=row,col` hints). Write ONE complete `/app/work/ledger.txt` (or `/app/work/patch.txt`) and run `fig.py build` / `patch`, which prints every `FAIL` and fix hint.

## 5-Step Workflow
1. **Scan**: `python3 /skills/weekly-skill/fig.py scan` *(then read `/app/work/brief.md`)*.
2. **Lookup**: `python3 /skills/weekly-skill/fig.py find TERMS` for any missing entity, perturbation, compartment, or condition-value pair.
3. **Author ONE file**: write `/app/work/ledger.txt` (with `caption` including `"not to scale"` when `scale=none`; add `edit` ONLY for schematic v1->v2 node edits) OR `/app/work/patch.txt` (provided SVG covering every item in `W:/required_edits`) with `@<unit_id>` citations. **Numeric table edits in `W:/edit_request` run AUTOMATICALLY in `fig.py build` (`v2_data_update.svg` + `before_after.png`) — do NOT write an `edit` line or edit `/input` tables.** *(For raster-only originals, author `ledger.txt` normally — `build` logs `raster_rebuild`.)*
4. **Build/patch & fix EVERY failure**: run `python3 /skills/weekly-skill/fig.py build` *(or `patch`)*. While `Elapsed < 660 s`, fix any `FAIL`, `UNMET`, `LEDGER_ERRORS`, `ATTENTION`, dropped element (`RL6`), node-type (`NT1`), perturbation (`JD6`), edit (`CP5`), error-bar/row (`DT4`/`DT5`), or layout/height defect (`LY1`/`LY6`/`EX3`) until `fail=0`.
5. **Final audit & deliver**: run `python3 /skills/weekly-skill/fig.py check`; confirm `READY_TO_FINISH` (`fail=0`, `status=complete`; `partial` is valid when `gap missing` is required). If an image-reading tool is available, inspect `/app/output/figure.png` (and `before_after.png`) once and fix any layout, typography, or scientific defect; if image viewing is unavailable/unsupported, deliver immediately without writing custom Python/PIL/OCR scripts.

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group   <id> "Label" [style=membrane] at=1-2,1-3 @<unit_id>` *(join via `in=<gid>`)*
- `node    <id> "Label" type=entity|protein|kinase|enzyme|drug|ligand|gene|process|catalyst|intermediate|condition|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<1-2 words from sentence>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge|perturbation] @<unit_id>`
- Operators: `->` activates | `-|` inhibits | `--` binds | `=>` converts/transfers/next | `..>` hedged | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] [cols="A:C"] [block="Panel B"] key="<col>" value="<c1,c2>" [err="<e1,e2>"] unit="<u_str>" map=fill legend="..."`
- `panel   b chart=bar|line|hbar|scatter|heatmap|box data=<id> x="<col>" y="<c1,c2>" [err="<e1,e2>"] [scale=log] [fit=linear] [at=2,1-2] unit="<u_str>" [xlabel="..."] [ylabel="..."] title="..." @B:r1-rN` *(quote multi-series `y="c1,c2"`; use `at=row,col-col` for 2D grids; fold `>=6`-stage workflows into a 2-row snake to keep PDF `<= max_height_mm`; optional `shape=`/`ptm=`/`icon=` in `docs/GRAMMAR.md` only if needed)*
- `calc    <id> op=diff|ratio|fold|pct_change a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<src1>,<src2>`
- `caption "Text ... Schematic, not to scale." @<unit_id>` | `edit rename|recolor|retype|relabel <id> "new" @W:/edit_request` | `gap missing|conflict about=<id> note="reason" @<id1>,<id2>`
- **Modeling, language & scale**: cover every required entity/relation; preserve Chinese/bilingual labels when the work order is in Chinese. Use concise noun-phrase labels (formulas, ions, `_{sub}`, `^{sup}`, inline `->` auto-format) and discipline-appropriate types (never tag inorganic/metal sites as `protein`). When an abnormal excess/condition of X inhibits Y while normal X produces Y, create a separate `type=condition` node for `-|`. For `>10:1` thickness stacks, use `scale=none`, label thicknesses, and state `"not to scale"` in `caption`.

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> <id2> ...` *(patch ONLY requested edits unless extras are permitted)*
- `set <id> old="<exact_old>" new="<new_text>" @<src>,W:/required_edits` | `style <id> fill=#HEX [stroke=#HEX] @<src>,W:/required_edits` | `move <id> dx=10 dy=0 @W:/...` | `add <new_id> tag=text text="..." x=10 y=20 @W:/...`

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when the cited passage confirms it directly; judge `direct` vs `hedged` strictly from citations.
- `perturbation`: solid edge; for a **wild-type** source, **loss** (KO/KD/depletion/inhibitor) raising target => `-|`, lowering target => `->` (**gain** keeps direction); if the source node **itself** is a KO/drug/inhibitor node, keep its direct observed polarity. Set `verb=` to the **observed change word** and write `why="..."` naming **what was perturbed and the measured outcome**.
- `hedged`: dashed stroke logged in `uncertainty`; preserve polarity (`-| basis=hedged`, `-> basis=hedged`, `=> basis=hedged`), or `..>` if unspecified.
- `figure` / `workorder`: solid edge grounded in figure caption/label or work order (`W:/...`).
- **Negation & containment**: NEVER draw `->` or `=>` with a negated verb (`does not induce`, `cannot`, `does not impair`; `JD4` fails) — use `-|` for true inhibition or note negative controls in `caption`. NEVER draw "located in / part of / subunit of" as an edge; use `in=<group_id>`.

## Hard Rules & Exception Actions
- Every name, number, unit, and paired operating condition MUST co-occur in the same source sentence/row (`PR1`-`PR5`) or `calc` (`DT6`). Never swap conditions, mix error columns, invent citations/stats, or deliver a plan instead of files.
- **Missing/unreadable**: `gap missing` -> `exceptions.missing_material`, status `partial`. **Contradiction**: `gap conflict` -> `exceptions.undecidable`.
- **Missing font / export fail**: auto fallback (`FN1=warn`, Playwright -> Chromium CLI -> PyMuPDF -> matplotlib -> stdlib -> SVG-only).
- **Time budget**: `< 420 s`: fix warnings if needed; `420-660 s`: fix `FAIL` only; `>= 660 s`: run `fig.py check` now.

## On-Demand Reference Docs (Read ONLY If Troubleshooting an Error)
- `docs/USAGE.md` | `docs/METHOD.md` | `docs/GRAMMAR.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `docs/MAINTENANCE.md` | `docs/LESSONS.md`

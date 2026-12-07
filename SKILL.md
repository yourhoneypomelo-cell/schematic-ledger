---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Deterministic pipeline turning `/input` into evidence-grounded editable SVG, 300 DPI PNG, embedded-font PDF, source-preserving edits, and `result.json`. CLI: `/skills/weekly-skill/fig.py` (`python3` Linux / `python` Windows). Inspect `/app/output/figure.png` after `fig.py check` when available.

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## 5-Step Workflow (Quality First, Within 64-Request / 900 s Cap)
1. **Scan**: run `python3 /skills/weekly-skill/fig.py scan`, then read `/app/work/brief.md` (work order, ranked Excel blocks, SVG IDs, evidence; full dump `brief_full.md`, crops `source_pages/`, `/input/task.md` if clipped). Do NOT read `figkit/*.py` or `examples/`.
2. **Lookup & tables**: run `python3 /skills/weekly-skill/fig.py find TERMS` for missing facts. On multi-block `.xlsx`, verify sheet, `cols="A:C"`, header row, exact row key, value column, and **paired error column**; never mix blocks.
3. **Author concisely**: draft `/app/work/ledger.txt` (`<= 4` cols double / `<= 2` single for `>= 5.0 pt` font, `0` orphans/header crossings; add `edit` ONLY for schematic node edits; numeric `W:/edit_request` runs auto; `"not to scale"` in `caption` when `scale=none`) OR `/app/work/patch.txt` (every `W:/required_edits` item) with `@` citations. Keep reasoning concise per turn (`< 16,384` `max-tokens`).
4. **Build/patch & fix ALL failures**: run `python3 /skills/weekly-skill/fig.py build` (or `patch`). While any `FAIL`, `UNMET`, `PARSE_ERRORS`, `LEDGER_ERRORS`, `RL6`, `CP5`, `DT4`, `DT5`, `LY6`, or `EX3` remains and `Elapsed < 660 s`, fix until `fail=0`.
   - **Optional Refine (Narrow Opt-In)**: standard workflows, charts, and simple patches **skip `refine`**. ONLY for complex mechanisms/structures needing bespoke geometry beyond grid boxes (after `build fail=0`, `< 480 s`, max 2 tries) or complex provided-SVG edits (`--mode patch`), write `/app/work/refined.svg` and run `fig.py inspect` / `fig.py refine /app/work/refined.svg` (auto-rollback keeps `v1_base` on regression; never edit `/app/output/figure.svg` directly or alter `<g id="panel-*">` without `--data-script`).
5. **Audit & deliver**: run `python3 /skills/weekly-skill/fig.py check`; confirm `READY_TO_FINISH` (`fail=0`, `status=complete`, `CT1`-`CT3` + 20-defect selfcheck). Inspect `/app/output/figure.png` (and `before_after.png`) when `read_image` is available; if unavailable after `READY_TO_FINISH`, deliver without ad-hoc OCR/PIL scripts.

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [journal=<preset>] [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group   <id> "Label" [in=<pgid>] at=1-2,1-3 @<unit_id>`
- `node    <id> "Label" type=protein|kinase|drug|ligand|gene|entity|catalyst|material|site|condition|pathway|metric|process|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<word>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge|perturbation] @<unit_id>`
- Ops: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next | `..>` hedged | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] [cols="A:C"] [block="Panel B"] key=<col> value=<col> [err=<err_col>] unit="<u>" map=fill legend="..."`
- `panel   b chart=bar|line data=<id> x=<col> y="<c1[,c2]>" [err=<err_col>] [xlabel="..."] [ylabel="..."] unit="<u>" title="..." @B:r1-rN`
- `calc    <id> op=diff|ratio|fold|pct_change|pct_decrease|pp a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<s1>,<s2>`
- `caption "Text ... Schematic, not to scale." @<unit_id>`
- `edit    rename|recolor|retype|relabel <id> "new_value" @W:/edit_request`
- `gap     missing|conflict about=<id> note="reason" @<id1>,<id2>`
- **Modeling**: concise noun-phrase labels (not sentences); model excess inhibiting Y as a condition node; for >10:1 stacks use `scale=none`, explicit thicknesses, and `"not to scale"`.

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> <id2> ...`
- `set   <id> old="<exact_old>" new="<new_text>" [reason="..."] @<src>,W:/required_edits`
- `style <id> fill=#HEX [stroke=#HEX]` | `attr <id> k=v` | `move <id> dx=10 dy=0` | `add <new_id> tag=text text="..." x=10 y=20` | `remove <id>` `@<src>,W:/required_edits` (non-text IDs in `svg_inventory.json`)

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when the cited sentence states the relation directly.
- `perturbation`: solid edge; **loss** of source (KO/KD/deletion/inhibitor) raising target => `-|`, lowering target => `->`; **gain** keeps direction. Set `verb=` to observed change word and `why="..."` naming **both what was perturbed and what outcome was measured**.
- `hedged`: dashed stroke logged in `uncertainty`. Preserve known polarity: `-| basis=hedged`, `-> basis=hedged`, `=> basis=hedged` (legend matches dashed encoding); `..>` when polarity is unspecified.
- `figure` / `workorder`: solid edge grounded in caption/label or work order (`W:/...`).
- **Containment**: NEVER draw "located in / part of / subunit of" as an edge; use `in=<group_id>`.

## Hard Rules & Exceptions
- Names, numbers, units, and conditions MUST co-occur in the same source sentence/row (`PR1`-`PR5`) or `calc` (`DT6`). Never swap conditions, mix error cols, invent citations, or deliver plans instead of files.
- `gap missing` -> `missing_material` (`partial`); `gap conflict` -> `undecidable`.
- Fallback ladder (`FN1=warn`): Chromium -> CLI -> CairoSVG/rsvg -> PyMuPDF -> matplotlib -> stdlib -> SVG-only.
- Budget: `<420 s`: fix warns; `420-660 s`: fix `FAIL` only; `>=660 s`: run `fig.py check`.

## On-Demand Docs (Read ONLY When Troubleshooting)
- `docs/USAGE.md` | `docs/METHOD.md` | `docs/GRAMMAR.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `docs/MAINTENANCE.md` | `docs/LESSONS.md` | `templates/chart.ledger.txt`

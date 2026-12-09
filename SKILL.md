---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Turns `/input` into evidence-grounded editable SVG, 300 DPI PNG, PDF, source-preserving edits, and `result.json`. Scripts: `/skills/weekly-skill/fig.py` (fallback: dir of `SKILL.md`; `python3` Linux, `python` Windows). Inspect `/app/output/figure.png` (and `before_after.png`) after `fig.py check` if an image inspection tool exists.

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## Execution Discipline (Quality First, Within 64-Request / 900 s Cap)
- **Start with `fig.py scan`**, then read `/app/work/brief.md` (work order, Excel blocks, SVG IDs, ranked sentences; full `brief_full.md`, `source_pages/`); run `fig.py find TERMS` as needed.
- **Verify tables first**: on multi-block `.xlsx`, check sheet, block (`cols="A:C"`), header row, exact row key, value col, and **paired error col**; never mix blocks.
- **Compact grids**: `<= 4` cols (double) / `<= 2` cols (single) for `>= 6.0 pt` printed font (`LY6`), 0 orphans (`LY8`), 0 header hits (`LY9`), clean arrowheads (`LY10`).
- **Zero source-code detour**: write `ledger.txt`/`patch.txt` from Syntax Card & build (`<= req 14`); NEVER read `figkit/*.py`, `docs/`, `examples/` before build. Fix `FAIL`/`UNMET`, run `fig.py check` (`CT1`-`CT3` + 20-defect `selfcheck`), list unmet items.

## 5-Step Workflow
1. **Scan**: `python3 /skills/weekly-skill/fig.py scan`, read `/app/work/brief.md`.
2. **Lookup**: `python3 /skills/weekly-skill/fig.py find TERMS` for missing facts (`source_pages/` if unclear).
3. **Author ONE complete file** in a single turn: write `/app/work/ledger.txt` (add `edit` ONLY for schematic node edits; numeric `W:/edit_request` auto-runs `v2_data_update.svg`, never clone tables; `"not to scale"` in `caption` if `scale=none`) or `/app/work/patch.txt` (all `W:/required_edits`) with `@` citations.
4. **Build/patch & fix ALL failures**: run `python3 /skills/weekly-skill/fig.py build` (or `patch`). While any `FAIL`, `UNMET`, `PARSE_ERRORS`, `LEDGER_ERRORS`, `CP1`, `RL6`, `CP5`, `DT4`, `DT5`, `LY6`, or `EX3` remains (`Elapsed < 660 s`), fix and re-run until `fail=0`.
5. **Audit, inspect & deliver**: run `python3 /skills/weekly-skill/fig.py check`; confirm `READY_TO_FINISH` (`complete`, `fail=0`) or `READY_PARTIAL` (`gap missing` only — never claim complete). Inspect `/app/output/figure.png` (and `before_after.png`) if an image inspection tool exists and fix defects. Once verified, deliver immediately — no ad-hoc scripts.

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [journal=<preset>] [width_mm=180] [panels="a/(b|c)"] font=Arial title="..." scale=none|proportional`
- `group   <id> "Label" [in=<pgid>] [style=bilayer|nucleus|slab] at=1-2,1-3 @<unit_id>`
- `node    <id> "Label" type=protein|kinase|drug|ligand|gene|entity|catalyst|material|process|layer|output [shape=pill|ellipse|diamond|hexagon] [ptm="P"] [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="a"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<word>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge|perturbation] @<unit_id>`
- Ops: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next | `..>` hedged | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] [cols="A:C"] [block="Panel B"] key=<col> value=<col> [err=<err_col>] unit="<u>" [map=fill] legend="..."`
- `panel   b chart=bar|hbar|line|scatter|box|stacked_bar data=<id> x=<col> y="<c1[,c2]>" [err=<e>] [scale=log] [fit=ols] [color_by=<c>] [hline="v:lbl"] [vline="v:lbl"] [sig="A:B:***"] [xlabel=".."] [ylabel=".."] unit="<u>" @B:r1-rN`
- `calc    <id> op=diff|ratio|fold|pct_change|pct_decrease|pp a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<s1>,<s2>`
- `caption "Text ... Schematic, not to scale." @<unit_id>`
- `edit    rename|recolor|retype|relabel <id> "new_value" @W:/edit_request`
- `gap     missing|conflict about=<id> note="reason" @<id1>,<id2>`
- **Modeling**: concise labels; model excess inhibiting Y as a condition node (not `-|` on X); `>10:1` stacks use `scale=none` + `"not to scale"`.

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> <id2> ...`
- `set <id> old="<exact_old>" new="<new_text>"` | `add-box <id> text=".." x=10 y=20 [w=90 h=34 shape=pill]` | `add-arrow <id> from=<a> to=<b> op=->|-|` | `remove <id>` `@<src>,W:/required_edits`
- `style <id> fill=#HEX [stroke=#HEX]` | `style-rule .cls fill=#HEX` | `attr <id> k=v` | `move <id> dx=10 dy=0 [reattach=true]` | `swap-marker <id> [from=#a to=#b sync-color=true]` | `rebar <id> ticks="0:0,1:1" value=V` `@<src>,W:/required_edits` (non-text IDs in `svg_inventory.json`)

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when cited sentence states relation directly.
- `perturbation`: solid; **loss** (KO/KD/del/inhibitor) raising target => `-|`, lowering => `->`; **gain** keeps sign. Set `verb=` to observed change and `why="..."` naming **perturbed entity and measured outcome**.
- `hedged`: dashed stroke in `uncertainty`. Keep known polarity (`-|`, `->`, `=>` with `basis=hedged`; legend matches dashes); `..>` if unspecified.
- `figure` / `workorder`: solid edge grounded in caption/label or work order (`W:/...`).
- **Containment**: NEVER draw "located in / part of / subunit of" as an edge; use `in=<group_id>`.

## Hard Rules & Exceptions
- Names, numbers, units, and paired conditions MUST co-occur in one source sentence/row (`PR1`-`PR5`) or `calc` (`DT6`). Never swap conditions, mix error cols, invent data/citations, or deliver a plan instead of files.
- `gap missing` -> `exceptions.missing_material` (`partial`); `gap conflict` -> `exceptions.undecidable`.
- Fallback (`FN1=warn`): Chromium -> CLI -> CairoSVG/rsvg -> PyMuPDF -> matplotlib -> stdlib -> SVG-only.
- Budget: `<420 s`: fix warnings; `420-660 s`: fix `FAIL` only; `>=660 s`: run `fig.py check`.

## On-Demand Docs (Troubleshooting Only)
- `docs/{USAGE,METHOD,GRAMMAR,EXPORT,EXCEPTIONS,EVIDENCE,MAINTENANCE,LESSONS}.md` | `templates/chart.ledger.txt`

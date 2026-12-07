---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Deterministic pipeline turning `/input` into an evidence-grounded editable SVG, 300 DPI PNG, embedded-font PDF, source-preserving edits, and `result.json`. Scripts: `/skills/weekly-skill/fig.py` (fallback: dir of `SKILL.md`; `python3` Linux, `python` Windows). Inspect `/app/output/figure.png` (and `before_after.png`) after `fig.py check` if an image tool exists.

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## Execution Discipline (Quality First, Within 64-Request / 900 s Cap)
- **Start with `fig.py scan`**, then read `/app/work/brief.md` (work order, Excel blocks, SVG IDs, ranked sentences; full dump `brief_full.md`, crops `source_pages/`). Run `fig.py find TERMS` for missing items.
- **Verify tables first**: on multi-block `.xlsx`, verify sheet, block (`cols="A:C"`), local header row, exact row key, value column, and **paired error column**; never mix series/blocks.
- **Compact grids**: `<= 4` cols (double) / `<= 2` cols (single) so printed PDF keeps `>= 6.0 pt` font (`LY6`), 0 orphans (`LY8`), 0 header crossings (`LY9`), clean arrowheads (`LY10`).
- **Zero source-code detour**: author `ledger.txt`/`patch.txt` from the Syntax Card and run `fig.py build`/`patch`. Do NOT read `figkit/*.py` or `examples/` beforehand; fix every `FAIL`/`UNMET`, run `fig.py check` (disk audit + `CT1`-`CT3` + 20-defect `selfcheck`), and list unmet items.

## 5-Step Workflow
1. **Scan**: `python3 /skills/weekly-skill/fig.py scan`, read `/app/work/brief.md` (read `/input/task.md` if clipped).
2. **Lookup**: `python3 /skills/weekly-skill/fig.py find TERMS` for missing entities/conditions (`source_pages/` crops only if unclear).
3. **Author ONE complete file**: write `/app/work/ledger.txt` (add `edit` ONLY for schematic node edits; numeric `W:/edit_request` runs automatically; `"not to scale"` in `caption` when `scale=none`) OR `/app/work/patch.txt` (every `W:/required_edits` item) with `@` citations.
4. **Build/patch & fix ALL failures**: run `python3 /skills/weekly-skill/fig.py build` (or `patch`). While any `FAIL`, `UNMET`, `LEDGER_ERRORS`, `RL6`, `CP5`, `DT4`, `DT5`, `LY6`, or `EX3` remains and `Elapsed < 660 s`, fix and re-run until `fail=0`.
5. **Audit, inspect & deliver**: run `python3 /skills/weekly-skill/fig.py check`; confirm `READY_TO_FINISH` (`fail=0`, `status=complete`). Inspect `/app/output/figure.png` (and `before_after.png`) if an image tool exists and fix defects. Once verified, deliver immediately — do NOT write extra custom OCR or ad-hoc verification scripts.

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [journal=<preset>] [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group   <id> "Label" at=1-2,1-3 @<unit_id>`
- `node    <id> "Label" type=protein|kinase|drug|ligand|gene|process|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<word>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge|perturbation] @<unit_id>`
- Ops: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next | `..>` hedged | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] [cols="A:C"] [block="Panel B"] key=<col> value=<col> [err=<err_col>] unit="<u>" map=fill legend="..."`
- `panel   b chart=bar|line data=<id> x=<col> y="<c1[,c2]>" [err=<err_col>] [xlabel="..."] [ylabel="..."] unit="<u>" title="..." @B:r1-rN`
- `calc    <id> op=diff|ratio|fold|pct_change|pct_decrease|pp a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<s1>,<s2>`
- `caption "Text ... Schematic, not to scale." @<unit_id>`
- `edit    rename|recolor|retype|relabel <id> "new_value" @W:/edit_request`
- `gap     missing|conflict about=<id> note="reason" @<id1>,<id2>`
- **Modeling**: concise noun-phrase node labels (not sentences); model abnormal excess inhibiting Y as a separate condition node instead of `-|` on active X; for >10:1 structure stacks use `scale=none` with explicit thicknesses and `"not to scale"`.

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> ...` | `set <id> old="<old>" new="<new>" @<src>,W:/required_edits` | `remove <id>`
- `style <id> fill=#HEX [stroke=#HEX]` | `attr <id> k=v` | `add <id> tag=text text="..." x=10 y=20`
- `move <id> dx=10 dy=0 [reattach=true]` | `swap-marker <id>` | `rebar <id> from=V0 to=V1 [axis=y|x] [baseline=PX]` (`svg_inventory.json`)

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when the cited sentence states the relation directly.
- `perturbation`: solid edge; **loss** of source (KO/KD/deletion/inhibitor) raising target => `-|`, lowering target => `->`; **gain** keeps direction. Set `verb=` to observed change word and `why="..."` naming **both what was perturbed and what outcome was measured**.
- `hedged`: dashed stroke logged in `uncertainty`. Preserve known polarity: `-| basis=hedged`, `-> basis=hedged`, `=> basis=hedged` (legend matches dashed encoding); `..>` when polarity is unspecified.
- `figure` / `workorder`: solid edge grounded in caption/label or work order (`W:/...`).
- **Containment**: NEVER draw "located in / part of / subunit of" as an edge; use `in=<group_id>`.

## Hard Rules & Exceptions
- Names, numbers, units, and paired conditions MUST co-occur in the same source sentence/row (`PR1`-`PR5`) or `calc` (`DT6`). Never swap conditions, mix error columns, invent data/citations, or deliver a plan instead of files.
- `gap missing` -> `exceptions.missing_material` (`partial`); `gap conflict` -> `exceptions.undecidable`.
- Fallback ladder (`FN1=warn`): Chromium -> Chromium CLI -> CairoSVG/rsvg -> PyMuPDF -> matplotlib -> stdlib -> SVG-only.
- Budget: `<420 s`: fix warnings if needed; `420-660 s`: fix `FAIL` only; `>=660 s`: run `fig.py check` now.

## On-Demand Docs (Read ONLY When Troubleshooting)
- `docs/USAGE.md` | `docs/METHOD.md` | `docs/GRAMMAR.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `docs/MAINTENANCE.md` | `docs/LESSONS.md`

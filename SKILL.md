---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Turns `/input` material into an evidence-grounded editable SVG, 300 DPI PNG, PDF, source-preserving edits, and `result.json`. Script: `/skills/weekly-skill/fig.py` (fallback: this folder; `python3` Linux, `python` Windows).

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## Fast Pacing & Hard Rules (64-Request / 900 s Cap)
- **Run FIRST `fig.py build`/`patch` by request 8.** NEVER open/grep `figkit/*.py`, `examples/`, or `docs/*.md` before your first build. Auto-layout routes from coarse `at=row,col` hints.
- **Large figures (`>=10` nodes, bilingual, multi-panel)**: draft incrementally (`ledger_a.txt` -> build -> `ledger_b.txt` -> build; `build` merges `ledger*.txt` alphabetically) to avoid 16k-token stalls. Standard figures use `/app/work/ledger.txt`.
- **Zero tampering**: NEVER edit `/input` or `/skills` (`WO1` checks SHA-256). Numeric `W:/edit_request` table updates run **automatically** in `fig.py build` (`v2_data_update.svg` + `before_after.png`) — do NOT write an `edit` line.
- **Compact grids**: `<=4` cols double-column, `<=2` single-column (`LY6 >=6.0 pt`).
- **FAQ**: labels auto-wrap (no literal `\n`); panels below `a` use a 1-indexed sub-grid `at=1,1-1` / `at=1,2-2` (or `at=2,1-2`); use Excel column letters `key="A" value="B,D" err="C,E"` on duplicate headers; `scale=log` is Y-log (multi-decade `line` X auto-logs); no twin `y2`.

## 5-Step Workflow
1. **Scan**: `fig.py scan`, read `/app/work/brief.md` (table previews, SVG DOM & `data`/`panel` hints; PDF crops in `source_pages/`). Prefer `fig.py find` over `brief_full.md`.
2. **Lookup**: `fig.py find TERMS` (space-delimited keywords) for missing entities, perturbations, conditions, or SVG IDs.
3. **Author**: write `/app/work/ledger.txt` (or `ledger_a.txt` + `ledger_b.txt`; add `edit` line ONLY for schematic `v1->v2` node edits) OR `/app/work/patch.txt` (every `W:/required_edits` item) with `@<unit_id>`. Raster originals use `ledger.txt` (`raster_rebuild`).
4. **Build/patch**: run `fig.py build` (or `patch`). While `Elapsed < 660 s`, fix every `FAIL`/`UNMET`/`LEDGER_ERRORS` (`RL6`,`NT1`,`JD6`,`CP5`,`DT4`/`DT5`,`LY1`/`LY6`,`EX3`) until `fail=0`.
5. **Check & inspect**: run `fig.py check`; confirm `READY_TO_FINISH` (`fail=0`, `status=complete`; `partial` if `gap missing`). If an image tool exists, inspect `/app/output/figure.png` (and `before_after.png`) once and fix any layout, typography, or scientific defect; else finish without PIL/OCR scripts.

## Ledger Syntax (Citations After `@`)
- `figure kind=mechanism|workflow|structure|concept size=single|double [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group  <id> "Label" [style=membrane] at=1-2,1-3 @<id>` *(join via `in=<gid>`)*
- `node   <id> "Label" type=entity|protein|kinase|enzyme|drug|ligand|gene|process|catalyst|intermediate|condition|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<id>`
- `edge   <src> <op> <dst> verb="<1-2 words from sentence>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge|perturbation] @<id>`
- Ops: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next | `..>` hedged | `<->` mutual
- `data   <id> file="rel.csv|.xlsx" [sheet="S"] [cols="A:C"] [block="B"] key="<col>" value="<c1,c2>" [err="<e1,e2>"] unit="<u>" map=fill legend="..."`
- `panel  b chart=bar|line|hbar|scatter|heatmap|box data=<id> x="<col>" y="<c1,c2>" [err="<e1,e2>"] [scale=log] [fit=linear] [at=2,1-2] unit="<u>" [xlabel="..."] [ylabel="..."] title="..." @B:r1-rN`
- `calc   <id> op=diff|ratio|fold|pct_change a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<s1>,<s2>`
- `caption "... Schematic, not to scale." @<id>` | `edit rename|recolor|retype|relabel <id> "new" @W:/edit_request` | `gap missing|conflict about=<id> note="reason" @<s1>,<s2>`
- **Modeling**: cover all required elements; distinct species once with concise noun phrases; keep Chinese/bilingual labels if requested; never tag inorganic sites `protein`. Fold `>=6`-stage workflows into a 2-row snake. Separate `type=condition` node if excess X inhibits Y while normal X makes Y. For `>10:1` stacks use `scale=none`, label thicknesses, state `"not to scale"` in `caption`.

## Provided SVG Patch (`/app/work/patch.txt`)
- `protect <id1> <id2> ...` *(only requested items unless extras allowed)*
- `set <id> old="<x>" new="<y>" @<src>,W:/required_edits` | `style <id> fill=#HEX [stroke=#HEX] @<src>` | `attr <id> k=v @W:/...` | `move <id> dx=10 dy=0 [reattach=true] @W:/...` | `swap-marker <id> @W:/...` | `rebar <id> baseline=<svg_xy> old=<v0> new=<v1> @W:/...` | `add <id> tag=text text="..." x=10 y=20` | `remove <id>`

## Relation Reading & Negation
- `direct`/`figure`/`workorder`: solid edge directly confirmed by text, caption, or work order.
- `perturbation`: solid edge; for **WT** source, loss (KO/KD/inhibitor) raising target => `-|`, lowering => `->` (gain keeps direction); if source **itself** is KO/drug, keep observed polarity. Put observed change word in `verb=`; state **perturbed entity + outcome** in `why="..."`.
- `hedged`: dashed edge logged in `uncertainty` (`-| basis=hedged`, `-> basis=hedged`, `=> basis=hedged`, or `..>`).
- **Negation/containment**: NEVER draw `->`/`=>` with negated verbs (`does not induce`, `cannot`; `JD4` fails) — use `-|` or `caption`. Localization/subunits use `in=<group_id>`, never edges.

## Exceptions, Budget & Docs
- Names, numbers, units & conditions MUST co-occur in cited sentence/row (`PR1`-`PR5`) or `calc` (`DT6`); never invent stats/citations or deliver a plan instead of real files. Verify `.xlsx` sheet, `cols`, key & **paired error col**.
- `gap missing` -> `missing_material` (`status=partial`); `gap conflict` -> `undecidable`. Export/font fallbacks auto-run.
- **Budget**: `<420 s` polish; `420-660 s` fix `FAIL` only; `>=660 s` run `fig.py check`.
- **Docs (ONLY if fixing errors)**: `docs/GRAMMAR.md` | `docs/USAGE.md` | `docs/METHOD.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `templates/chart.ledger.txt`

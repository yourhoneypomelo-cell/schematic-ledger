---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Deterministic pipeline turning `/input` case material into an evidence-grounded editable SVG, 300 DPI PNG, embedded-font PDF, source-preserving edits, and an auditable `result.json`. Scripts live at `/skills/weekly-skill/fig.py` (fallback: the directory holding this `SKILL.md`; use `python3` on Linux, `python` on Windows). Every check runs in code (fully usable in text-only environments); when an image-reading tool is available, visually inspect `/app/output/figure.png` (and `before_after.png`) after `fig.py check`.

## Execution Discipline (Quality First, Safely Within 64-Request / 900 s Cap)
- **Start with `fig.py scan`**, then read `/app/work/brief.md` (which already contains `task.md`, work order, table/Excel block previews with cell coordinates, SVG IDs, and ranked PDF sentences). Use `fig.py find TERM1 TERM2` whenever any required entity, perturbation/knockout result, compartment, or operating condition is missing from `brief.md` — **prioritize scientific completeness and accuracy over minimizing turn count**.
- **Verify source tables BEFORE extracting values**: for multi-block `.xlsx` sheets (e.g. side-by-side panels `Fig. 3a`..`Fig. 3f`), always identify worksheet name, local column block (`cols="AK:AM"`), local header row, row key, value column, and error column from `brief.md` — never mix columns across horizontal blocks.
- **Keep grids compact (`<= 4` columns for 180 mm double-column, `<= 2` columns for 120 mm single-column)** so exported PDFs stay at true `>= 6.0 pt` printed font (`LY6`) with zero orphan nodes (`LY8`) and zero group-header crossings (`LY9`).
- **Strict verification gate & zero source-code detour**: write `ledger.txt` or `patch.txt` directly from the Syntax Card below and run `fig.py build` / `patch` — it runs `LG1`, `RL6`, `PR1`-`PR5`, `JD1`-`JD6`, `CP1`-`CP6`, `LY1`-`LY10`, `SC1`, `DT1`-`DT6`, `EX1`-`EX7` and **prints every `FAIL` ID and exact cause directly in stdout**. Do NOT spend turns reading `figkit/*.py` or `examples/` beforehand; fix every `FAIL`, run `fig.py check` (live disk audit + `CT1`-`CT3` + 12-defect `selfcheck`), and explicitly report any gap that code cannot verify.

## 5-Step Workflow
1. **Scan**: `python3 /skills/weekly-skill/fig.py scan` *(then read `/app/work/brief.md`)*.
2. **Targeted lookup**: run `python3 /skills/weekly-skill/fig.py find TERMS` for any work-order or target-figure entity, perturbation experiment, compartment membership, or condition-value pairing not already in `brief.md`.
3. **Author ONE complete file**: write `/app/work/ledger.txt` (new/data/v2-edit figure — **always include the `edit` line whenever `W:/edit_request` asks for a v1->v2 edit**, plus a `caption` line with `"not to scale"` when `scale=none`) OR `/app/work/patch.txt` (provided SVG edit) citing unit IDs from `brief.md` / `find` after `@`.
4. **Build or patch & fix EVERY failure**: run `python3 /skills/weekly-skill/fig.py build` *(or `patch` for a provided SVG)*. If ANY `FAIL`, `LEDGER_ERRORS`, `ATTENTION`, dropped element (`RL6`), missing edit (`CP5`), orphan node (`LY8`), or scaled font/width defect (`LY6`/`EX3`) appears and `Elapsed < 660 s`, fix `ledger.txt`/`patch.txt` and re-run until `fail=0`.
5. **Final disk audit, visual review & deliver**: run `python3 /skills/weekly-skill/fig.py check`; confirm `READY_TO_FINISH` (`fail=0`, `status=complete`) and workorder fidelity (panels, marks, error bars, legend, physical width, edits). When an image-reading tool is available, visually inspect `/app/output/figure.png` (and `before_after.png` if present) and fix any layout, typography, or scientific defect before delivering your final summary.

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group   <id> "Label" at=1-2,1-3                               @<unit_id>` *(numeric row-range,col-range)*
- `node    <id> "Label" type=protein|kinase|drug|ligand|gene|process|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<word_from_sentence>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge] @<unit_id>`
- Operators: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next step | `..>` hedged/proposed | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] [cols="AK:AM"] [block="Fig. 3f"] key=<col> value=<col> [err=<col>] unit="<u_str>" map=fill legend="..."`
- `panel   b chart=bar|line data=<id> x=<col> y=<col> [err=<col>] unit="<u_str>" title="..." @B:r1-rN`
- `calc    <id> op=diff|ratio|fold|pct_change a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<src1>,<src2>`
- `caption "Text ... Schematic, not to scale."                   @<unit_id>`
- `edit    rename|recolor|retype|relabel <id> "new_value"       @W:/edit_request`
- `gap     missing|conflict about=<id> note="reason"            @<id1>,<id2>`
- **Modeling & scale rule**: cover every required entity/relation from both the work order and target figure; represent each distinct species once using concise noun-phrase node labels (e.g. `"Ag surface"`, `"Excessive Cu coverage"` — not full sentences). When an abnormal condition/excess of X inhibits Y (while normal X produces Y), create a separate condition node for the `-|` edge instead of attaching `-|` directly to active X. For structure stacks where true thickness ratios (e.g. 430 nm vs 30 nm) would be distorted >1.5x by legible label heights, use `scale=none`, label thicknesses explicitly on each layer, and state `"not to scale"` in the caption.

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> <id2> ...`  *(refuses any touch to listed IDs)*
- `set   <id> old="<exact_old>" new="<new_text>" [reason="..."] @<src>,W:/required_edits`
- `style <id> fill=#HEX [stroke=#HEX] [reason="..."] @<src>,W:/required_edits`  |  `move <id> dx=10 dy=0 [reason="..."] @W:/...`  |  `add <new_id> tag=text text="..." x=10 y=20 [reason="..."] @W:/...`

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when the cited sentence states the relation directly.
- `perturbation`: solid edge; **loss** of source (knockout/knockdown/deletion/inhibitor) that **raises** target => `-|`, **lowers** target => `->`; **gain** keeps direction. Set `verb=` to the **observed change word** in the sentence (e.g. `promotes`, `enhances`, `raised`), never the inferred verb; include direct + perturbation edges with `why="..."`.
- `hedged`: dashed stroke logged under `uncertainty`. **Preserve known polarity**: use `-| basis=hedged` (dashed T-bar) for "may inhibit" and `-> basis=hedged` (dashed arrow) for "may activate" (legend matches dashed encoding); use `..>` when polarity is unspecified.
- `figure` / `workorder`: solid edge grounded in figure caption/label or work order pointer (`W:/...`).
- **Containment**: NEVER draw "located in / part of / subunit of" as an edge; always use `in=<group_id>` with a membership unit.

## Hard Rules & Exception Actions
- Every name, number, unit, AND paired operating condition in a claim MUST co-occur in the same source sentence/table row (`PR1`-`PR5`) or `calc` (`DT6`). Never swap conditions across rows, invent statistics/citations, or deliver a plan in place of real files.
- **Missing/unreadable**: `gap missing` -> `exceptions.missing_material`, status `partial`. **Contradiction**: `gap conflict` -> `exceptions.undecidable`.
- **Missing font / export route fail**: automatic fallback (`FN1=warn`, Playwright -> Chromium CLI -> PyMuPDF -> matplotlib -> stdlib -> SVG-only).
- **Time budget**: `< 420 s`: fix warnings if needed; `420-660 s`: fix `FAIL` only; `>= 660 s`: run `fig.py check` immediately.

## On-Demand Reference Docs (Read ONLY If Troubleshooting an Error)
- `docs/USAGE.md` | `docs/METHOD.md` | `docs/GRAMMAR.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `docs/MAINTENANCE.md` | `docs/LESSONS.md`

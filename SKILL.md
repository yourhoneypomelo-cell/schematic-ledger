---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Deterministic pipeline turning `/input` case material into an evidence-grounded editable SVG, 300 DPI PNG, embedded-font PDF, source-preserving edits, and an auditable `result.json`. Scripts live at `/skills/weekly-skill/fig.py` (fallback: the directory holding this `SKILL.md`; use `python3` on Linux, `python` on Windows). Never ask to view images; every check runs in code.

## Execution Discipline (Healthy Budget: ~8-18 Requests, Well Below 64-Request Cap)
- **Start with `fig.py scan`**, then read `/app/work/brief.md` (which already contains `task.md`, work order, table previews, SVG IDs, and ranked PDF sentences). Use `fig.py find TERM1 TERM2` whenever any work-order entity, perturbation/knockout result, compartment, or number is missing from `brief.md` — **prioritize scientific completeness and accuracy over minimizing turn count**.
- **DO NOT** waste turns reading `fig.py`, `figkit/*.py`, `presets/*.json`, or `docs/*.md` unless a command prints an error referencing them. Every command and syntax rule you need is on this page and in `brief.md`.
- **DO NOT** write ad-hoc Python scripts to inspect, patch, or re-verify `figure.svg`, `result.json`, `REPORT.md`, `before_after.png`, or `DT5` propagation. `fig.py build` / `patch` runs all 40+ checks automatically, and `fig.py check` runs `CT1`-`CT3` + 12-defect `selfcheck` and syncs `REPORT.md`.
- **STOP** and deliver your concise final summary once `fig.py check` prints `READY_TO_FINISH`.

## 5-Step Workflow
1. **Scan**: `python3 /skills/weekly-skill/fig.py scan` *(then read `/app/work/brief.md`)*.
2. **Targeted lookup**: run `python3 /skills/weekly-skill/fig.py find TERMS` for any work-order entity, perturbation experiment (knockout/knockdown/loss), compartment membership, or quantitative detail not already in `brief.md`.
3. **Author ONE file**: write `/app/work/ledger.txt` (new/data/v2-edit figure) OR `/app/work/patch.txt` (provided SVG edit) citing unit IDs from `brief.md` / `find` after `@`.
4. **Build or patch & refine**: run `python3 /skills/weekly-skill/fig.py build` *(or `patch` for a provided SVG)*. If any `FAIL`, `WARN`, `ATTENTION`, or layout crossing/overlap appears and `Elapsed < 420 s`, refine `ledger.txt`/`patch.txt` and re-run cleanly.
5. **Final check & deliver**: run `python3 /skills/weekly-skill/fig.py check`; once `READY_TO_FINISH` prints, deliver your final summary.

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group   <id> "Label" at=1-2,1-3                               @<unit_id>` *(numeric row-range,col-range)*
- `node    <id> "Label" type=protein|kinase|drug|ligand|gene|process|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<word_from_sentence>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [why="..."] [ok=sign|direction|negation|hedge] @<unit_id>`
- Operators: `->` activates | `-|` inhibits | `--` binds | `=>` converts/next step | `..>` hedged/proposed | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] key=<col> value=<col> [err=<col>] unit="<u_str>" map=fill legend="..."`
- `panel   b chart=bar|line data=<id> x=<col> y=<col> [err=<col>] unit="<u_str>" title="..." @B:r1-rN`
- `calc    <id> op=diff|ratio|fold|pct_change a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<src1>,<src2>`
- `caption "Text ... Schematic, not to scale."                   @<unit_id>`
- `edit    rename|recolor|retype|relabel <id> "new_value"       @W:/edit_request`
- `gap     missing|conflict about=<id> note="reason"            @<id1>,<id2>`
- **Modeling rule**: represent each distinct species/site once (no duplicate nodes for the same species at two locations; represent relay/transfer as one `=>` edge directly between source and target sites, and keep only core species named in the work order).

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> <id2> ...`  *(refuses any touch to listed IDs)*
- `set   <id> old="<exact_old>" new="<new_text>" @W:/required_edits`
- `style <id> fill=#HEX stroke=#HEX font-weight=bold @W:/required_edits`  |  `move <id> dx=10 dy=0 @W:/...`  |  `add <new_id> tag=text text="..." x=10 y=20 @W:/...`

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when the cited sentence states the relation directly.
- `perturbation`: solid edge; **loss** of source (knockout/knockdown/deletion/inhibitor) that **raises** target => `-|`, **lowers** target => `->`; **gain** keeps direction. Set `verb=` to the **observed change word** in the sentence (e.g. `promotes`, `enhances`, `raised`), never the inferred verb; include direct + perturbation edges with `why="..."`.
- `hedged`: dashed `..>` when sentence uses `may`, `might`, `suggests`, `putative`; logged under `uncertainty`.
- `figure` / `workorder`: solid edge grounded in figure caption/label or work order pointer (`W:/...`).
- **Containment**: NEVER draw "located in / part of / subunit of" as an edge; always use `in=<group_id>` with a membership unit.

## Hard Rules & Exception Actions
- Every name, number, and unit in labels/conditions MUST appear in `/input` materials (`PR1`-`PR4`) or `calc` (`DT6`). Never invent values, statistics, or citations; never deliver a plan in place of real files.
- **Missing/unreadable**: `gap missing` -> `exceptions.missing_material`, status `partial`. **Contradiction**: `gap conflict` -> `exceptions.undecidable`.
- **Missing font / export route fail**: automatic fallback (`FN1=warn`, Playwright -> Chromium CLI -> PyMuPDF -> matplotlib -> stdlib -> SVG-only).
- **Time budget**: `< 420 s`: fix warnings if needed; `420-660 s`: fix `FAIL` only; `>= 660 s`: run `fig.py check` immediately.

## On-Demand Reference Docs (Read ONLY If Troubleshooting an Error)
- `docs/USAGE.md` | `docs/METHOD.md` | `docs/GRAMMAR.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `docs/MAINTENANCE.md` | `docs/LESSONS.md`

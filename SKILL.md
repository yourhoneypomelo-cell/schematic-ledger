---
name: schematic-ledger
description: "Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or provided SVGs into layered SVG, 300 DPI PNG, PDF, and result.json. 科研示意图、机制图、流程图、结构图、数据图表与原稿保真编辑。"
---
# Schematic Ledger Skill

Deterministic pipeline turning `/input` case material into an evidence-grounded editable SVG, 300 DPI PNG, embedded-font PDF, source-preserving edits, and an auditable `result.json`. Scripts live at `/skills/weekly-skill/fig.py` (fallback: the directory holding this `SKILL.md`; use `python3` on Linux, `python` on Windows). Every check runs in code (fully usable in text-only environments); when an image-reading tool is available, visually inspect `/app/output/figure.png` (and `before_after.png`) after `fig.py check`.

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## Execution Discipline (Quality First, Safely Within 64-Request / 900 s Cap)
- **Start with `fig.py scan`**, then read `/app/work/brief.md` (task, work order, table/Excel block previews with resolved multi-row headers & cell coordinates, SVG IDs, and ranked PDF sentences). Use `fig.py find TERM1 TERM2` whenever any required entity, perturbation result, compartment, or operating condition is missing from `brief.md`.
- **Verify source tables BEFORE extracting values**: for multi-block or multi-row grouped `.xlsx` sheets, `scan` resolves super-headers and repeated value/SD headers into clean `<Series>` and `<Series> SD` columns with shared Y-quantity labels — verify worksheet name, block (`cols="A:C"`), exact row key, value column(s), and **paired error column(s)** from `brief.md` and never mix columns across series or blocks.
- **Keep grids compact (`<= 4` columns for double-column, `<= 2` columns for single-column)** so exported PDFs stay within journal `max_height_mm` (`EX3`) and keep `>= 6.0 pt` effective printed font (`LY6`) with zero orphan nodes (`LY8`), zero header crossings (`LY9`), and clean bent arrowheads (`LY10`).
- **Strict verification gate, immediate early SVG & zero input tampering**: NEVER edit `/input` or `/skills` files or switch to a rewritten workorder copy (`WO1` audits workorder SHA-256 across `scan`/`build`/`check`; structured clause parsing is written to `/app/work/edit_request_parse.json`). NEVER spend one huge reasoning turn trying to plan all nodes/edges at once (which triggers single-turn `max-tokens`): immediately write a concise **3–5 node core skeleton** into `/app/work/ledger_01_core.txt` and run `fig.py build` to drop a valid early SVG (`partial`), then append remaining relations, evidence strengths, final `caption`, and `edit` lines in `/app/work/ledger_02_details.txt` (`fig.py build` merges all `ledger*.txt` in sorted order) and iterate until `fail=0`. `fig.py build`/`patch` runs `LG1`, `RL1`-`RL7`, `NT1`, `PR1`-`PR5`, `JD1`-`JD7`, `CP1`-`CP6`, `LY1`-`LY10`, `SC1`, `DT1`-`DT7`, `VE1`-`VE5`, `EX1`-`EX7`, `WO1` and prints every `FAIL` ID, cause, and 1-line fix hint in stdout. For `mode=locked_edit_v2`, add `edit rename|recolor|retype|relabel <id> "new" @W:/edit_request` inside `ledger*.txt`. Do NOT read `figkit/*.py` or `examples/` before your first build; fix every `FAIL`/`UNMET` item, run `fig.py check`, and explicitly list any unmet requirement or gap code cannot verify.

## 5-Step Workflow
1. **Scan**: `python3 /skills/weekly-skill/fig.py scan` *(then read `/app/work/brief.md` and `/app/work/edit_request_parse.json` if present)*.
2. **Targeted lookup**: run `python3 /skills/weekly-skill/fig.py find TERMS` for any work-order or target-panel entity, perturbation experiment, compartment membership, or condition-value pairing not already in `brief.md`.
3. **Drop an early grounded SVG, then complete incrementally**: for mechanisms or dense figures, write a compact 3–5 node core `/app/work/ledger_01_core.txt` immediately (zero giant pre-planning turn!) and run `fig.py build` so an openable SVG exists early; then write `/app/work/ledger_02_details.txt` with the remaining relations, evidence strengths, final `caption` (include `"not to scale"` when `scale=none`), and any `edit` line. For simple charts/provided SVGs, write `ledger.txt` or `patch.txt` directly and build/patch immediately.
4. **Build or patch & fix EVERY failure**: run `python3 /skills/weekly-skill/fig.py build` *(or `patch` for a provided SVG)*. If ANY `FAIL`, `UNMET`, `LEDGER_ERRORS`, `ATTENTION`, dropped element (`RL6`), node-type mismatch (`NT1`), perturbation-target mismatch (`JD6`), missing/wrong edit (`CP5`), paired error-column mismatch (`DT4`), wrong row (`DT5`), or layout/height/width defect (`LY1`/`LY6`/`EX3`) appears and `Elapsed < 660 s`, fix `ledger*.txt`/`patch.txt` and re-run until `fail=0`.
5. **Final disk audit, visual review & deliver**: run `python3 /skills/weekly-skill/fig.py check`; confirm `READY_TO_FINISH` (`fail=0`, `status=complete`) after live file-truth checks on saved deliverables. Once `READY_TO_FINISH` passes, optionally perform ONE `read_image` check of `/app/output/figure.png` (and `before_after.png`) if supported; **if `read_image` is unavailable or returns an unsupported-image error, stop immediately and deliver the final summary — NEVER write ad-hoc Python/PIL/OCR inspection scripts after `READY_TO_FINISH`.**

## Ledger Syntax Card (One Claim Per Line, Citations After `@`)
- `figure  kind=mechanism|workflow|structure|concept size=single|double [width_mm=180] font=Arial title="..." scale=none|proportional` *(always keep `font=Arial` unless work order specifies another font)*
- `group   <id> "Label" [style=membrane] at=1-2,1-3              @<unit_id>` *(use `style=membrane` for double-border bilayer compartments)*
- `node    <id> "Label" type=entity|protein|kinase|enzyme|drug|ligand|gene|process|metabolite|complex|checkpoint|catalyst|site|surface|intermediate|molecule|material|condition|layer|module|step|product|output [shape=pill|capsule|hexagon|diamond|ellipse] [ptm="P|Palm|Ub|Ac|Me"] [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<unit_id>`
- `edge    <src> <op> <dst> verb="<word_from_sentence>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign,perturbation] @<unit_id>`
- Operators: `->` activates/promotes | `-|` inhibits/represses | `--` binds/associates | `=>` converts/transfers/next step | `..>` hedged/proposed | `<->` mutual
- `data    <id> file="rel.csv|.xlsx" [sheet="S1"] [cols="A:C"] [block="Panel B"] key=<col> value=<col> [err=<paired_err_col>] unit="<u_str>" map=fill legend="..."`
- `panel   b chart=bar|line|hbar|scatter|heatmap|box data=<id> x=<col> y=<col> [err=<paired_err_col>] [scale=linear|log] [fit=linear] [at=2,1] unit="<u_str>" [xlabel="..."] [ylabel="..."] title="..." @B:r1-rN` *(use `at=2,1` / `at=2,2` for side-by-side 2D multi-panel grids like `a/(b|c)`)*
- `calc    <id> op=diff|ratio|fold|pct_change a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<src1>,<src2>`
- `caption "Text ... Schematic, not to scale."                   @<unit_id>`
- `edit    rename|recolor|retype|relabel <id> "new_value"       @W:/edit_request`
- `gap     missing|conflict about=<id> note="reason"            @<id1>,<id2>`
- **Modeling, domain types, language & scale rule**: cover every required entity/relation from both the work order and target panel; when the work order is written in Chinese, preserve Chinese (or concise bilingual `中文 (English)`) labels in title, group headers, nodes, and caption rather than translating everything to English. Use concise noun-phrase labels, **discipline-appropriate node types** (never tag inorganic/metal sites as `protein`), semantic shapes (`shape=pill`/`hexagon`/`diamond`, `style=membrane`, `ptm="..."`), and distinct site-bound states + `=>` transfer edges when one intermediate acts across multiple sites. For structure stacks where true thickness ratios (`>10:1`) would be distorted `>1.5x` by legible label heights, use `scale=none`, label thicknesses on each layer, and state `"not to scale"` in the caption.

## Provided SVG Patch Syntax Card (`/app/work/patch.txt`)
- `protect <id1> <id2> ...`  *(refuses any touch to listed IDs; patch ONLY requested edits unless work order permits extras)*
- `set   <id> old="<exact_old>" new="<new_text>" [reason="..."] @<src>,W:/required_edits`
- `style <id> fill=#HEX [stroke=#HEX] [reason="..."] @<src>,W:/required_edits`  |  `move <id> dx=10 dy=0 [reason="..."] @W:/...`  |  `add <new_id> tag=text text="..." x=10 y=20 [reason="..."] @W:/...`

## Relation Reading Protocol (5 Bases)
- `direct`: solid edge when the cited passage states/confirms the relation directly. Judge `direct` vs `hedged` strictly from the actual cited passage(s) — never assume a step is solid or dashed without checking its citation.
- `perturbation`: solid edge; when the source node is the **wild-type** entity, **loss** (knockout/knockdown/deletion/inhibitor) raising target => `-|`, lowering target => `->` (and **gain** keeps direction); when the source node **itself** is a KO/depletion/inhibitor/deletion node, keep its direct observed polarity (do NOT double-negate). Set `verb=` to the **observed change word**, write `why="..."` naming **both what was perturbed and what outcome was measured**, and verify the **actual perturbed entity in the cited sentence matches the edge source** (if an upstream regulator was perturbed instead, cite direct evidence for the source or narrow to `basis=hedged` / `ok=perturbation`).
- `hedged`: dashed stroke logged under `uncertainty`. **Preserve known polarity**: use `-| basis=hedged` (dashed T-bar), `-> basis=hedged` (dashed arrow), or `=> basis=hedged` (dashed conversion) when the cited passage uses inferential/proposed wording; use `..>` when polarity is unspecified.
- `figure` / `workorder`: solid edge grounded in figure caption/label or work order pointer (`W:/...`).
- **Negation & containment**: NEVER draw a green `->` or `=>` arrow with a negated verb (`does not induce`, `cannot reach`, `不直接损伤`; `JD4` hard-fails it even with `ok=negation`) — model the protective barrier with `-|` or omit the positive arrow and document the boundary in caption/`gap`. NEVER draw "located in / part of / subunit of" as an edge; always use `in=<group_id>` with a membership unit.

## Hard Rules & Exception Actions
- Every name, number, unit, AND paired operating condition in a claim MUST co-occur in the same source sentence/table row (`PR1`-`PR5`) or `calc` (`DT6`). Never swap conditions across rows, mix error columns across series, invent statistics/citations, or deliver a plan in place of real files.
- **Missing/unreadable**: `gap missing` -> `exceptions.missing_material`, status `partial`. **Contradiction**: `gap conflict` -> `exceptions.undecidable`.
- **Missing font / export route fail**: automatic fallback (`FN1=warn`, Playwright -> Chromium CLI -> PyMuPDF -> matplotlib -> stdlib -> SVG-only).
- **Time budget**: `< 420 s`: fix warnings if needed; `420-660 s`: fix `FAIL` only; `>= 660 s`: run `fig.py check` immediately.

## On-Demand Reference Docs (Read ONLY If Troubleshooting an Error)
- `docs/USAGE.md` | `docs/METHOD.md` | `docs/GRAMMAR.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `docs/MAINTENANCE.md` | `docs/LESSONS.md`

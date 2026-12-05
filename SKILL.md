---
name: schematic-ledger
description: "科研示意图、机制图、流程图、结构图、数据图表与原稿 SVG 保真编辑。Generate, edit, and verify editable_relationship_schematic, mechanism, workflow, structure, or data-bound scientific figures from /input/case.json, task.md, figure-workorder.json, PDFs, CSV/XLSX tables, or SVGs into layered SVG, 300 DPI PNG, PDF, and result.json."
---
# Schematic Ledger 科研示意图技能

将 `/input` 转为可溯源分层 SVG、300 DPI PNG、PDF、原稿保真补丁与 `result.json`。脚本: `/skills/weekly-skill/fig.py` (回退本技能目录; Linux `python3`, Windows `python`)。

## Core Verification Standard

Read the target panel, its caption, and the source data before drawing. For each required relation, identify the participants, action, direction, condition, and strength of evidence. Make the visible arrow and legend express that meaning. For a perturbation claim, identify what was perturbed and what outcome was measured.

For a data edit, resolve the exact table, row key, value column, paired error column, and requested new value. Read the resulting mark and error-bar endpoints back from the saved figure. For an SVG edit, compare every requested element, property, and final value with the saved SVG. List each unmet requirement and return partial when a required item is missing, ambiguous, or incorrect.

## 节奏与硬规则 (64 请求 / 900 s 上限)
- **在 request 8 前首次运行 `fig.py build`/`patch`**: 首次构建前禁读/grep `figkit/*.py`、`examples/` 或 `docs/*.md`。自动布局按 `at=row,col` 路由。
- **大图 (`>=10` 节点/双语/多面板)**: 先写 `ledger_a.txt` -> `build` -> 再写 `ledger_b.txt` -> `build` (`build` 自动按字母序合并 `ledger*.txt`) 防 16k-token 卡死。标准路径: `/app/work/ledger.txt`。
- **零篡改**: 严禁修改 `/input` 或 `/skills` (never edit `/input`, `WO1` 校验 SHA-256)。数值类 `W:/edit_request` 由 `fig.py build` 自动执行并验证 (`v2_data_update.svg` + `before_after.png`), 勿写 `edit` 行。
- **紧凑网格**: 双栏 `<=4` 列, 单栏 `<=2` 列 (`LY6 >=6.0 pt`)。
- **常见用法**: 自动换行(禁字面 `\n`); `a` 下方面板用 1-indexed 子网格 `at=1,1-1`/`at=1,2-2` (或 `at=2,1-2`); 重复表头用列字母 `key="A" value="B,D" err="C,E"`; `scale=log` 为 Y 对数(`line` 跨量级自动 X 对数); 不支持双 `y2`。

## 5 步流程
1. **Scan**: 运行 `fig.py scan`, 读 `/app/work/brief.md` (含表预览、SVG DOM 与 `data`/`panel` 片段; PDF 裁剪图在 `source_pages/`)。优先用 `fig.py find` 勿全读 `brief_full.md`。
2. **Lookup**: `fig.py find TERMS` (空格分词) 补查实体、扰动、条件或 SVG ID。
3. **Author**: 写 `/app/work/ledger.txt` (或 `ledger_a.txt`+`ledger_b.txt`; 仅示意图 `v1->v2` 节点改动写 `edit` 行) 或 `/app/work/patch.txt` (覆盖全部 `W:/required_edits`), 均以 `@<unit_id>` 溯源。栅格原稿用 `ledger.txt` (`raster_rebuild`)。
4. **Build/Patch**: 运行 `fig.py build` (或 `patch`), 在 `Elapsed < 660 s` 内修清全部 `FAIL`/`UNMET`/`LEDGER_ERRORS` (`RL6`,`NT1`,`JD6`,`CP5`,`DT4`/`DT5`,`LY1`/`LY6`,`EX3`) 至 `fail=0`。
5. **Check**: 运行 `fig.py check`, 确认 `READY_TO_FINISH` (`fail=0`, `status=complete`; 含 `gap missing` 为 `partial`)。有看图工具时检查一次 `/app/output/figure.png` (`before_after.png`) 并修清版面/排版/科学缺陷 (fix any layout, typography, or scientific defect); 否则直接完成, 勿写 PIL/OCR 脚本。

## 账本语法 (`@` 后接证据 ID)
- `figure kind=mechanism|workflow|structure|concept size=single|double [width_mm=180] font=Arial title="..." scale=none|proportional`
- `group  <id> "Label" [style=membrane] at=1-2,1-3 @<id>` *(用 `in=<gid>` 加入)*
- `node   <id> "Label" type=entity|protein|kinase|enzyme|drug|ligand|gene|process|catalyst|intermediate|condition|layer|output [in=<gid>] [at=1,2] [qty=N unit="u"] [aka="alias"] @<id>`
- `edge   <src> <op> <dst> verb="<1-2 words from sentence>" [basis=direct|perturbation|hedged|figure|workorder] [cond="..."] [show=cond] [why="..."] [ok=sign|direction|negation|hedge|perturbation] @<id>`
- 运算符: `->` 激活 | `-|` 抑制 | `--` 结合 | `=>` 转化/下步 | `..>` 推测 | `<->` 双向
- `data   <id> file="rel.csv|.xlsx" [sheet="S"] [cols="A:C"] [block="B"] key="<col>" value="<c1,c2>" [err="<e1,e2>"] unit="<u>" map=fill legend="..."`
- `panel  b chart=bar|line|hbar|scatter|heatmap|box data=<id> x="<col>" y="<c1,c2>" [err="<e1,e2>"] [scale=log] [fit=linear] [at=2,1-2] unit="<u>" [xlabel="..."] [ylabel="..."] title="..." @B:r1-rN`
- `calc   <id> op=diff|ratio|fold|pct_change a=<B:r1.col|num> b=<B:r2.col|num> value=<num> @<s1>,<s2>`
- `caption "... Schematic, not to scale." @<id>` | `edit rename|recolor|retype|relabel <id> "new" @W:/edit_request` | `gap missing|conflict about=<id> note="reason" @<s1>,<s2>`
- **建模**: 覆盖必选要素; 同一实体仅建一次并用精简名词短语 (concise noun phrases); 按需保留中文/双语标签; 无机位点禁标 `protein`。`>=6` 步折为双行蛇形 (2-row snake)。过量 X 抑制 Y 而常态 X 生成 Y 用 `type=condition`。`>10:1` 叠层写 `scale=none`、标厚度并在 `caption` 写 `"not to scale"`。

## 原稿 SVG 补丁 (`/app/work/patch.txt`)
- `protect <id1> <id2> ...` *(默认仅改工单要求项, 除非允许额外修改)*
- `set <id> old="<x>" new="<y>" @<src>,W:/required_edits` | `style <id> fill=#HEX [stroke=#HEX] @<src>` | `attr <id> k=v @W:/...` | `move <id> dx=10 dy=0 [reattach=true] @W:/...` | `swap-marker <id> @W:/...` | `rebar <id> baseline=<svg_xy> old=<v0> new=<v1> @W:/...` | `add <id> tag=text text="..." x=10 y=20` | `remove <id>`

## 关系判读与否定
- `direct`/`figure`/`workorder`: 正文/图注/工单直证的实线。
- `perturbation`: 实线; **WT** 起点缺失(KO/KD/抑制剂)致下游升 => `-|`, 降 => `->` (过表达不翻转); 起点**本身**为 KO/药则保留实测极性。`verb=` 填观测词, `why="..."` 写明**扰动对象+结果**。
- `hedged`: 虚线并记 `uncertainty` (`-| basis=hedged`, `-> basis=hedged`, `=> basis=hedged`, 或 `..>`)。
- **否定/包含**: 禁向 `->`/`=>` 填否定动词 (`does not induce`/`cannot`, `JD4` 必失败), 改 `-|` 或 `caption`。定位/亚基用 `in=<group_id>`, 禁画边。

## 异常、预算与文档
- 名称/数值/单位/条件须在所引句或行共现 (`PR1`-`PR5`) 或经 `calc` (`DT6`); 禁编统计/引用或只交方案。核对 `.xlsx` `sheet`、`cols`、行键与**配对误差列**。
- `gap missing` -> `missing_material` (`status=partial`); `gap conflict` -> `undecidable`。导出/字体自动回退。
- **预算**: `<420 s` 精修; `420-660 s` 仅修 `FAIL`; `>=660 s` 跑 `fig.py check`。
- **文档(仅排错查阅)**: `docs/GRAMMAR.md` | `docs/USAGE.md` | `docs/METHOD.md` | `docs/EXPORT.md` | `docs/EXCEPTIONS.md` | `docs/EVIDENCE.md` | `templates/chart.ledger.txt`

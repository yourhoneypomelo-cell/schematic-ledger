# Schematic Ledger 科研示意图生成与编辑技能 (`schematic-ledger`) — v0.3.1（兼容 v0.2.x 账本）

一款确定性、纯 Python 标准库内核的科研绘图 Skill，支持科研机制图、流程图、器件结构图与数据绑定图表的生成、原稿保真编辑及全链路合规核验。

## 概述

`schematic-ledger` 通过单一纯文本**证据账本**（`ledger.txt`）将「科学文献判读」与「确定性矢量绘图」解耦：图中的每个实体、分区、关系、数据面板、派生计算、局部修改与证据缺口，均以句级或单元格级证据 ID（`@A:p3.s12`、`@B:r1-r5`、`@W:/edit_request`）锚定至 `/input` 原始素材，无需抄写长段原文。

核心能力：
1. **分层目标图证据检索**：`fig.py scan` 将 PDF、DOCX、纯文本、CSV/TSV/多表多块 `.xlsx` 工作簿、JSON 工单、原稿 SVG（含 `<marker>`、CSS 解析后的连接线、命名 `<g>` 与 `<rect>`/`<circle>`/`<ellipse>` DOM 清单）及扫描栅格 OCR 切片为稳定证据 ID；优先召回目标图注（含 Extended Data / Supplementary / Scheme / 中文图注与完整 `task.md` 锚定）、机制因果句与扰动实验句；自动探测导出工具与字体；输出紧凑 `brief.md`（`<= 7.4 KB`，完整版存 `brief_full.md`）、即用 `data`/`panel` 片段与多 PDF 200 DPI 裁剪图（`*_crop.png`），并写出合法的阶段性 `result.json`。
2. **中英双语关系与领域判读检查**：自动核验触发动词与参与实体共现（`JD1`）、极性与野生型/敲除节点扰动翻转（`JD2`）、同分句被动语态与主动主宾倒置方向（`JD3`）、动词前否定与正向箭头否定动词禁令（`JD4`）、推测语态（`JD5`）、扰动目标一致性（`JD6`）、理由与豁免合规性（`JD7`）、跨学科节点类型核验（`NT1`）、断言级条件-数值同句共现（`PR5`）及包含关系嵌套约束（`RL2`）。
3. **确定性出版级布局、实时预设与矢量写出**：结合粗略网格提示与因果分层自动回退，实时加载 `presets/{palettes,grammar,journals}.json`（含面板字母大小写 `a, b, c` / `A, B, C`），支持中英文自动防孤字换行、化学式/离子价态/计量数上下标、24 种纯 SVG 科学矢量图标、分区视觉语汇（磷脂双分子层、核孔核膜、催化晶格基底、流程阶段徽章、器件叠层）、非矩形节点精确轮廓锚点（`diamond`/`ellipse`/`hexagon`/`pill`）、平滑贝塞尔布线、Inkscape 图层元数据、显式矢量箭头（零 `<marker>`）以及逐字节可复现 SVG 输出。
4. **数据表驱动 2D 多面板图表与派生算术验证**：绑定 CSV/TSV/多行分组表头 `.xlsx` 至 6 类图表（`bar`、`line`、`hbar`、`scatter` 含 `fit=linear`、`heatmap`、`box`）、`scale=log`（含次级刻度与跨量级 `line` 自动对数 X 轴）、2D `a/(b|c)` 多面板网格与 `map=fill` 节点填色（色盲友好配色，严禁擅自统计推断）；从成品 SVG 几何反读柱/点/误差棒端点与源表单元格一致性（`DT1`-`DT4`）、单单元格修改传播证明（`DT5`）、派生算术核验（`DT6`）及坐标轴标题审查（`DT7`）。
5. **原稿保真局部编辑**：按元素 ID 对第三方原稿 SVG 进行原始字节跨度级补丁（`old=` 校验、受保护 ID 锁定、多 `<tspan>` 保留、`swap-marker`、按比例 `<rect>` `rebar`、悬空连线检测及 `move reattach=true`），执行差分 Chromium DOM 文本重叠/挤压/裁切审计（`VE5`）与同渲染器 `before_after.png` 对照验证（`CP5`）；自生成图支持锁定坐标 `v1 -> v2` 局部修改；纯栅格原稿如实标注 `rebuilt_from_raster=true`。
6. **多路径导出与纯 Python 合规实测**：单会话 Playwright Chromium（`--no-sandbox`、拦截外网）-> 系统 Chromium CLI -> PyMuPDF（渐变展平 + 字体子集化）-> `svg_tools`（`cairosvg`/`rsvg-convert`/`inkscape`）-> 同源 Pillow TIFF / `pdftops`+`gs` EPS -> matplotlib（含中文回退）-> 标准库降级梯队；完整保留 `result.json` 6 键 `compliance_checks` 与 `sources` / `export_check` 溯源（`<= 32 KB`），配合自定义 `output_contract` 镜像、PNG 像素墨迹/DPI（`EX1`-`EX2`）、PDF 尺寸/字体嵌入/可选中文本（`EX3`-`EX5`）、SVG 几何回读（`RL3`-`RL7`）、工单 SHA-256（`WO1`）、构建历史、返工记录与 `< 3 s` 20 项运行内自检。

## 安装与快速上手

运行内核仅需 Python 3.8+ 标准库，可选渲染加速依赖（运行时自动探测）：

```bash
pip install playwright pymupdf matplotlib pillow pypdf
playwright install chromium
```

```bash
# 运行内置自检（20 项注入缺陷核验 + 最小示例确定性重建）
python3 fig.py selftest

# 端到端运行内置最小示例
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py scan
cp examples/minimal/ledger.txt /tmp/min_work/ledger.txt
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py build
FIG_INPUT=examples/minimal FIG_WORK=/tmp/min_work FIG_OUT=/tmp/min_out python3 fig.py check
```

## 能力与证据映射（Capability & Evidence Map）

| 能力领域 | 运行产出可核验证据 | 对应技能包文件 |
| --- | --- | --- |
| 实际效果与任务完成 | 可编辑分层 SVG、300 DPI PNG、矢量 PDF、`edit_record.json`、`before_after.png`、`result.json` | `SKILL.md`、`fig.py`、`figkit/contract.py` |
| 科学正确性与严谨性 | `PR1`-`PR5`、`JD1`-`JD7`、`NT1`、`RL1`-`RL7`、`content_map.json` | `figkit/evidence.py`、`presets/lexicon.json`、`docs/GRAMMAR.md` |
| 完整性与防篡改 | `REPORT.md` 与 `result.json` 中的 `CP1`-`CP6`、`LG1`、`WO1` 核验矩阵 | `figkit/report.py`、`docs/METHOD.md` |
| 全链路可核验性 | 逐元素 `source_id`、`locator`、`sentence`、`version`、`export_check`、表格单元格溯源 | `figkit/report.py`、`figkit/data.py`、`docs/USAGE.md` |
| 质量与跨次稳定性 | 逐字节确定性 SVG、24 矢量图标、实时预设、锁布局编辑 | `figkit/layout.py`、`figkit/icons.py`、`figkit/svgout.py`、`figkit/svgin.py` |
| 返工与执行效率 | `rework_record`（人工确认项、编辑占比、单命令重导出）、单浏览器融合导出 | `figkit/report.py`、`figkit/export.py`、`templates/` |
| 运行内自证 | `build_history`（发现 -> 修复轨迹）、`selfcheck`（沙箱内 20 项注入缺陷实测） | `figkit/selfcheck.py`、`docs/EVIDENCE.md` |
| 专项技术能力 | 文本关系抽取、6 类 2D 数据面板、SVG DOM 清单与 `swap-marker`/`rebar`、导出前实测 | `docs/METHOD.md`、`figkit/data.py`、`figkit/patch.py`、`figkit/measure.py` |
| 方法体系与边界 | `docs/METHOD.md` 五大结构化方法阶段与显式边界说明 | `docs/METHOD.md`、`presets/` |
| 调用易用性 | `< 60` 行精炼 `SKILL.md`（`<= 7.2 KB`）、5 步流程、最小可运行示例 | `SKILL.md`、`docs/USAGE.md`、`examples/minimal/` |
| 异常分类与诚实降级 | 三类 `exceptions`（`missing_material`/`undecidable`/`run_failure`）、`WO1` 与 `not_run` | `docs/EXCEPTIONS.md`、`figkit/export.py` |
| 生态文档与复用资产 | 8 篇指南、4 套 JSON 预设、5 份起始模板、5 组含 SHA-256 索引的合成用例 | `docs/`、`presets/`、`templates/`、`examples/caseset/` |

## 已知边界

- 色彩空间仅输出 RGB；CMYK 印前分色不在范围内，工单要求 CMYK 时如实标注 `EX6=warn` 并提示人工印前转换。
- 数据面板严格忠实于源表原始数值，不执行未经授权的假设检验或统计拟合（仅在明确指定 `fit=linear` 时绘制 OLS 趋势线）。
- 超过约 30 个节点的稠密图建议提供粗略 `at=row,col` 网格坐标以进一步减少跨线。

## 开源协议

MIT License（公开代码仓库元数据见 `GITHUB_URL.txt`）。

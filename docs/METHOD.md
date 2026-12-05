# 方法论与专项技术能力（Methodology & Capabilities）

本文档系统阐述 `schematic-ledger` 的五大核心方法阶段与三项专项技术能力，覆盖从文献解析、关系建模、自动布局、数据图例映射到导出合规核验的完整链路。

---

## 实体抽取（Entity Extraction）

`figkit/ingest.py` 在撰写任何科学结论前，先将 `/input` 中的异构原始素材切片为带稳定 ID 的规范化**证据单元（Evidence Units）**：

- **PDF、DOCX 与纯文本**（`A:p<page>.s<idx>`）：按运行时探测的降级梯队抽取（`PyMuPDF` 跨度几何重组 -> `pdftotext` -> `pypdf` -> `tesseract` 扫描页 OCR；Word `.docx` 采用纯 Python 标准库 XML 解析）。自动清理连字（`fi`/`fl`/`ff`）、软连字符与断行连字符，合并下沉小字号化学下标，同时保留科学符号与希腊字母。
- **数据表**（`B:r<row>`、`Bs3b6:r<row>` 等）：支持 CSV/TSV（含标题横幅跳过、分号分隔、含逗号引号）、JSON 与多工作表/多水平分块 `.xlsx` 工作簿（纯 Python 标准库 XML 解析，按空列划分并排数据块、展开纵向 `<mergeCells>`、解析局部表头并保留精确 Excel 单元格坐标如 `Figure 3!AK6:AM6`，绝不串块覆盖），逐行保留原始数值字符串。
- **工单与 JSON 契约**（`W:/<pointer>`）：展平为 JSON Pointer 叶节点，使修改请求、受保护 ID 与必选要素均可直接引用溯源。
- **原稿 SVG**（`S:#<id>`）：按原始 XML `id` 索引全部实时 `<text>`、`<marker>`、CSS 解析后的连接线、命名 `<g>` 容器与基础图元。

`ledger.txt` 中的每个实体（`node` 或 `group`）均由 `figkit/evidence.py` 逐项审计：
- **`PR1`**：每个被引用的 `@<unit_id>` 必须在 `evidence_units.json` 中真实存在。
- **`PR2`、`PR3`、`PR4`**：标签或 `cond=` 中的每个实质性实体名（支持词形变化词干匹配）、量化数值（或经 `DT6` 验证的 `calc` 派生值）与计量单位，均须在 Unicode/希腊字母/连字符归一化后真实出现于源材料。虚构编号、数值或单位直接判 `none`（`FAIL`）并禁止绘制；主干已落地但附带非原文解释性短语的标签降级为 `weak` 并记入 `human_confirmation`，避免盲目切断因果图。
- **`PR5`（断言级条件-数值共现）**：当单个断言同时携带多个数值或条件（如指标数值与实验工况）时，校验二者是否同现于同一条原文句子或同一数据行（绝不跨句拼接），防止指标与条件张冠李戴。
- 词项虽见于全文但不在所引句窗内的实体标为 `weak`，照常绘制并转交 `human_confirmation` 复核。

---

## 关系建模（Relation Modeling）

科学关系以强类型、有方向、带条件的账本条目表达（`edge <src> <op> <dst> verb="..." basis=... cond="..." why="..." @<unit_id>`），受 6 运算符语法（`->`、`-|`、`--`、`=>`、`..>`、`<->`）及强制嵌套约束（`in=<group_id>`）共同约束。

七项自动化科学判读检查（`JD1`-`JD7`）、跨学科节点类型检查（`NT1`）与关系语法检查（`RL1`-`RL7`）基于中英双语词典（`presets/lexicon.json`）运行：

1. **`JD1` 触发动词与参与实体**：核验 `verb=` 是否以原文、不规则动词族或词首词干族出现在所引句（或同页紧邻句）中，且起点/终点参与实体出现在引用窗内。
2. **`JD2` 极性与扰动翻转**：核验动词极性与所画运算符是否一致（内置氧化还原 "reduction" 与双重否定稳定机制保护）。在 `basis=perturbation` 下，若**野生型（WT）**起点实体附近出现功能缺失线索（`knockout`/`knockdown`/`deletion`/`deficiency`/`loss of`/`inhibitor`/`sh<Gene>`/`si<Gene>`/`敲除`/`敲低`/`缺失`），自动执行逻辑翻转（缺失致下游升高 => `-|`；缺失致下游降低 => `->`）；若起点节点**本身**即敲除体或抑制剂，则保留实测直接极性，防止二次误翻。
3. **`JD3` 方向与语态**：逐分句检测被动语态（`X is inhibited by Y`、`X被Y抑制`、`X由Y激活`）、连字符施事修饰（`Y-induced X`）及主动主宾倒置。
4. **`JD4` 否定检测**：检测触发词前的否定词与被动否定（自动排除动词后 `"without affecting Y"` 及强调句 `"not only"`/`"不仅"`），硬性禁止在正向箭头 `->`/`=>` 上绘制否定动词。
5. **`JD5` 推测语态**：在触发动词 75 字符词边界窗口内检测推测提示词（`may`/`might`/`suggests`/`putative`/`propose`/`hypothesize`/`可能`/`提示`），自动跳过日期 `"May 2024"` 与子串误触。
6. **`JD6` 扰动理由与目标一致性**：要求每条 `basis=perturbation` 边在 `why="..."` 中写明被扰动对象与实测结局，核验原文实际被扰动靶点与 `edge.src` 一致，并在混合回补段落中按最近线索距离判定。
7. **`JD7` 理由/豁免合规性与 `NT1` 领域类型**：拦截图文自相矛盾的 `why=`、滥用 `ok=` 豁免、存在正文证据却偷用 `basis=workorder`，以及将无机催化位点/电极误标为 `protein`/`kinase`（`NT1`）。
8. **`RL2` 包含关系禁画边**：拒绝将包含/定位类动词（`located in`/`part of`/`subunit of`/`位于`/`属于`）画为连线，强制改用 `in=<group_id>` 嵌套表达。

任何检查冲突均可在账本中直接修正，或在确有必要时通过 `ok=<sign|direction|negation|hedge|perturbation>` 配合 `why="..."` 留痕覆写，形成可审计决策链。

---

## 布局约束（Layout Constraints）

`figkit/layout.py` 采用「粗网格语义提示 + 确定性出版级几何求解」混合架构：模型仅提供表达科学层级的粗略 `at=row,col` 坐标（缺省时自动退化为分组因果分层布局），几何引擎严格执行出版规范：

- **盒宽与字号（`LY2`、`LY6`）**：节点盒宽遵守单词不截断底线与 `qty=` 比例叠层；按目标印宽折算后的有效印刷字号不低于 `5.0 pt`（Cell/ACS 预设 `>= 6.0 pt`）；化学式、离子价态与单位指数采用相对 `dy` 的真实 `<tspan>` 上下标（`svgout.py`）。
- **无重叠容器与边线（`LY1`）**：分组框完整包裹成员并预留标题栏，外边框最后绘制以保证四角圆润清晰；自动布局下同级分组绝不交错。
- **避障正交/平滑路由（`LY3`、`LY4`、`LY9`、`LY10`）**：按边端均匀分配端口、精确锚定非矩形轮廓（`diamond`/`ellipse`/`hexagon`/`pill`）、避开节点内部与分组边框共线叠加、同侧回环保持 `>= 22 pt` 充足外伸、保护分组标题不被连线穿越（`LY9`）、确保折线末端进入箭头的直段不挤压（`LY10`），并将边标签胶囊与节点、箭头和边框错开。
- **画布边界与线宽（`LY5`、`LY7`）**：画布自动外扩容纳绕行通道与标签，并自动补偿超宽图缩放后的最小印刷线宽（`>= 0.5 pt`）。
- **锁布局局部编辑（`VE1`-`VE4`）**：`edit` 指令严格复用 `v1` 的锁定节点坐标生成 `versions/v2.svg`，将视觉改动严格隔离至目标元素。

---

## 图例映射（Legend Mapping）

所有图例均由图中实际出现的运算符与数据类别动态生成，绝不套用死模板：

- **示意图视觉语法图例**：仅收录 `ledger.edges` 实际使用的运算符，严格区分实线关系与保留极性的虚线推测关系（`-| basis=hedged` -> 虚线 T 型抑制，`-> basis=hedged` -> 虚线箭头），并在出现 `basis=perturbation` 时附加扰动推理说明。多面板图中，示意图图例自动嵌入 Panel `a` 内部（位于数据 Panel `b` 上方）。
- **数据分类图例与色标**：严格按绑定数据表的实际类别或序列生成，采用色盲友好的克制顶刊配色（`presets/palettes.json`），多曲线叠加「颜色 + 标记形状」双重编码，热图生成连续色条。

---

## 导出检查（Export Compliance Checks）

每份导出产物写盘后均执行客观量化测量（`figkit/measure.py`、`figkit/svgin.py`）：

- **SVG 可编辑性（`ED1`-`ED4`）**：核验实时 `<text>` 数量、零重复 ID、语义分层 `<g>` 完备性及零 `<image>` 栅格套壳。
- **几何回读核验（`RL3`-`RL7`）**：直接从成品 SVG 原始几何（`<polyline>`/`<path>`/`<polygon>`/`<line>`/`<circle>`/`<rect>`）反向解析每条边的起止点是否紧贴源/目标轮廓、箭头形状是否匹配运算符、以及每个 `in=` 节点是否严格落入所属分组框内。
- **PNG 光栅审计（`EX1`-`EX2`）**：纯 Python 读取 `IHDR` 与 `pHYs` 校验 DPI，并逐盒扫描每个节点、分组标题与边标签区域的解码 RGB 墨迹像素。
- **PDF 矢量审计（`EX3`-`EX5`）**：校验 MediaBox 物理毫米尺寸、字体嵌入状态（未嵌入 Base14 字体判 `EX4=fail`）以及逐元素可选中 Unicode 文本（写入 `content_map[i].export_check`）。
- **色彩、完整性与契约核验（`EX6`-`EX7`、`LG1`、`RL6`、`LY1`-`LY10`、`SC1`、`CP1`-`CP6`、`CT1`-`CT3`、`WO1`）**：诚实声明 RGB、核验工单要求格式齐全、零账本语法错误（`LG1`）、零静默丢弃元素（`RL6`）、零节点/分组/标签重叠（`LY1`）、缩放后有效字号与线宽达标（`LY6`-`LY7`）、零孤立节点（`LY8`）、零穿越分组标题（`LY9`）、零挤压箭头（`LY10`）、比例尺诚实性（`SC1`）、工单必选要素覆盖（`CP1`）、图注/比例声明（`CP4`）、原稿/数据修改实盘核验与 `before_after.png`（`CP5`）、必选数据面板绑定（`CP6`）、工单防篡改 SHA-256（`WO1`）及输出契约一致性（`CT1`-`CT3`）。

---

## 从文字描述解析实体关系（Parsing Entity-Relation Graphs from Text）

为在精简扫描输出的同时最大化目标图关系召回率，`figkit/ingest.py` 执行 4 层配额分层检索（`top_k=65`）：
1. 目标图注、规范化 `figure_id` 直接命中句（兼容 `figure03`/`Fig. 3`/`Figure 3`/`图3` 及跨工单/任务书隔离）及目标图所在页的紧凑关系句。
2. 首页摘要/结论区按阅读顺序命中的核心实体与机制动词句。
3. 逐项 `required_elements` 保底配额（每项取前 3 条高分句）。
4. 功能缺失扰动专项配额（`knockout`/`knockdown`/`deletion`/`deficiency`/`loss of`/`aggravates`/`abolish` 等）及种子句相邻上下文扩展（`s-1`、`s+1`），防止跨句主谓割裂。

模型仅需阅读 `/app/work/brief.md`，对缺失实体、条件或扰动证据运行 `fig.py find`，随后编写带 `@<unit_id>` 的 `ledger.txt`，由 `fig.py build` 自动强制执行 `PR1`-`PR5` 与 `JD1`-`JD7`。

---

## 数据表驱动图例重绘（Data-Table-Driven Legend and Panel Redrawing）

`figkit/data.py` 将 CSV、TSV、多表多行分组表头 `.xlsx` 或 JSON 数据表直接绑定至 2D 多面板图表（`panel ... chart=bar|line|hbar|scatter|heatmap|box`、`scale=linear|log`、可选 `fit=linear` 线性趋势线，支持正负值与对数跨量级）及示意图节点填色（`data ... map=fill`）：
- 严格按源表原始数值与配对误差列绘制，严禁擅自进行统计检验或平滑插补。
- 每个数据柱/点与误差棒均在 SVG 中写入 `data-row`、`data-category`、`data-value`、`data-color` 属性，并在 `content_map.json` 中记录表名与单元格坐标溯源。
- 每次构建自动运行 7 项数据核验：`DT1`（图例/色条与已绘类别一致）、`DT2`（已绘类别与有效源表行一致）、`DT3`（离散类别色彩可区分）、`DT4`（配对误差列核验 + 成品 SVG 柱/点/箱线/热图与误差棒端点几何反读）、`DT5`（单单元格变更传播证明：改值后自动生成 `versions/v2_data_update.svg` 与同渲染器 `before_after.png` 并验证仅目标图元精确移动）、`DT6`（`calc` 派生差值/比值/倍率/百分比/百分点算术核验）、`DT7`（语义坐标轴标题审查，拒绝未命名列占位符）。

---

## 导出前合规检查（Pre-Export Compliance Verification）

在定稿 `result.json` 之前，`fig.py build`/`patch`/`check` 生成统一合规剖面（`compliance_report.json` 与 `result.json["compliance_checks"]`），每项检查统一记录核心 6 键 `{id, target, method, expected, observed, verdict}`（及可选 `target_source`）与严格四态结论（`pass | warn | fail | not_run`）：
- 目标参数解析优先级：`workorder` -> 命名期刊 `preset`（`presets/journals.json`）-> 声明的 `default`。
- 导出梯队（Playwright Chromium -> Chromium CLI -> PyMuPDF -> `svg_tools` -> 同源 TIFF/EPS -> matplotlib -> 标准库降级）必须通过后置实测方可采纳；缺失导出时所有依赖检查如实标为 `not_run`，绝不伪报 `pass`。
- `fig.py check` 直接对磁盘真实文件（`figure.svg`、`figure.png`、`figure.pdf`）执行实盘核验：用 SHA-256 `artifact_hashes` 拦截陈旧缓存、空文件/缺失导出判 `EX3`-`EX7` 失败、缺失误差棒或零图元面板判 `DT1`-`DT4` 失败、校验 PDF 物理宽高（`EX3`）、校验工单防篡改（`WO1`）与比例尺诚实性（`SC1`），并在沙箱临时目录执行 `< 3 s` 20 项运行内自检（`figkit/selfcheck.py`），最后同步刷新 `REPORT.md` 与 `<= 32 KB` 无损去重 `result.json`。

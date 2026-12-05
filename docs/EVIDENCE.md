# 核验证据与缺陷检测协议（Verification Evidence & Protocol）

本文说明每次真实任务运行自动产出的运行内可核验证据（`build_history`、`rework_record`、`compliance_checks` 与 `selfcheck`），以及 20 项内置注入缺陷核验矩阵和对照评测协议。所有结论均以实际运行产物为准，文字说明不替代运行证据。

## 每次运行自动产出的运行内证据

1. **`build_history`**：逐次记录同一任务内的 `build`/`patch` 调用结果（`pass_count`、`warn_count`、`fail_count`、`failed_checks` 与 `fixed_since_prev`），直接呈现「发现问题 -> 修复闭环」轨迹。
2. **`rework_record`**：记录人工确认条目数、编辑元素占总元素比例（锁布局修改与原稿补丁均保持 `redrawn: false`）以及单命令重导出入口（绑定数据表时同时记录 `DT5` 单格传播核验）。
3. **`selfcheck`（`fig.py check`）**：在实时沙箱的独立临时目录中运行（`< 3 s`），先验证干净基线通过，再逐一注入下列 20 项缺陷并记录实测判决。

## 20 项缺陷注入核验矩阵（20-Defect Injection Matrix）

| # | 注入缺陷类型 | 注入位置 | 核验编号 | 预期判决 |
| --- | --- | --- | --- | --- |
| 1 | 极性反转 | 账本运算符与原文冲突（对 `"inhibits"` 误画 `->`）；箭头 `<polygon>` 与 `-\|` 冲突 | `JD2`, `RL4` | `fail`, `fail` |
| 2 | 方向颠倒 | 账本顺序与被动语态冲突（`"is activated by"`）；反转 `<polyline>`/`<path>` 端点 | `JD3`, `RL3` | `fail`, `fail` |
| 3 | 包含关系误画连线 | 账本边使用包含动词 `"located in"` | `RL2` | `fail` |
| 4 | 箭头未落在目标轮廓 | 将 `<polyline>`/`<path>` 端点偏离目标节点轮廓 | `RL3` | `fail` |
| 5 | 节点重叠 | 平移两节点盒使其相交 | `LY1` | `fail` |
| 6 | 文本溢出节点盒 | 未换行超宽标签超出所在盒宽 | `LY2` | `fail` |
| 7 | 图例与数据类别不符 | 篡改 SVG 图例条目使其偏离数据表 | `DT1` | `fail` |
| 8 | 类别颜色冲突 | 为两个不同离散类别赋予相同填色 | `DT3` | `fail` |
| 9 | 纯栅格套壳 SVG | SVG 仅含 `<image>` 且实时 `<text>` 数为 0 | `ED4` | `fail` |
| 10 | PDF 字体未嵌入 | PDF 使用未嵌入的 Base14 Helvetica | `EX4` | `fail` |
| 11 | PNG 分辨率不足 | 目标 300 DPI 但实际按 72 DPI 光栅化 | `EX1` | `fail` |
| 12 | 空白 PNG | 全白 300 DPI PNG，标签盒内零墨迹 | `EX2` | `fail` |
| 13 | 条件与数值张冠李戴 | 单个节点混拼两条不同原文句的数值与工况 | `PR5` | `fail` |
| 14 | 正向箭头配否定动词 | `edge a -> b verb="does not activate"` | `JD4` | `fail` |
| 15 | 扰动靶点错配 | 所引句扰动对象为 `Delta`，却挂在起点 `Alpha` | `JD6` | `fail` |
| 16 | 无机体系误标蛋白类型 | 无机 `TiO2 Active Site` 被标为 `type=protein` | `NT1` | `fail` |
| 17 | 配对误差列错绑 | 序列 `Alpha_val` 误绑 `err_Beta` 而非 `err_Alpha` | `DT4` | `fail` |
| 18 | 传播测试行键缺失 | `run_propagation_proof` 指向不存在的行键 | `DT5` | `fail` |
| 19 | 派生算术不符 | `calc op=ratio` 宣称 `20 / 10 = 5.0` | `DT6` | `fail` |
| 20 | 篡改受保护 SVG 元素 | 补丁尝试修改 `protect` 清单中的元素 ID | `VE1` | `fail` |

## 可复现工程门禁（可在本地直接复跑）

| 验证门禁 | 复跑范围 | 核验目标 |
| --- | --- | --- |
| **自检与缺陷注入** | `python3 fig.py selftest`（20 项缺陷 + 干净基线 + 最小示例） | `< 3 s` 内全部预期 `fail` 检出且基线无误报 |
| **确定性用例集** | `examples/minimal/` 与 `examples/caseset/case01..05.json` | 与 `examples/caseset/INDEX.md` 的 SHA-256 逐字节一致且 `fail=0` |
| **数据绑定与传播（`DT1`-`DT7`）** | CSV/XLSX 驱动的 6 类图表与对数面板 + 单格改值 | 图元几何与误差棒端点吻合源表；单格改值仅目标图元更新 |
| **原稿 SVG 字节保真补丁** | 第三方 Inkscape SVG（`protect` + `old=` 校验） | 编辑跨度外字节 100% 一致；错误 `old=` 与受保护 ID 修改全部拦截 |
| **渲染路径降级** | 通过 `FIG_DISABLE_ROUTES` 逐级关闭 Chromium -> PyMuPDF -> matplotlib -> fallback | 每级均产出合法 `result.json`；缺失导出诚实标为 `not_run` |

## 对照评测协议（启用 vs. 未启用 Skill）

在相同基准用例上对比启用与未启用 `schematic-ledger` 的运行表现时，建议按以下协议执行：
1. 在完全一致的模型、提示预算与时间上限下对同一用例重复运行多次。
2. 对照独立复核的金标准账本，量化统计关系精确率、关系召回率（要求极性与方向完全正确）、跨次关系集合一致性、证据召回率、越界虚构标签数、模型请求次数与端到端耗时。
3. 按具体失效类型逐项计数对比（极性反转、方向颠倒、包含画边、无源标签、导出缺失、布局重叠、非保真重绘）。

# 工程踩坑与可复用实践（Engineering Lessons & Reusable Practices）

本文总结 `schematic-ledger` 研发与测试中经实测验证的十条通用工程经验，可直接迁移至其他科研图表与文献自动化工作流。

## 1. 以句级 ID 溯源，绝不要求大模型手抄 PDF 引文
让模型直接复述原文并做字面匹配，极易因 PDF 连字（`fi`/`fl`）、断行连字符、希腊字母（`α`/`β`/`χ`）及空白差异导致大量误杀。先将全部输入文件确定性切片为句级 ID（`A:p3.s12`），再由脚本反查原文，既保证 100% 精确溯源，又让账本编写大幅提速且零拼写漂移。

## 2. 扰动线索检测必须局部锚定至起点实体附近
在多面板复合图注中，Panel `a` 的功能缺失实验（如某显性负突变体）常与 Panel `h` 的无关直接激活处于同一段落。将功能缺失线索检测（`JD6`）限定在边起点实体周边的字符窗口内（并排除括号旁注），既能消除跨面板误报，又能精准拦截未翻转方向的敲除/敲低极性错误。

## 3. 严格区分被动语态与连字符施事修饰
英文科技文献中，`"X is inhibited by Y"` 将目标置于动词前、施事置于 `"by"` 后，而 `"Y-induced X"` 则将施事紧贴在 `"-induced"` 之前、目标置于其后。将两类句式分别建模，才能避免 `JD3` 方向核验发生误判。

## 4. 无头 Chromium 中直接内联 SVG XML，禁用 `<img src="file://">`
在 Playwright `page.set_content()` 中通过 `<img src="file://...">` 加载本地 SVG 会受 Chromium `about:blank` 源隔离策略静默阻断，产出空白破图 PNG。剥离 XML 声明与 `<!DOCTYPE ...>` 后将 `<svg>...</svg>` 直接内联至 HTML 文档，可在单次浏览器启动内同步获得像素精确的 300 DPI PNG 与嵌入式 TrueType 矢量 PDF。

## 5. 居中行内 `<tspan>` 上下标只用相对 `dy`，禁用绝对 `y`
在 SVG `<text text-anchor="middle">` 中，若对非首行内 `<tspan>` 设置绝对 `y="..."`，规范会将其视为新的文本块并重新居中，导致上下标直接叠压在主字符上。仅在每行首个 `<tspan>` 上设定 `x`/`y`，化学下标与单位指数统一使用相对 `dy` 偏移，既能清晰排版 `CH3NH3PbI3`、`SnO2-Ti3C2`、`cm-2`，又保持完整可检索的 `itertext()`。

## 6. 分组边框最后绘制，并在路由代价中惩罚边框共线
先画虚线外框再覆盖填充标题矩形，会遮断容器左上与右上圆角；正确顺序是底色填充 -> 内缩顶部圆角标题 `<path>` -> 最顶层绘制外框 `<rect>`。同时在正交布线中将分组四边设为高代价区，可彻底杜绝绕行连线贴着容器边框共线叠压。

## 7. 原始字节跨度级补丁完整保护第三方 Inkscape/Illustrator SVG
将第三方 SVG 经 `ElementTree.tostring()` 重序列化会改写命名空间前缀、属性顺序、空白与编辑软件元数据，破坏差异可审性。在原始 UTF-8 文本中精确定位目标元素 ID 的起止字节跨度并原地替换，可确保未改区域 100% 逐字节不变。

## 8. 命令行输出保持短小精炼，结论与下一步放末尾
Agent 执行框架通常会截断长 stdout 的头部而保留尾部。将命令输出控制在 `<= 40` 行（`scan <= 80` 行），把明细表落盘至 `/app/work/brief.md` 与 `/app/output/REPORT.md`，并在最后一行固定输出 `Elapsed:` 与 `Next:`，可确保关键报错永不被截断。

## 9. PyMuPDF 降级前展平 SVG 渐变，且 `result.json` 先无损去重再裁剪
在缺少无头 Chromium 的精简 Linux 容器中，PyMuPDF（`fitz`）对 `<linearGradient>` 渲染不稳定，可能将浅色卡片画黑并触发 `EX2`；仅在内存中为 PyMuPDF 路径展平渐变即可在不改动 `figure.svg` 的前提下保持明亮清晰。同理，`result.json` 受 32 KB 上限约束时，优先做无损去重（`source_excerpts`、`source_files`、`export_check_summary`、配对 `data_marks` 合并与 `indent=1` 多行 JSON），再考虑逐级瘦身，可完整保住 6 键 `compliance_checks` 与元素级 `locator`。

## 10. 将 `SKILL.md` 与 `brief.md` 控在 8 KB 以内防止工具截断
不少 Agent 框架将单次文件/工具读取截断在 `8,192 B`。将 `SKILL.md`（`<= 7.2 KB`、`< 60` 行）、`docs/GRAMMAR.md`（`~6.7 KB`）、`work/brief.md`（`<= 7.4 KB`，完整版存 `brief_full.md`）与 `scan` stdout（`<= 5.5 KB`）稳稳控制在 8 KB 红线内，可确保核心规则、异常语法与即用表格片段不被截断；同时对大图采用 `ledger_a.txt` + `ledger_b.txt` 分片起草，彻底规避 16,384-token 输出卡死。

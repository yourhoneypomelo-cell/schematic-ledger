# 维护、扩展与能力边界（Maintenance, Extension & Limits）

## 技能包目录架构

- `fig.py`：统一命令行入口（`scan`、`find`、`build`、`svg`、`patch`、`check`、`selftest`），负责耗时预算提示与短输出控制。
- `figkit/`：14 个单一职责的纯 Python 标准库内核模块（`contract`、`ingest`、`evidence`、`ledger`、`layout`、`icons`、`data`、`svgout`、`svgin`、`patch`、`export`、`measure`、`report`、`selfcheck`）。
- `presets/`：实时加载的声明式 JSON 配置（`journals.json`、`palettes.json`、`grammar.json`、`lexicon.json`）。
- `templates/`：5 份即改即用的起始模板（机制图、流程图、结构图、数据图表、原稿 SVG 补丁）。
- `examples/`：`minimal/` 端到端最小可运行示例与 `caseset/` 合成金标准用例集。

## 扩展声明式资源

### 扩充关系动词与中英双语线索（`presets/lexicon.json`）
- 在 `polarity_stems.positive`、`negative`、`binding`、`conversion` 或 `containment` 中按需补充英文词干前缀（如 `"acetyla"`、`"ubiquitinat"`）或中文短语。
- 避免向 `hedge_cues` 添加过于宽泛的常规报道动词（`indicate`/`show`/`demonstrate`），并避免将表观遗传机制词（`silencing`）误加进 `perturbation_loss_cues`。
- 每次改动词典后须运行 `python fig.py selftest` 回归验证。

### 新增期刊预设（`presets/journals.json`）
- 务必直接查验出版商官方作者指南，严禁凭记忆填写版心宽度或 DPI。
- 完整登记 `width_mm`、`max_height_mm`、`font`、`min_font_pt`、`min_stroke_pt`、`dpi_raster`、`formats`、`color_mode`、`source_url` 与 `verified_date`。

### 新增导出路径或合规检查
- 任何新增至 `figkit/export.py` 的导出路径必须通过写盘后实测（`measure_png`/`measure_pdf`）方可采纳，并支持经 `FIG_DISABLE_ROUTES` 禁用以配合 Gate F 降级测试。
- 任何新增合规检查均须遵守 `{id, target, target_source, method, expected, observed, verdict}` 完整结构（四态 `pass | warn | fail | not_run`），严禁未实际执行就返回 `pass`。

## 能力边界与当前限制

1. **Python 兼容性**：核心引擎基于 Python 3.8+ 标准库，无强制第三方依赖。
2. **数据图表范围**：数据面板支持 6 类图表（`bar`、`line`、`hbar`、`scatter` 含可选确定性 OLS `fit=linear`、`heatmap` 与原始/汇总双模式 `box`）、`scale=linear|log`（含次级十进制刻度）、多序列配对误差棒与 2D 多面板网格（`at=r1-r2,c1-c2`），并与 `matplotlib` 回退路径功能对齐。
3. **带连线的原稿平移补丁**：`move` 默认检测并上报悬空连线（`dangling_connectors`），同时支持显式启用的字节保真 `move <id> dx=.. dy=.. reattach=true`（含三次贝塞尔 `C`/`S` 切线手柄同步平移）、`swap-marker` 与按比例 `rebar`。
4. **色彩空间**：仅支持 RGB 输出；CMYK 印前分色不在本技能范围内，遇请求时诚实标记 `EX6=warn`。
5. **统计计算**：严禁执行未经授权的假设检验或统计重算，数据表数值严格按原文呈现。

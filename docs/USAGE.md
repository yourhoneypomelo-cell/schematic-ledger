# 使用说明（Usage Guide）

## 目录与环境变量约定

所有命令默认采用标准沙箱路径，本地调试可通过环境变量覆盖：

| 环境变量 | 默认路径 | 用途 |
| --- | --- | --- |
| `FIG_INPUT` | `/input` | 只读输入材料目录（`case.json`、`task.md`、工单、PDF、数据表、原稿 SVG） |
| `FIG_WORK` | `/app/work` | 中间工作区（`brief.md`、`evidence_units.json`、`ledger.txt`、`patch.txt`、`tools.json`、`build_history.json`） |
| `FIG_OUT` | `/app/output` | 最终交付目录（`figure.svg`、`figure.png`、`figure.pdf`、`versions/`、`content_map.json`、`compliance_report.json`、`edit_record.json`、`REPORT.md`、`result.json`） |
| `FIG_DISABLE_ROUTES` | *(未设置)* | 降级测试专用，逗号分隔需禁用的导出路径（`chromium,pymupdf,matplotlib,fallback`） |

## 命令参考

### 1. `fig.py scan`
清点 `/input` 全部文件，兼容 list、mapping、JSON-Schema 或无契约形态的 `case.json`，将全部文档、数据表（`.csv`/`.tsv`/`.xlsx`）、工单与原稿 SVG 切片为稳定证据 ID；自动识别工作流模式（`provided_svg_patch`、`raster_rebuild`、`schematic_plus_data`、`locked_edit_v2`、`schematic_generate`）；按分层配额生成 `/app/work/brief.md`（含表格预览与即用片段）和 `brief_full.md`，渲染 PDF 整页图及紧裁剪图（`*_crop.png`），探测导出工具与字体写入 `/app/work/tools.json`，生成初始 `/app/work/ledger.txt`（如提供可编辑 SVG 则额外生成 `svg_inventory.json` 与 `patch.txt`），记录 `.scan_start_ts`，并在数秒内写出合法的阶段性 `/app/output/result.json`。标准输出限制在 `<= 80` 行，末尾固定打印 `Elapsed:` 与 `Next:`。

### 2. `fig.py find TERM1 [TERM2 ...] [--limit N]`
当 `brief.md` 顶部未收录某个实体、条件、数值或 SVG 元素时，对 `/app/work/evidence_units.json` 执行关键词排序检索。输出 `<= 40` 行，末尾打印 `Elapsed:` 与 `Next:`。

### 3. `fig.py build [--ledger PATH ...] [--dpi 300] [--no-export]`
读取 `/app/work/ledger.txt`（或按序合并 `ledger*.txt` / 显式 `--ledger`），依次执行语法（`LG1`）、溯源（`PR1`-`PR5`）、派生算术（`DT6`）与科学/领域判读检查（`JD1`-`JD7`、`NT1`、`RL1`-`RL2`、`RL6`）；过滤未溯源行（任一丢弃即标 `RL6=fail`）；执行确定性布局（含 `edit` 行时锁定坐标生成 `v1 -> v2`）与数据面板绑定（6 类图表与 2D 网格，`DT1`-`DT7`）；写出分层 `figure.svg`；经单浏览器融合导出 PNG/PDF（及按需 TIFF/EPS）并执行 Chromium DOM 审计（`VE5`）与自定义 `output_contract` 文件名镜像；完成 SVG 几何回读（`RL3`-`RL7`）与全量合规实测（`LY1`-`LY10`、`SC1`、`ED1`-`ED4`、`EX1`-`EX7`、`CP1`-`CP6`、`FN1`、`WO1`）；追加 `build_history.json`，并原子写入 `content_map.json`、`compliance_report.json`、`REPORT.md` 与 `result.json`。输出 `<= 40` 行，包含 `FAILED_CHECKS`、字符网格简图、指标、耗时与下一步建议。

### 4. `fig.py svg FILE`
解析第三方原稿 SVG（支持绝对路径或相对 `FIG_INPUT` 路径），列出全部实时 `<text>` ID、坐标、填色、`<marker>`、命名 `<g>`、图元与连接线，并判断是否为纯栅格套壳，将完整清单保存至 `/app/work/svg_inventory.json`。

### 5. `fig.py patch [--svg PATH] [--patch PATH] [--dpi 300] [--no-export]`
按 `/app/work/patch.txt` 指令（`protect`、`set`、`style`、`attr`、`move`、`swap-marker`、`rebar`、`add`、`remove`）对原稿 SVG 执行原始字节跨度级保真修改（未改字节 100% 一致，完整保留多 `<tspan>` 排版与 CSS 优先级），校验 `old=` 与受保护 ID（`VE1`），将原始文件完好留存于 `versions/original.svg`，生成同渲染器 `before_after.png`，导出 PNG/PDF 并执行差分 DOM 审计（`VE5`），逐项验证工单修改（`CP5`）并刷新全部审计产物。

### 6. `fig.py check`
直接面向磁盘真实交付文件执行终盘核验（SHA-256 `artifact_hashes` 防缓存陈旧、PNG/PDF 物理尺寸与墨迹实测、SVG 数据图元/误差棒/图例/关系几何回读、`edit_record.json` 与 `before_after.png` 存在性、`WO1` 工单 SHA-256 未篡改校验），按 `case.json` 校验 `result.json` 必需字段（`CT1`-`CT3`），在临时目录运行 `< 3 s` 20 项注入缺陷自检并写入 `selfcheck_record.json`，同步更新 `REPORT.md` 与 `result.json`，输出 `<= 40` 行终审摘要。若环境具备看图工具，提交前目视复核一次 `/app/output/figure.png`（及 `before_after.png`）。

### 7. `fig.py selftest`
在临时目录运行 20 项缺陷自检与内置最小示例的确定性重建。用于安装后自检，日常解题运行中无需手动调用。

## 审阅与快速复核路径（3 分钟内）

1. 打开 `/app/output/result.json`：直读前 10 行（`summary`）、`status`、`compliance_checks`、`exceptions`、`build_history`、`rework_record` 与 `selfcheck`。
2. 打开 `/app/output/REPORT.md`（`<= 150` 行）：核对含完整原文摘录的关系表、可追踪决策与编辑记录、完整性核验表（`CP1`-`CP6`）、机器实测核验矩阵及 `human_confirmation` 列表。
3. 在 `/app/output/content_map.json` 中抽查 3–5 个元素 ID：确认其对应 `figure.svg` 中的 `<g id="...">`，具备有效 `source_id`/`locator`，且 `pdf_text_found: true`、`png_ink_present: true`。
4. 若为编辑类任务，对照检查 `/app/output/edit_record.json`、`/app/output/before_after.png` 与 `versions/v1.svg`（或 `versions/original.svg`）。

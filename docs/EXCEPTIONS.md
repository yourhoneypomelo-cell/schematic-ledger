# 异常处理与降级矩阵（Exception Handling Matrix）

在 `scan`、`build`、`patch` 或 `check` 过程中遇到的所有异常，均严格归入 `result.json["exceptions"]` 的三大标准类别（`missing_material`、`undecidable`、`run_failure`），并据实测结论诚实计算 `status`，绝不掩盖任何失败项。

## 异常分类标准

| 异常类别 | 语义定义 | 对 `status` 的影响 |
| --- | --- | --- |
| `missing_material` | 关键原始文件缺失或不可读，或工单必选要素在 `/input` 中完全缺乏支持证据。 | 设为 `partial`（若无法产出任何图件则为 `failed`） |
| `undecidable` | 原始文献陈述相互冲突（`gap conflict`），或证据含糊无法支撑确定方向关系。 | 拒绝画成确定性实线箭头，记录全部冲突证据 ID |
| `run_failure` | 某导出路径、外部转换器或工具运行失败或超时。 | 若任一工单要求格式缺失则设为 `partial` |

## 典型异常处置矩阵

| 异常场景 | 检测机制 | 自动处置动作 | 落盘位置 |
| --- | --- | --- | --- |
| **1. 原始材料缺失或扫描 PDF 无文本层** | `fig.py scan`（`extract_pdf_units` 提取到 0 文本单元） | 若已安装 `tesseract` 自动尝试 OCR；否则记录未读页/文件，仅绘制已有其他来源证实的内容，并提示用 `gap missing` 声明缺口。 | `exceptions.missing_material`；`status="partial"` |
| **2. 原文陈述相互矛盾** | 阅读 `brief.md` 对立候选句 + `JD2`/`JD4` 判读冲突告警 | 写作 `gap conflict about=<id> note="..." @id1,id2`，严禁对争议关系绘制确定性实线箭头。 | `exceptions.undecidable`（附双侧证据 ID）；`uncertainty` |
| **3. 数据表与工单图例不一致** | `DT1`（图例 vs. 已绘类别）与 `DT2`（已绘类别 vs. 源表行） | 数据面板图例与配色始终以数据表真值为准（`figkit/data.py`），若工单图例与表冲突则按表覆盖并提请人工确认。 | `compliance_checks`（`DT1`/`DT2`）；`human_confirmation` |
| **4. 请求字体缺失** | `fig.py scan` 字体探测（`/app/work/tools.json`）+ `build` 阶段 `FN1` | 自动启用通用 Arial 等度量回退栈（`Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif`，含中文时追加 CJK 无衬线回退），并记录原请求字体与替代字体。 | `compliance_checks`（`FN1=warn`）；`human_confirmation` |
| **5. 导出渲染路径失败** | 写盘后实测（`measure_png`/`measure_pdf`）驱动梯队降级：Chromium -> PyMuPDF（含渐变展平）-> `svg_tools`（`cairosvg`/`rsvg-convert`/`inkscape`）-> matplotlib -> 标准库降级 | 自动记忆损坏的 Playwright 实例并顺延下一路径；若全部导出路径不可用，仍交付可编辑 `figure.svg`，诚实记录缺失格式并将依赖检查标为 `not_run`（绝不伪报 `pass`）。 | `exceptions.run_failure`；`EX1`/`EX7=fail`；`EX2`-`EX5=not_run`；`status="partial"` |
| **6. 必选要素在原材中不存在** | `PR1`-`PR5`（无效 ID、越界词/数/单位或条件错配）+ `CP1` | 校验失败的账本行从 `figure.svg` 剔除（`filter_drawable_ledger`）并报出行号；缺项写作 `gap missing`。 | `compliance_checks`（`PR1`-`PR5=fail`）；`exceptions.missing_material`；`status="partial"` |
| **7. 给定原稿仅含栅格图片** | `figkit/svgin.py` 检出 `<image>` 且实时 `<text>` 数为 0（或 `/input` 仅提供 PNG/JPG） | 严禁冒充原稿矢量保真；转入基于证据的可编辑矢量重建，如实写入 `rebuilt_from_raster: true` 与 `original_preserved: false`。 | `edit_record.json`；`human_confirmation` |
| **8. 未知 `output_contract` 结构** | `figkit/contract.py`（自动兼容 `list`/`mapping`/`json-schema`/缺失） | 动态适配字段名与声明类型、保留未知自定义键并记录形态说明。 | `exceptions.notes` |
| **9. 运行时间预算告急** | 每条命令末尾基于 `.scan_start_ts` 播报已用秒数 | `< 420 s` 精修；`420-660 s` 仅修 `FAIL`；`>= 660 s` 立即停止修改并执行 `fig.py check`。每次命令均原子落盘 `result.json`，确保随时中断也留存完整阶段产物。 | `run_record.elapsed_s`；`result.json` |

## 人工确认（`human_confirmation`）收敛策略

`result.json["human_confirmation"]` 保持精简去重，仅收录自动化规则无法独自拍板的边界事项：弱证据条目（`weak`）、显式覆写的判读检查（`ok=...`）、词典外未知动词（`JD2=warn`）、字体替代（`FN1=warn`）、CMYK 印前请求（`EX6=warn`）、`move` 后遗留的悬空连线，以及纯栅格原稿矢量重建提示。

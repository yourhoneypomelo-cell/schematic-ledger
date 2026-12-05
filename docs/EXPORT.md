# 导出参数、期刊预设与字体策略（Export Parameters, Presets & Fonts）

## 参数解析优先级

`compliance_report.json` 中的每项合规指标均明示 `target_source`：
1. **`workorder`**：`/input/figure-workorder.json` 中的显式 `export` 字段（`width_mm`、`dpi`、`font`、`min_font_pt`、`min_stroke_pt`、`formats`、`color_mode`、`journal_preset`）。
2. **`preset`**：`presets/journals.json` 中命名的期刊预设（如 `nature_single`、`nature_double`、`cell_single`、`cell_double`、`science_single`、`acs_double`）。
3. **`default`**：默认双栏 `default_double`（180 mm）或单栏 `default_single`（89 mm）、300 DPI、Arial/DejaVu Sans、最小字号 5.0 pt、最小线宽 0.5 pt、RGB、交付格式 `["svg", "png", "pdf"]`。

## 期刊预设速查（`presets/journals.json`，核验日期 2026-12-03）

| 预设名称 | 印宽 (mm) | 最小字号 (pt) | 最小线宽 (pt) | 光栅 DPI | 首选字体 | 官方规范来源 |
| --- | --- | --- | --- | --- | --- | --- |
| `nature_single` / `nature_double` | 89 / 183 | 5.0 | 0.5 | 300 | Arial, Helvetica | `nature.com/nature/for-authors` |
| `cell_single` / `cell_double` | 85 / 174 | 6.0 | 0.5 | 300 (线稿 1000) | Arial, Helvetica | `cell.com/figureguidelines` |
| `science_single` / `science_double` / `science_full` | 57 / 120 / 175 | 5.0 | 0.5 | 300 (线稿 600) | Arial, Helvetica | `science.org/content/page/instructions-preparing-initial-manuscript` |
| `acs_single` / `acs_double` | 82.5 / 177.8 | 6.0 | 0.5 | 300 (线稿 1200) | Arial, Helvetica | `publish.acs.org/publish/` |

## 多路径导出降级梯队（`figkit/export.py`）

每条路径的产出必须通过写盘后测量方可采纳，失败时自动无感降级至下一路径：

| 优先级 | 导出路径 | 适用对象 | 输出特征 |
| --- | --- | --- | --- |
| 1 | `chromium`（Playwright / 系统 Chromium CLI） | 任意 SVG（自生成或第三方原稿） | 精确 300 DPI PNG（注入 `pHYs` 块）+ 嵌入式 TrueType 矢量 PDF（支持 Unicode 文本选中）。自带 Linux 容器参数（`--no-sandbox`、`--disable-setuid-sandbox`、`--disable-dev-shm-usage`、`--disable-gpu`），Playwright 缺失时回退系统 `chromium`/`google-chrome` CLI，并直接内联 SVG XML 以避开 `file://` 隔离限制。 |
| 2 | `pymupdf`（`fitz`） | 任意 SVG | 高速 300 DPI PNG（注入 `pHYs`）+ SVG 转矢量 PDF，内置 `<linearGradient>`/`<radialGradient>` 自动展平、物理毫米尺寸缩放与 `subset_fonts()` 子集压缩（失败自动回退非子集版）。 |
| 2b | `svg_tools`（`cairosvg`/`rsvg-convert`/`inkscape`） | 任意 SVG | 当 Chromium 与 PyMuPDF 均缺席时，保留纯 SVG 图标、渐变与第三方原稿补丁的完整矢量回退路径（`dpi=72` 物理尺寸 / 精确像素宽高）。 |
| 3 | `matplotlib` | 自生成 `FigureLayout` | 直接矢量绘制（`pdf.fonttype=42`、`ps.fonttype=42`），产出嵌入字体 PDF、300 DPI PNG 及按需 TIFF/EPS，覆盖全部 6 类图表并在含中文时自动切换 CJK 字体。 |
| 4 | `fallback`（Python 标准库） | 自生成 `FigureLayout` | 降级 PDF 1.4（可选中 Base14 Helvetica 文本，如实标 `EX4=fail`、`degraded=true`）与纯 Python `zlib` 5x7 位图 PNG（`degraded=true`）。 |
| 5 | `none` | 任意 SVG | 仍交付完整可编辑 `figure.svg`；缺失导出记入 `exceptions.run_failure`，依赖检查标为 `not_run`，状态诚实置为 `partial`。 |

## 色彩空间策略

所有导出路径均交付 **RGB** 图件（`EX6=pass`）。CMYK 印前分色超出本技能范围；若工单要求 CMYK，技能仍交付 RGB，同时标记 `EX6=warn` 并在 `human_confirmation` 中提示需在印前软件中完成 CMYK 转换。

## Linux 沙箱字体探测与安装

`fig.py scan` 在 Linux/macOS 下通过 `fc-list`（Windows 下通过 matplotlib 字体索引）探测系统字体，并将 `has_arial`、`has_helvetica`、`has_liberation_sans`、`has_dejavu_sans`、`has_cjk_font`、`fonts_all_lower` 写入 `/app/work/tools.json`。SVG 统一使用等度量 Arial 回退栈 `Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif`（含中文标签时自动追加 CJK 无衬线回退字体）。

若精简 Linux 容器缺少 Arial 或 Liberation Sans，可安装等度量无衬线字体并刷新缓存：

```bash
apt-get update && apt-get install -y fonts-liberation fonts-dejavu-core fontconfig
fc-cache -f
```

# Export Parameters, Journal Presets & Fonts

## Parameter Resolution Order

Every compliance target records its `target_source` in `compliance_report.json`:
1. **`workorder`**: explicit `export` fields in `/input/figure-workorder.json` (`width_mm`, `dpi`, `font`, `min_font_pt`, `min_stroke_pt`, `formats`, `color_mode`, `journal_preset`).
2. **`preset`**: named preset in `presets/journals.json` (e.g., `nature_single`, `nature_double`, `cell_single`, `cell_double`, `science_single`, `acs_double`).
3. **`default`**: `default_double` (180 mm) or `default_single` (89 mm), 300 DPI, Arial/DejaVu Sans, min font 5.0 pt, min stroke 0.5 pt, RGB, formats `["svg", "png", "pdf"]`.

## Journal Preset Summary (`presets/journals.json`, verified 2026-12-03)

| Preset | Width (mm) | Min Font (pt) | Min Stroke (pt) | Raster DPI | Preferred Fonts | Source |
| --- | --- | --- | --- | --- | --- | --- |
| `nature_single` / `nature_double` | 89 / 183 | 5.0 | 0.5 | 300 | Arial, Helvetica | `nature.com/nature/for-authors` |
| `cell_single` / `cell_double` | 85 / 174 | 6.0 | 0.5 | 300 (1000 line) | Arial, Helvetica | `cell.com/figureguidelines` |
| `science_single` / `science_double` / `science_full` | 57 / 120 / 175 | 5.0 | 0.5 | 300 (600 line) | Arial, Helvetica | `science.org/content/page/instructions-preparing-initial-manuscript` |
| `acs_single` / `acs_double` | 82.5 / 177.8 | 6.0 | 0.5 | 300 (1200 line) | Arial, Helvetica | `publish.acs.org/publish/` |

## Export Route Ladder (`figkit/export.py`)

Each route's output is measured before acceptance; failures automatically fall through to the next route:

| Priority | Route | Supports | Output Characteristics |
| --- | --- | --- | --- |
| 1 | `chromium` (Playwright / system Chromium CLI) | Any SVG (generated or provided) | Exact 300 DPI PNG (`pHYs` chunk injected) + vector PDF with embedded TrueType fonts and selectable Unicode text. Launches with Linux container flags (`--no-sandbox`, `--disable-setuid-sandbox`, `--disable-dev-shm-usage`, `--disable-gpu`) and falls back to system `chromium`/`google-chrome` CLI if Playwright is absent. SVG XML is inlined into HTML so local rendering never fails on `file://` restrictions. |
| 2 | `pymupdf` (`fitz`) | Any SVG | High-speed 300 DPI PNG (`pHYs` injected) + SVG-to-PDF conversion with automatic `<linearGradient>`/`<radialGradient>` flattening, physical page-size scaling, and `subset_fonts()` compression (with un-subsetted fallback retry). |
| 2b | `svg_tools` (`cairosvg` / `rsvg-convert` / `inkscape`) | Any SVG | Full-SVG vector fallback preserving icons, gradients, and patched third-party SVGs when Chromium and PyMuPDF are unavailable (`dpi=72` PDF scaling / exact pixel width/height). |
| 3 | `matplotlib` | Generated `FigureLayout` | Direct vector rendering (`pdf.fonttype=42`, `ps.fonttype=42`) producing embedded-font PDF, 300 DPI PNG, and optional TIFF/EPS across all 6 chart types with CJK font fallback when Chinese text is present. |
| 4 | `fallback` (Python stdlib) | Generated `FigureLayout` | Degraded PDF 1.4 (selectable Base14 Helvetica text, honestly flagged `EX4=fail`, `degraded=true`) and pure-Python `zlib` PNG with 5x7 bitmap labels (`degraded=true`). |
| 5 | `none` | Any SVG | Editable SVG still delivered; missing exports recorded under `exceptions.run_failure`; dependent checks marked `not_run`; status `partial`. |

## Color Mode Policy

All routes deliver **RGB** artwork (`EX6=pass`). CMYK separation is out of scope; if a work order requests CMYK, the Skill delivers RGB, marks `EX6=warn`, and logs a `human_confirmation` item noting that prepress CMYK conversion is required outside the Skill.

## Font Probing & Installation on Linux Sandboxes

`fig.py scan` probes installed fonts via `fc-list` (Linux/macOS) or matplotlib font discovery (Windows) and saves the result (`has_arial`, `has_helvetica`, `has_liberation_sans`, `has_dejavu_sans`, `has_cjk_font`, `fonts_all_lower`) to `/app/work/tools.json`. SVG output uses the universal Arial stack `Arial, Liberation Sans, Helvetica, DejaVu Sans, sans-serif` (appending CJK sans-serif fallbacks when Chinese text is present).

If Arial or Liberation Sans is missing in a Linux container, install metric-compatible sans-serif fonts and refresh fontconfig:

```bash
apt-get update && apt-get install -y fonts-liberation fonts-dejavu-core fontconfig
fc-cache -f
```

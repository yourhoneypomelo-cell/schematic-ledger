# Export Ladder & Measurement

## Multi-Route Export Architecture (`figkit/export.py`)

`export_figure()` renders any editable SVG (`svgkit`, native Matplotlib `plotkit`, bespoke SVG, or `patch.py` output) without coupling to a single layout engine:

1. **Playwright Headless Chromium (Primary)**: Renders SVG inside an offline-guarded HTML wrapper with exact `width_mm` and `DPI` scaling, capturing `DOM_AUDIT_JS` `getScreenCTM()` bounding boxes in the same single browser pass (zero duplicate launches).
2. **Chromium CLI (`--headless --screenshot` / `--print-to-pdf`)**: Fallback when Playwright Python bindings are unavailable.
3. **CairoSVG / `rsvg-convert` (`svg_tools`)**: External vector SVG backend preferred ahead of PyMuPDF on `<marker>` SVGs when installed.
4. **PyMuPDF (`fitz`)**: Fast vector renderer with pre-render CSS class inlining, gradient flattening, `stroke-dasharray` path expansion, `<marker>` expansion, and relative-`dy` `<tspan>` sub/superscript normalization.
5. **Generic SVG-Driven Matplotlib Renderer**: Pure-Python SVG walker (parsing `<rect>`, `<circle>`, `<ellipse>`, `<line>`, `<polyline>`, `<polygon>`, `<path>`, `<text>` + CTM transforms and Arial/Liberation/CJK fonts) producing PNG and PDF even in headless environments lacking browsers or Cairo.
6. **Pure-Python Stdlib Fallback**: Emergency RGB PNG (`pHYs` DPI chunk injected) and minimal vector PDF writers so export never crashes on stripped containers.
7. **Same-Source TIFF & EPS**: When requested by the work order, TIFF is derived directly from the verified high-DPI PNG (via Pillow) and EPS from the verified PDF (`pdftops`/`gs`).

## Preview Cache & Diff Artifacts

- Intermediate preview PNGs used to generate `versions/before_after.png` and `versions/difference.png` are stored strictly under `/app/work/` (never polluting `/app/output/versions/`).
- `make_before_after_png()` composites BEFORE and AFTER panels at identical DPI and emits a calibrated pixel-difference map `versions/difference.png`.

## Post-Export Measurement (`figkit/measure.py`)

- **SVG**: XML well-formedness, unique element IDs, `viewBox`, live `<text>`, and semantic layer structure.
- **PNG**: `IHDR` dimensions, `pHYs` DPI verification (`>= 300 DPI`), non-blank ink check, and over-black corruption check (`black_fraction`).
- **PDF**: Page count, MediaBox dimensions, selectable text extraction, and `EX4b` missing-glyph detection (`gid == 0` tofu guard).

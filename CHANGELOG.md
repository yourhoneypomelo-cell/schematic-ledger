# Changelog

## 0.4.0 (2026-12-06)

- Real-Linux multi-route visual, fallback, and source SVG XML hardening on the lean `v0.1.5` architecture:
  - **Matplotlib Linux CJK & full visual parity (`export.py`)**: actively probes and registers installed CJK fonts (e.g., `WenQuanYi Zen Hei` / `Noto Sans CJK SC` / `Microsoft YaHei`) first when CJK text is present; renders per-line node bold/regular typography with Linux width-fit scaling; draws full schematic legend arrowheads/T-bars/binding dots/perturbation dots; renders full data panels with formatted mathtext sub/superscripts, Y-ticks, dashed gridlines, Y/X axis titles, data legend strip, and bar value labels with zero missing-glyph warnings.
  - **PyMuPDF in-memory fidelity preprocessors (`export.py`)**: merges inline `<tspan>` chunks with Unicode sub/superscript preservation (eliminating centered-tspan overlap without losing chemical scripts); geometrically expands `stroke-dasharray` on `<line>`/`<polyline>`/`<rect>` so hedged arrows, legend lines, gridlines, and compartment frames stay genuinely dashed; expands external SVG `<marker>` (`Arrow*`/`Stop*`) into explicit sibling geometry and prioritizes `cairosvg`/`rsvg-convert` before PyMuPDF on external `<marker>` SVGs; subsets embedded PDF fonts and flattens SVG gradients in memory.
  - **Source SVG XML, chemical typography & bilingual support (`svgout.py`, `data.py`, `layout.py`)**: adds `Liberation Sans` + CJK fallback stack after `Arial`, unique `id="legend-swatch-..."` on every data legend swatch, `ylabel`/`xlabel` support on data panels, CJK-adjacent chemical formula/ion/`CO2RR` scripts strictly protecting biological genes/sites (`p-PHF2(S655)`, `K63`, `CDH1`, `H3K9me2`), Chinese visual-grammar legend and non-duplicate Chinese scale caption, smart header-safe top-entry routing, and 2.5 pt group-border clearance for edge labels.
  - **Byte-exact CRLF patch preservation (`patch.py`) & 20-defect Linux-safe `selfcheck.py`**: preserves exact raw bytes (`read_bytes().decode("utf-8")`) on untouched lines and expands in-run `selfcheck` to 20 verified defects across all fallback environments.

## 0.1.5 (2026-12-03)

- Closed three reproduced final-verification loopholes (`RL7`/`JD1`-`JD6` saved-SVG relation & legend read-back, exact row-key `DT5` + paired error-column `DT4` + error-bar endpoint read-back, and per-item `CP5` SVG edit verification listing unmet items and returning `partial`), added `P12` edge-label node clearance (`LY1`), and embedded the Core Verification Standard in `SKILL.md`.

## 0.1.4 (2026-12-03)

- Added strict post-execution checks (`LG1`, `RL6`, `CP1`/`CP4`/`CP5`/`CP6`, printed `LY6`/`LY7`, `LY8`-`LY10`), Chinese `CP1` tokenization, `pdftoppm+tesseract` OCR fallback, and `target_width_mm` scaling for `matplotlib`/stdlib exports.

## 0.1.0 - 0.1.3 (2026-12-03)

- Initial `schematic-ledger` release and early hardening: stratified PDF/XLSX/DOCX ingestion (`ingest.py`), multi-block Excel parser, `PR1`-`PR5` & `JD1`-`JD6` evidence/judgement auditing, deterministic layered SVG writer with sub/superscripts, CSV/XLSX data-bound charts (`DT1`-`DT6`), byte-preserving SVG patcher (`VE1`-`VE5`), multi-route export ladder, contract-adaptive `result.json`, and bundled verification suite.

# Changelog

## 0.4.1 (2026-12-07)

- Evidence-recall, multi-route fallback hardening, and layout regression fixes on the lean `v0.4.0` architecture:
  - **Bounded `brief.md` & decimal/caption-safe sentence splitting (`ingest.py`)**: caps `brief.md` strictly `<= 7,400 B` LF-only (archiving full uncapped dump to `brief_full.md`) so harness tool-read limits never silently drop ranked evidence; protects decimal numbers (`-0.8 V`, `0.5 M`) and standalone period caption headers (`Figure 1.`, `Fig. 3.`) during sentence splitting.
  - **Multi-route export & Linux PDF hardening (`export.py`, `measure.py`, `fig.py`)**: adds Playwright offline `http(s)` route abort; guards matplotlib mathtext against special characters (`%`/`#`/`_`) and maps Unicode minus; adds line-chart error bars, negative bar value placement, wrapped data legends, and safe X-axis capitalization; hardens PyMuPDF `<tspan>` merger against mixed-text and multiline `dy` wraps; extends dash/marker preprocessors to scientific notation, CSS `fill:none`, quoted/non-self-closing `<path>`/`<line>`/`<polyline>`, and viewBox-scaled head sizes with marker stripping; fixes `pdffonts` `CID TrueType` parsing and raw `[...] TJ` PDF text extraction; preserves exact raw LF/CRLF bytes when writing patched SVGs.
  - **Group-coordinated top-entry routing, lossless pretty `result.json` & typography (`layout.py`, `contract.py`, `ledger.py`, `svgout.py`)**: coordinates multiple external top-entry edges per target group to prevent `LY9` header crossings; offloads bulky non-check lists before `compliance_checks` to retain 100% full-schema checks in pretty `<= 32 KB` `result.json`; unescapes literal `\n` in quoted ledger labels; adds slash-unit exponents (`mA/cm2`), parenthesized hydroxides (`Ni(OH)2`, `Ni(OH)x`), and partial-charge ions (`Auδ+`, `C2+`).

## 0.4.0 (2026-12-06)

- Real-Linux multi-route visual, fallback, and source SVG XML hardening on the lean `v0.1.5` architecture:
  - **Matplotlib Linux CJK & full visual parity (`export.py`)**: actively probes and registers installed CJK fonts (e.g., `WenQuanYi Zen Hei` / `Noto Sans CJK SC` / `Microsoft YaHei`) first when CJK text is present; renders per-line node bold/regular typography with Linux width-fit scaling; draws full schematic legend arrowheads/T-bars/binding dots/perturbation dots; renders full data panels with formatted mathtext sub/superscripts, Y-ticks, dashed gridlines, Y/X axis titles, data legend strip, and bar value labels with zero missing-glyph warnings.
  - **PyMuPDF in-memory fidelity preprocessors (`export.py`)**: merges inline `<tspan>` chunks with Unicode sub/superscript preservation (eliminating centered-tspan overlap without losing chemical scripts); geometrically expands `stroke-dasharray` on `<line>`/`<polyline>`/`<rect>` so hedged arrows, legend lines, gridlines, and compartment frames stay genuinely dashed; expands external SVG `<marker>` (`Arrow*`/`Stop*`) into explicit sibling geometry and prioritizes `cairosvg`/`rsvg-convert` before PyMuPDF on external `<marker>` SVGs; subsets embedded PDF fonts and flattens SVG gradients in memory.
  - **Source SVG XML, chemical typography & bilingual support (`svgout.py`, `data.py`, `layout.py`)**: adds `Liberation Sans` + CJK fallback stack after `Arial`, unique `id="legend-swatch-..."` on every data legend swatch, `ylabel`/`xlabel` support on data panels, CJK-adjacent chemical formula/ion/`CO2RR` scripts strictly protecting biological gene/site identifiers, Chinese visual-grammar legend and non-duplicate Chinese scale caption, smart header-safe top-entry routing, and 2.5 pt group-border clearance for edge labels.
  - **Byte-exact CRLF patch preservation (`patch.py`) & 20-defect Linux-safe `selfcheck.py`**: preserves exact raw bytes (`read_bytes().decode("utf-8")`) on untouched lines and expands in-run `selfcheck` to 20 verified defects across all fallback environments.

## 0.1.5 (2026-12-03)

- Closed three reproduced final-verification loopholes (`RL7`/`JD1`-`JD6` saved-SVG relation & legend read-back, exact row-key `DT5` + paired error-column `DT4` + error-bar endpoint read-back, and per-item `CP5` SVG edit verification listing unmet items and returning `partial`), added `P12` edge-label node clearance (`LY1`), and embedded the Core Verification Standard in `SKILL.md`.

## 0.1.4 (2026-12-03)

- Added strict post-execution checks (`LG1`, `RL6`, `CP1`/`CP4`/`CP5`/`CP6`, printed `LY6`/`LY7`, `LY8`-`LY10`), Chinese `CP1` tokenization, `pdftoppm+tesseract` OCR fallback, and `target_width_mm` scaling for `matplotlib`/stdlib exports.

## 0.1.0 - 0.1.3 (2026-12-03)

- Initial `schematic-ledger` release and early hardening: stratified PDF/XLSX/DOCX ingestion (`ingest.py`), multi-block Excel parser, `PR1`-`PR5` & `JD1`-`JD6` evidence/judgement auditing, deterministic layered SVG writer with sub/superscripts, CSV/XLSX data-bound charts (`DT1`-`DT6`), byte-preserving SVG patcher (`VE1`-`VE5`), multi-route export ladder, contract-adaptive `result.json`, and bundled verification suite.

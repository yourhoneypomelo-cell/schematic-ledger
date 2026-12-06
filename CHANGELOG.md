# Changelog

## 0.4.3 (2026-12-07)

- Table-parsing, multi-cell/paired-SD edit, multi-PDF crop/2-col extraction, Chinese/RNAi evidence, and JSON-Schema hardening on `v0.4.2`:
  - **Excel/CSV & multi-cell/paired-SD (`data.py`, `fig.py`, `patch.py`)**: `<mergeCells>` multi-row headers; vertical blank-row block split; normalized `sheet=` match with safe `DATA_WARN` + `DT4=fail` on missing sheets; CSV banners, comments, `;` delimiter, and GB18030/UTF-8/latin-1 decode; multi-cell & paired value+SD `edit_request` parsing, mutation, and SVG geometry/error-bar audit.
  - **PDF crops, 2-col text & CN/RNAi evidence (`ingest.py`, `evidence.py`)**: zero-space Chinese `。！？` sentence split; `TEXTFLAGS_TEXT` span-geometry subscript joining (`CO2`, `H2O`) and triggered 2-column reading-order repair; bounded-DPI multi-PDF `source_pages/` previews and tight prose-aware figure crops linked in `brief.md` (`<= 7,400 B` LF); word-boundary perturbation cues, case-sensitive `sh/si` RNAi detection, comma-separated `ok=` tags, and Chinese compound `PR2` DP.
  - **JSON-Schema contract & `SKILL.md` (`contract.py`, `SKILL.md`)**: strips duplicate `output/` prefixes, adds JSON-Schema `type`/`enum` coercion (`shape == "schema"`), tries compact JSON before trimming `content_map`/`sources` below 12 rows, and clarifies automatic numeric `W:/edit_request`, `brief_full.md`/`source_pages/`, `attr`/`remove`/non-text SVG IDs, `ok=perturbation`, and multi-series `y`/`xlabel`/`ylabel`.

## 0.4.2 (2026-12-07)

- Surgical SVG patch, provided-SVG non-text DOM, numeric data-edit, and live-bug seal hardening on `v0.4.1`:
  - **SVG patch & CSS/text (`patch.py`, `svgin.py`, `export.py`)**: structured `add <new_id> tag=...` + `xml=`; property-only `required_edits`; stale `textLength` strip with mixed `<tspan>` guard; multiline `<tspan>` spacing ignoring `<title>/<desc>/<metadata>`; composite `<g>` shape vs text fill separation; protected-descendant refusal; `attr` shorthand; XML-comment-safe span lookup; entity-safe CSS splitting/marker strip (`url(&quot;...&quot;)`); `<tspan>/<circle>/<path>` `move` audit.
  - **Provided-SVG non-text DOM (`svgin.py`, `ingest.py`, `fig.py`)**: `<marker>`, CSS-resolved connectors, named `<g>`, and shapes (`rect`/`circle`/`ellipse`/`polygon`/closed `data-value` `<path>`) within `brief.md <= 7,400 B` LF and `fig.py svg <= 40` lines.
  - **Data-panel robustness & live `check` (`data.py`, `export.py`, `fig.py`, `report.py`, `layout.py`)**: float-normalized row keys (`1E-4 == 0.0001`), sci `new_value`, scale-aware `DT5`/`CP5` tolerances, `abs(ev)` & clamped matplotlib error bars, all-negative `zero_y` clamp, synced wrapped legends, auto `-28 deg` X-tick rotation, auto `log10` X spacing, `cmd_check` 3-tuple unpack fix, preserved `dt5_record`, and `edit relabel`.

## 0.4.1 (2026-12-07)

- Evidence-recall, multi-route fallback, and layout fixes on `v0.4.0`:
  - **Bounded `brief.md` & splitting (`ingest.py`)**: caps `brief.md <= 7,400 B` LF (full dump `brief_full.md`); protects decimals and standalone caption headers in `split_sentences`.
  - **Multi-route export & Linux PDF (`export.py`, `measure.py`, `fig.py`)**: Playwright offline route abort; matplotlib mathtext escape + Unicode minus + line error bars + negative bar labels + safe X capitalization; PyMuPDF `<tspan>` mixed-text/multiline guard and expanded dash/marker preprocessors; `pdffonts` `CID TrueType` and `[...] TJ` PDF text extraction; raw LF/CRLF patch bytes.
  - **Routing, lossless `result.json` & typography (`layout.py`, `contract.py`, `ledger.py`, `svgout.py`)**: group-coordinated top-entry `LY9` routing; full-schema `compliance_checks` under 32 KB; literal `\n` unescape; slash-unit exponents, `Ni(OH)2`, `Auδ+`.

## 0.4.0 (2026-12-06)

- Real-Linux multi-route visual, fallback, and source SVG XML hardening on `v0.1.5`:
  - **Matplotlib Linux CJK & visual parity (`export.py`)**: probes/registers CJK fonts (`WenQuanYi Zen Hei` / `Noto Sans CJK SC` / `Microsoft YaHei`); Linux width-fit text; full schematic & data-panel parity with zero missing glyphs.
  - **PyMuPDF fidelity preprocessors (`export.py`)**: inline `<tspan>` merge preserving Unicode sub/superscripts; geometric `stroke-dasharray` & external `<marker>` expansion; PDF font subsetting & gradient flattening.
  - **SVG XML, chemistry & bilingual support (`svgout.py`, `data.py`, `layout.py`, `patch.py`, `selfcheck.py`)**: `Liberation Sans` + CJK stack, unique `legend-swatch-*` IDs, `ylabel`/`xlabel`, CJK-adjacent chemical sub/superscripts protecting gene IDs, Chinese grammar legend, header-safe top-entry routing, CRLF-preserving patch, and 20-defect Linux-safe `selfcheck`.

## 0.1.5 (2026-12-03)

- Closed three reproduced final-verification loopholes (`RL7`/`JD1`-`JD6` saved-SVG read-back, exact row-key `DT5` + paired error-column `DT4` + error-bar read-back, and per-item `CP5` SVG edit audit), added `P12` node clearance (`LY1`), and embedded Core Verification Standard in `SKILL.md`.

## 0.1.0 - 0.1.4 (2026-12-03)

- Initial `schematic-ledger` release and early hardening: stratified PDF/XLSX/DOCX ingestion (`ingest.py`), multi-block Excel parser, `PR1`-`PR5` & `JD1`-`JD6` auditing, deterministic layered SVG writer, CSV/XLSX charts (`DT1`-`DT6`), byte-preserving SVG patcher (`VE1`-`VE5`), multi-route export ladder, contract-adaptive `result.json`, strict checks (`LG1`, `RL6`, `CP1`-`CP6`, `LY6`-`LY10`), and bundled verification suite.

# Maintenance & Extension Guide

## Module Boundaries (`submission/figkit/`)

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Version, preset hydration (`journals.json`, `palettes.json`, `grammar.json`, `lexicon.json`), shared constants |
| `contract.py` | `case.json` / work-order loader, status computation, contract deliverable mirroring, atomic `<= 32 KB` `result.json` writer |
| `tableio.py` | Pure multi-block `.xlsx`/CSV/TSV/JSON loader, paired error-column validator, exact row-key matching, `edit_request` override resolver |
| `ingest.py` | PDF/DOCX/text/SVG/table evidence extraction, stratified retrieval, `brief.md`, bounded-DPI `source_pages/`, starter script emission |
| `svgkit.py` | Free-coordinate layered SVG authoring (`Canvas`), chemical/unit `<tspan>`, perimeter anchoring, domain primitives, `claims.json` export |
| `plotkit.py` | Native editable-vector Matplotlib (`svg.fonttype='none'`) helpers, `data-*` XML provenance injection, `FIG_DATA_OVERRIDE` support |
| `svgin.py` | Provided-SVG DOM/CSS/connector inspector, disk relation readback, `ET.canonicalize()` C14N protected-ID hashing |
| `patch.py` | Byte-preserving raw-span SVG patcher (`set` + `fit=shrink`, `style`, `style-rule`, `attr`, `move`, `swap-marker`, `rebar`, `add-box`, `add-arrow`, `remove`) |
| `dom_audit.py` | Single-pass Chromium `getScreenCTM()` + pure-Python XML fallback layout/overlap/port/marker auditor |
| `measure.py` | Live disk SVG, PNG (`IHDR`/`pHYs`/ink), and PDF (`EX4b` missing-glyph) measurement |
| `export.py` | Multi-route SVG -> PNG/PDF/TIFF/EPS export ladder + same-DPI `before_after.png` and `difference.png` |
| `verify.py` | Universal 16-check scientific/data/SVG/export verifier, `v2_data_update` script re-execution, `REPORT.md` + `result.json` writer |
| `fallback_grid.py` | Compact `ledger.txt` -> `svgkit.Canvas` emergency/compatibility builder |
| `selfcheck.py` | Fast (`< 1 s`) 15-defect verification self-check suite |

## Compatibility & Packaging Invariants

- **Python 3.8+ compatibility**: Always use `from __future__ import annotations`; avoid Python 3.9+ string methods (`removeprefix`/`removesuffix`) and 3.10+ `match/case` or runtime `X | Y` unions.
- **No `__pycache__` or artifacts in package**: Run Python with `-B` (`PYTHONDONTWRITEBYTECODE=1`) and keep all `.md` files LF-only (`< 8,192 B`) and UTF-8.
- **Adding new domain primitives**: Add pure-SVG helpers onto `svgkit.Canvas` using `layer-structures` or `layer-nodes`, unique element IDs, and Arial/Liberation font stack; verify across Chromium, PyMuPDF, and Matplotlib fallback exports.
- **Adding new verification checks**: Extend `verify.py` and add a matching positive + negative defect probe to `selfcheck.py` so `fig.py selftest` confirms zero regressions in under 1 second.

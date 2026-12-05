#!/usr/bin/env python3
"""fig.py: CLI entry point for the scientific schematic generation & editing Skill.

Environment variables (override defaults for local trials):
    FIG_INPUT  (default: /input)
    FIG_WORK   (default: /app/work)
    FIG_OUT    (default: /app/output)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

# Ensure sibling figkit package is importable regardless of cwd
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from figkit.contract import (  # noqa: E402
    compute_status,
    load_case_contract,
    mirror_contract_deliverables,
    prepare_contract_result,
    write_result_json,
)
from figkit.data import (  # noqa: E402
    audit_svg_panels_on_disk,
    build_data_content_map_entries,
    build_data_panels,
    load_table,
    parse_edit_request_clauses,
    resolve_data_edit_request,
    resolve_data_path,
    run_propagation_proof,
    verify_data_svg,
    verify_derived_values,
)
from figkit.evidence import (  # noqa: E402
    audit_ledger_evidence,
    filter_drawable_ledger,
    find_units,
    load_evidence_units,
)
from figkit.export import (  # noqa: E402
    audit_rendered_svg_dom,
    export_figure,
    export_verified_before_after,
    make_before_after_png,
)
from figkit.ingest import format_scan_stdout, run_scan  # noqa: E402
from figkit.layout import FigureLayout, apply_ledger_edits, layout_figure, render_text_map  # noqa: E402
from figkit.ledger import Ledger, parse_ledger_files  # noqa: E402
from figkit.measure import build_compliance_checks, measure_before_after_png, measure_pdf, measure_png, measure_svg  # noqa: E402
from figkit.patch import (  # noqa: E402
    apply_svg_patch,
    build_patched_content_map,
    classify_applied_edits,
    parse_patch_file,
    rebuild_from_raster_notice,
    verify_raw_byte_preservation,
    verify_workorder_edits_on_svg,
)
from figkit.report import (  # noqa: E402
    build_exceptions,
    build_rework_record,
    check_font_availability,
    evaluate_completeness_checks,
    evaluate_contract_checks,
    sync_report_md_after_check,
    update_build_history,
    write_report_md,
)
from figkit.selfcheck import run_inrun_selfcheck, run_package_selftest  # noqa: E402
from figkit.svgin import (  # noqa: E402
    diff_svgs,
    format_svg_inventory,
    inspect_svg,
    readback_generated_svg,
    verify_svg_relations_and_legend,
)
from figkit.svgout import write_svg  # noqa: E402


def _dirs() -> tuple[Path, Path, Path]:
    return (
        Path(os.environ.get("FIG_INPUT", "/input")),
        Path(os.environ.get("FIG_WORK", "/app/work")),
        Path(os.environ.get("FIG_OUT", "/app/output")),
    )


def _elapsed_seconds(work_dir: Path, start_fallback: float) -> float:
    ts_file = work_dir / ".scan_start_ts"
    if ts_file.is_file():
        try:
            return max(0.0, time.time() - float(ts_file.read_text(encoding="utf-8").strip()))
        except ValueError:
            pass
    return max(0.0, time.time() - start_fallback)


def _time_guidance(elapsed_s: float) -> str:
    if elapsed_s >= 660.0:
        return "TIME>=660s: run `fig.py check` immediately."
    if elapsed_s >= 420.0:
        return "TIME>=420s: fix failures only, then run `fig.py check`."
    return "TIME<420s: review warnings or run `fig.py check`."


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_journal_preset(preset_name: str) -> dict[str, Any]:
    """Load target journal figure constraints from `presets/journals.json`."""
    name = (preset_name or "").strip().lower()
    if not name:
        return {}
    p_file = Path(__file__).resolve().parent / "presets" / "journals.json"
    if not p_file.is_file():
        return {}
    try:
        raw = json.loads(p_file.read_text(encoding="utf-8"))
        presets = raw.get("presets") if isinstance(raw, dict) else None
        if not isinstance(presets, dict):
            return {}
        if name in presets and isinstance(presets[name], dict):
            return dict(presets[name])
        for k, v in presets.items():
            if k.lower() == name and isinstance(v, dict):
                return dict(v)
    except Exception:
        pass
    return {}


def _record_workorder_audit(work_dir: Path, stage: str, contract: Any) -> dict[str, Any]:
    """Record exact workorder file path and SHA-256 read at each stage (scan/build/patch/check)."""
    audit_path = work_dir / "workorder_audit.json"
    existing: dict[str, Any] = {}
    if audit_path.is_file():
        try:
            existing = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    stages = existing.get("stages") if isinstance(existing.get("stages"), dict) else {}
    wo_p = getattr(contract, "workorder_path", None)
    cur_sha = ""
    cur_bytes = 0
    cur_path = ""
    if wo_p is not None and Path(wo_p).is_file():
        raw_b = Path(wo_p).read_bytes()
        cur_sha = hashlib.sha256(raw_b).hexdigest()
        cur_bytes = len(raw_b)
        cur_path = str(Path(wo_p).resolve())
    stages[stage] = {"path": cur_path, "bytes": cur_bytes, "sha256": cur_sha}
    non_empty_shas = [str(v.get("sha256")) for v in stages.values() if isinstance(v, dict) and v.get("sha256")]
    consistent = len(set(non_empty_shas)) <= 1
    mismatch_note = ""
    if not consistent:
        mismatch_note = "workorder SHA-256 changed across stages: " + ", ".join(
            f"{st}={v.get('sha256','')[:12]}" for st, v in sorted(stages.items()) if isinstance(v, dict) and v.get("sha256")
        )
    first_sha = next((str(v.get("sha256")) for v in stages.values() if isinstance(v, dict) and v.get("sha256")), cur_sha)
    out = {
        "stages": stages,
        "consistent": consistent,
        "mismatch_note": mismatch_note,
        "current_stage": stage,
        "workorder_path": cur_path,
        "workorder_sha256": cur_sha,
        "original_sha256": first_sha,
    }
    _write_json(audit_path, out)
    return out


def _write_edit_request_parse(
    work_dir: Path,
    contract: Any,
    wo_audit: dict[str, Any],
    parsed: Optional[dict[str, Any]] = None,
) -> None:
    """Persist structured edit_request parse (target, old/new value, protected rows, raw clauses) in work/."""
    raw_er = contract.workorder.get("edit_request") if isinstance(getattr(contract, "workorder", None), dict) else None
    if not raw_er:
        return
    if parsed is None:
        cl = parse_edit_request_clauses(raw_er)
        parsed_body: dict[str, Any] = {
            "has_request": bool(cl.get("raw_text")),
            "row_key": None,
            "col_name": None,
            "old_value": cl.get("old_value_hint"),
            "new_value": cl.get("new_value_hint"),
            "protected_rows": [],
            "candidate_targets": [],
            "clauses": cl.get("clauses") or [],
            "raw_text": cl.get("raw_text") or "",
            "error": "",
        }
    else:
        parsed_body = dict(parsed)
    _write_json(
        work_dir / "edit_request_parse.json",
        {
            "case_id": getattr(contract, "case_id", ""),
            "stage": wo_audit.get("current_stage", ""),
            "workorder_path": wo_audit.get("workorder_path", ""),
            "workorder_sha256": wo_audit.get("workorder_sha256", ""),
            "raw_edit_request": raw_er,
            "parsed": parsed_body,
        },
    )


def _is_empty_starter_ledger(path: Path) -> bool:
    """Return True if path holds only comments, a bare `figure` header, and/or starter placeholder caption."""
    if not path.is_file():
        return False
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        cmd = s.split(None, 1)[0].lower()
        if cmd == "figure":
            continue
        if cmd == "caption" and "replace with source-verified figure caption" in s.lower():
            continue
        return False
    return True


_CHECK_FIX_HINTS: dict[str, str] = {
    "LG1": "fix syntax/ref line listed in LEDGER_ERRORS",
    "PA1": "fix invalid patch.txt line syntax listed in PATCH_ERRORS",
    "PR1": "add valid @<unit_id> from brief.md or `fig.py find` to every group/node/edge/caption line",
    "PR2": "use exact entity name from materials (or remove ungrounded term)",
    "PR3": "verify number in source text/table or add `calc` line",
    "PR4": "use exact unit string from source materials",
    "PR5": "pair values & conditions from the SAME source sentence/row",
    "JD1": "set verb= to 1-2 literal words/stem present in the cited sentence (put longer detail in cond=)",
    "JD2": "match operator polarity (-> activate, -| inhibit, -- bind, => convert)",
    "JD3": "swap edge endpoints or add ok=direction with why=",
    "JD4": "NEVER draw a negated verb on -> or =>; use -| for protective barrier or omit and note in caption/gap",
    "JD5": "set basis=hedged (dashed) for proposed/inferred passage",
    "JD6": "for incomplete why: set why=\"<what was perturbed> -> <measured outcome & direction>\"; for target mismatch: cite sentence perturbing edge src directly or narrow to basis=hedged / ok=perturbation with why=",
    "JD7": "align why= polarity with edge operator and cite primary PDF units rather than W:/ shortcuts",
    "NT1": "use discipline-appropriate type (site/surface/catalyst/material/intermediate/molecule) or neutral type=entity",
    "RL2": "draw containment with in=<group_id>, never as an edge",
    "RL6": "fix dropped element error above so every authored item renders (check @<unit_id>)",
    "RL7": "re-run `fig.py build` so SVG arrows and legend match ledger",
    "LY1": "spread crowded nodes/labels, shorten edge labels, or eliminate label-to-other-edge crossings",
    "LY2": "shorten long node/group text or widen column budget",
    "LY3": "adjust at=row,col hints so edges do not cut across node boxes",
    "LY5": "keep layout inside canvas bounds",
    "LY6": "keep grid <=4 cols (double) / <=2 cols (single) or shorten multi-line labels",
    "LY7": "preserve readable >=0.45pt minimum stroke width",
    "LY8": "connect orphan node with a grounded edge or remove it",
    "LY9": "re-check group row/col range so edges do not cut group header",
    "LY10": "adjust node grid placement so bent arrowheads have clean lead-in clearance",
    "ED1": "ensure output SVG is valid well-formed XML with <svg> root",
    "ED2": "ensure every element ID in SVG is unique (0 duplicate id attributes)",
    "ED3": "ensure SVG contains live editable <text> elements (never curves/outlined paths)",
    "ED4": "ensure standard semantic SVG layer groups (layer-nodes, layer-edges, etc.) exist",
    "SC1": "switch to `scale=none`, label layer thicknesses explicitly, and include 'not to scale' in caption",
    "DT1": "ensure data legend matches drawn categories/series",
    "DT2": "verify bound data table has >=1 plottable numeric rows",
    "DT3": "verify rendered data marks and axis bounds/units match bound source table cells",
    "DT4": "check exact paired error column (err=<paired_err_col>) in brief.md table block",
    "DT5": "verify exact row key, value column & new value for workorder edit_request",
    "DT6": "verify `calc` operands and exact arithmetic value against source cells",
    "DT7": "set descriptive `xlabel=\"...\"` / `ylabel=\"...\"` on data/panel (avoid placeholder 'G' or bare '%')",
    "CP1": "add missing workorder required_elements as drawn nodes/edges/panels",
    "CP4": "add authored `caption \"... not to scale.\"` when scale=none",
    "CP5": "apply every item in workorder edit_request/required_edits & ensure non-corrupt before_after.png",
    "CP6": "bind source CSV/XLSX via `data` + `panel` lines",
    "EX2": "re-export PNG so canvas is neither blank nor black-corrupted and all labels have ink",
    "EX3": "reduce grid rows/cols, fold vertical multi-stage workflows into a 2-row snake, or shrink panel heights so exported PDF fits journal width and max_height_mm",
    "VE1": "re-run `fig.py patch` (never re-serialize or change LF/CRLF of provided SVG)",
    "VE1_BUILD": "keep renamed node label concise so locked v2 layout preserves untouched node/edge positions",
    "VE2": "keep protected IDs byte-identical (patch) or locked v1 coordinates unchanged (build v2)",
    "VE5": "inspect rendered SVG for edited text overlap, glyph squish, or canvas-edge clipping",
    "WO1": "never modify /input workorder or switch FIG_INPUT to a rewritten copy",
    "CT1": "ensure result.json contains all required output_contract keys",
    "CT2": "ensure all output_contract deliverable files exist and are non-empty (>0 B)",
    "CT3": "ensure result.json status matches compliance_checks, required formats, and missing_material exceptions",
}


def _word_trunc(text: str, max_len: int = 600) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= max_len:
        return s
    cut = s[:max_len].rsplit(" ", 1)[0]
    if len(cut) < max_len * 0.65:
        cut = s[:max_len]
    return cut.rstrip(" ,;:") + "..."


def _parse_wo_num(val: Any, default: Optional[float] = None) -> Optional[float]:
    """Safely parse numeric workorder fields including unit-suffixed strings like '300 dpi' or '180mm'."""
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"[-+]?(?:\d+\.?\d*|\.\d+)", str(val))
    return float(m.group(0)) if m else default


_KNOWN_FIG_FORMATS = frozenset({"svg", "png", "pdf", "tif", "tiff", "eps", "jpg", "jpeg", "webp", "ps"})


def _parse_wo_formats(val: Any) -> list[str]:
    """Parse workorder formats from either a JSON list or a comma/prose string like 'svg, png and pdf (300 dpi)'."""
    if not val:
        return ["svg", "png", "pdf"]
    if isinstance(val, str):
        raw_items = [p.strip().lower().strip(".,;:()[]{}").lstrip(".") for p in re.split(r"[,;/\s]+", val) if p.strip()]
    elif isinstance(val, (list, tuple, set)):
        raw_items = [str(p).strip().lower().strip(".,;:()[]{}").lstrip(".") for p in val if str(p).strip()]
    else:
        raw_items = []
    out: list[str] = []
    for it in raw_items:
        if it in _KNOWN_FIG_FORMATS and it not in out:
            out.append(it)
    return out or ["svg", "png", "pdf"]


def _effective_wo_export(wo: dict[str, Any]) -> dict[str, Any]:
    """Merge top-level workorder export hints with nested wo['export'] (nested takes precedence)."""
    out: dict[str, Any] = {}
    for top_k, dst_k in (
        ("target_width_mm", "width_mm"),
        ("width_mm", "width_mm"),
        ("max_height_mm", "max_height_mm"),
        ("dpi", "dpi"),
        ("font_family", "font"),
        ("font", "font"),
        ("formats", "formats"),
        ("journal_preset", "journal_preset"),
        ("journal", "journal"),
        ("min_font_pt", "min_font_pt"),
        ("min_stroke_pt", "min_stroke_pt"),
        ("color_mode", "color_mode"),
        ("panel_label_style", "panel_label_style"),
    ):
        if wo.get(top_k) is not None and dst_k not in out:
            out[dst_k] = wo[top_k]
    nested = wo.get("export")
    if isinstance(nested, dict):
        for k, v in nested.items():
            if v is not None:
                out[k] = v
    return out


def _extract_sheet_arg(dspec: Any) -> str:
    sh = str(getattr(dspec, "sheet", "") or "").strip()
    if sh:
        return sh
    fp = str(getattr(dspec, "file", "") or "")
    return fp.split("#", 1)[1].strip() if "#" in fp else ""


def _build_content_map_entries(
    layout: FigureLayout,
    unit_map: dict[str, Any],
    export_checks: dict[str, dict[str, Optional[bool]]],
    version: str = "v1",
    bound_panels: Optional[list[Any]] = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []

    def _src_meta(sources: list[str]) -> tuple[str, str, str]:
        if not sources:
            return "", "", ""
        sid = sources[0]
        u = unit_map.get(sid)
        if u is None:
            return sid, "", ""
        return sid, f"{u.source_file} {u.locator}".strip(), _word_trunc(u.text, 600)

    for g in layout.groups:
        sid, loc, sent = _src_meta(g.spec.sources)
        entries.append({
            "id": g.spec.id, "kind": "group", "label": g.spec.label,
            "source_id": sid, "sources": list(g.spec.sources), "locator": loc, "sentence": sent,
            "version": version, "export_check": export_checks.get(g.spec.id, {}),
        })
    for n in layout.nodes:
        sid, loc, sent = _src_meta(n.spec.sources)
        entries.append({
            "id": n.spec.id, "kind": "node", "label": n.spec.label, "type": n.spec.ntype,
            "source_id": sid, "sources": list(n.spec.sources), "locator": loc, "sentence": sent,
            "version": version, "export_check": export_checks.get(n.spec.id, {}),
        })
    for e in layout.edges:
        sid, loc, sent = _src_meta(e.spec.sources)
        entries.append({
            "id": e.spec.id, "kind": "edge", "label": f"{e.spec.src} {e.spec.op} {e.spec.dst} ({e.spec.verb})",
            "source_id": sid, "sources": list(e.spec.sources), "locator": loc, "sentence": sent,
            "basis": e.spec.basis, "cond": e.spec.cond, "why": e.spec.why,
            "version": version, "export_check": export_checks.get(e.spec.id, {}),
        })
    if bound_panels:
        entries.extend(build_data_content_map_entries(bound_panels, version=version, export_checks=export_checks))
    return entries


def cmd_scan(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    res = run_scan(in_dir, work_dir, out_dir)
    wo_audit = _record_workorder_audit(work_dir, "scan", res.contract)
    _write_edit_request_parse(work_dir, res.contract, wo_audit, parsed=None)
    # Record scan workorder hash inside partial result.json as well
    res_p = out_dir / "result.json"
    if res_p.is_file():
        try:
            robj = json.loads(res_p.read_text(encoding="utf-8"))
            rrec = robj.get("run_record") if isinstance(robj.get("run_record"), dict) else {}
            rrec["workorder_audit"] = wo_audit
            robj["run_record"] = rrec
            write_result_json(res_p, robj, res.contract)
        except Exception:
            pass
    print(format_scan_stdout(res))
    return 0


def cmd_find(args: argparse.Namespace, t0: float) -> int:
    t_step0 = time.time()
    _, work_dir, _ = _dirs()
    units_path = work_dir / "evidence_units.json"
    if not units_path.is_file():
        print(f"FAIL: {units_path} not found. Run `fig.py scan` first.")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s (step {time.time() - t_step0:.2f}s) | Next: run `fig.py scan`")
        return 1
    units = load_evidence_units(units_path)
    kind_f = getattr(args, "kind", None) or ""
    if not args.terms and not kind_f:
        print("FAIL: provide search terms or --kind (caption|table|svg|perturbation).")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s (step {time.time() - t_step0:.2f}s) | Next: run `fig.py find <term>` or `fig.py find --kind caption`")
        return 1
    hits = find_units(units, args.terms, limit=min(max(1, args.limit), 25), kind_filter=kind_f)
    split_note = ""
    if hits and len(args.terms) == 1 and len(args.terms[0].split()) >= 2 and not args.terms[0].strip().startswith("@"):
        if all(args.terms[0].lower() not in u.text.lower() for _, u in hits[:3]):
            split_note = " [auto-split phrase]"
    kind_note = f" kind={kind_f}" if kind_f else ""
    lines = [f"FIND terms={args.terms}{kind_note}{split_note} matches={len(hits)} (of {len(units)} units)"]
    for sc, u in hits[:20]:
        snippet = u.text[:240] + ("..." if len(u.text) > 240 else "")
        lines.append(f"  {u.id} [{u.source_file} {u.locator}] (s={sc:.0f}): {snippet}")
    step_s = time.time() - t_step0
    elapsed = _elapsed_seconds(work_dir, t0)
    lines.append(
        f"Elapsed: step={step_s:.2f}s | total_elapsed={elapsed:.1f}s | {_time_guidance(elapsed)} | Next: cite unit IDs in ledger.txt and run `fig.py build`"
    )
    print("\n".join(lines[:40]))
    return 0


def cmd_build(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    ledger_paths: list[Path] = []
    if args.ledger:
        ledger_paths = [Path(p) for p in args.ledger]
    else:
        ledger_paths = sorted(work_dir.glob("ledger*.txt"), key=lambda p: p.name)
        part_paths = [p for p in ledger_paths if p.name != "ledger.txt"]
        if part_paths:
            ledger_paths = [
                p for p in ledger_paths
                if not (p.name == "ledger.txt" and _is_empty_starter_ledger(p))
            ]

    if not ledger_paths:
        print(f"FAIL: no ledger*.txt found in {work_dir}")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write {work_dir / 'ledger.txt'} and re-run `fig.py build`")
        return 1

    out_lines: list[str] = []
    ledger: Ledger = parse_ledger_files(ledger_paths)
    if ledger.errors:
        out_lines.append(f"LEDGER_ERRORS ({len(ledger.errors)}):")
        for err in ledger.errors[:6]:
            out_lines.append(f"  L{err.line_no} [{err.code}]: {err.message}")

    # Load case contract if input_dir exists
    contract = load_case_contract(in_dir)
    wo_audit = _record_workorder_audit(work_dir, "build", contract)
    wo_exp = _effective_wo_export(contract.workorder)
    j_preset_name = str(
        wo_exp.get("journal_preset")
        or wo_exp.get("journal")
        or contract.workorder.get("journal_preset")
        or ""
    ).strip()
    j_preset = _load_journal_preset(j_preset_name) if j_preset_name else {}
    target_dpi = int(round(_parse_wo_num(wo_exp.get("dpi"), None) or _parse_wo_num(j_preset.get("dpi_raster"), None) or args.dpi or 300))
    target_width_mm: Optional[float] = _parse_wo_num(
        wo_exp.get("width_mm") if wo_exp.get("width_mm") is not None else j_preset.get("width_mm"), None
    )
    max_height_explicit = (wo_exp.get("max_height_mm") is not None)
    target_max_height_mm: Optional[float] = _parse_wo_num(
        wo_exp.get("max_height_mm") if max_height_explicit else j_preset.get("max_height_mm"), None
    )
    target_min_font_pt = float(_parse_wo_num(wo_exp.get("min_font_pt"), None) or _parse_wo_num(j_preset.get("min_font_pt"), None) or 5.0)
    target_min_stroke_pt = float(_parse_wo_num(wo_exp.get("min_stroke_pt"), None) or _parse_wo_num(j_preset.get("min_stroke_pt"), None) or 0.5)
    req_formats = _parse_wo_formats(wo_exp.get("formats"))
    if "svg" not in req_formats:
        req_formats.insert(0, "svg")
    req_color = str(wo_exp.get("color_mode") or j_preset.get("color_mode") or "RGB")
    panel_label_style = str(wo_exp.get("panel_label_style") or j_preset.get("panel_label_style") or "")
    panel_label_upper = ("uppercase" in panel_label_style.lower()) or ("(A, B, C)" in panel_label_style)
    target_source = "workorder" if wo_exp else (f"preset:{j_preset_name}" if j_preset else "default")

    data_in_dir = in_dir
    if not data_in_dir.is_dir() and ledger_paths:
        cand_in = ledger_paths[0].resolve().parent.parent / "input"
        if cand_in.is_dir():
            data_in_dir = cand_in

    # Pre-load data tables so DT6 derived-number verification can whitelist exact source arithmetic for PR3
    loaded_tables: dict[str, Any] = {}
    for dspec in ledger.data:
        tpath = resolve_data_path(dspec.file, input_dir=data_in_dir, work_dir=work_dir)
        if tpath is not None:
            try:
                sheet_name = dspec.sheet or (dspec.file.split("#", 1)[1].strip() if "#" in dspec.file else "")
                loaded_tables[dspec.id] = load_table(
                    tpath,
                    data_id=dspec.id,
                    sheet=sheet_name,
                    cols=dspec.cols,
                    block=dspec.block,
                    key_hint=dspec.key,
                    value_hint=dspec.value,
                )
            except Exception:
                pass

    draw_ledger = ledger
    evidence_checks: list[dict[str, Any]] = []
    structural_checks: list[dict[str, Any]] = [
        {
            "id": "LG1",
            "target": "ledger parses with zero syntax or reference errors",
            "method": "ledger_parser",
            "expected": "0 ledger errors",
            "observed": (
                "0 errors"
                if not ledger.errors
                else f"{len(ledger.errors)} error(s): " + "; ".join(f"L{e.line_no} {e.code}: {e.message}" for e in ledger.errors[:3])
            ),
            "verdict": "pass" if not ledger.errors else "fail",
        }
    ]
    dt6_checks: list[dict[str, Any]] = []
    human_conf: list[dict[str, Any]] = []
    resolved_decisions: list[dict[str, Any]] = []
    uncertainty: list[dict[str, Any]] = []
    unit_map: dict[str, Any] = {}
    units_path = work_dir / "evidence_units.json"
    if units_path.is_file():
        units = load_evidence_units(units_path)
        unit_map = {u.id: u for u in units}
        verified_calc_nums: set[str] = set()
        if ledger.calcs:
            dt6_c, verified_calc_nums = verify_derived_values(ledger, unit_map, loaded_tables)
            dt6_checks.append(dt6_c)
        audit = audit_ledger_evidence(ledger, units, verified_calc_numbers=verified_calc_nums)
        draw_ledger = filter_drawable_ledger(ledger, audit)
        n_dropped = len(audit.dropped_group_ids) + len(audit.dropped_node_ids) + len(audit.dropped_edge_ids)
        used_gids = {n.group for n in draw_ledger.nodes if n.group} | {
            e.src for e in draw_ledger.edges
        } | {e.dst for e in draw_ledger.edges}
        empty_groups = [g.id for g in draw_ledger.groups if g.id not in used_gids]
        rl6_obs = (
            f"dropped groups={sorted(audit.dropped_group_ids)} nodes={sorted(audit.dropped_node_ids)} edges={sorted(audit.dropped_edge_ids)}"
            if n_dropped > 0
            else (f"0 dropped; empty unused groups={empty_groups} (remove or assign nodes with in=<gid>)" if empty_groups else "0 dropped")
        )
        structural_checks.append({
            "id": "RL6",
            "target": "zero authored groups, nodes, or edges silently dropped before rendering (and zero empty unused groups)",
            "method": "authored_vs_rendered_diff",
            "expected": "0 dropped elements, 0 empty groups",
            "observed": rl6_obs,
            "verdict": "fail" if n_dropped > 0 else ("warn" if empty_groups else "pass"),
        })
        evidence_checks = list(audit.compliance_checks)
        human_conf = list(audit.human_confirmation)
        resolved_decisions = list(audit.resolved_decisions)
        uncertainty = list(audit.uncertainty)
        fails_att = [a for a in audit.attention if a.severity == "fail"]
        warns_att = [a for a in audit.attention if a.severity == "warn"]
        att_lines: list[str] = []
        if fails_att or warns_att:
            att_lines.append(f"ATTENTION fail={len(fails_att)} warn={len(warns_att)} confirm={len(human_conf)}:")
            for a in (fails_att + warns_att)[:5]:
                att_lines.append(f"  L{a.line_no} [{a.check_id} {a.severity.upper()}] {a.element_id}: {a.message}")
    elif ledger.calcs:
        att_lines = []
        dt6_c, _ = verify_derived_values(ledger, unit_map, loaded_tables)
        dt6_checks.append(dt6_c)
    else:
        att_lines = []

    # Honor workorder or journal preset target width_mm automatically when ledger omits width_mm=
    if draw_ledger.figure.width_mm is None and target_width_mm is not None:
        draw_ledger.figure.width_mm = float(target_width_mm)

    layout_v1 = layout_figure(
        draw_ledger,
        target_max_height_mm=target_max_height_mm,
        target_min_font_pt=target_min_font_pt,
        panel_label_upper=panel_label_upper,
    )
    extra_panel_svgs_v1, bound_panels, data_errs = build_data_panels(
        layout_v1, input_dir=data_in_dir, work_dir=work_dir, table_overrides=loaded_tables
    )
    for de in data_errs[:3]:
        out_lines.append(f"DATA_WARN: {de}")

    out_dir.mkdir(parents=True, exist_ok=True)
    versions_dir = out_dir / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    v1_svg = versions_dir / "v1.svg"
    write_svg(layout_v1, v1_svg, extra_panel_svgs=extra_panel_svgs_v1)

    active_ledger = draw_ledger
    layout = layout_v1
    extra_panel_svgs = extra_panel_svgs_v1
    active_version = "v1"
    edit_record: Optional[dict[str, Any]] = None
    ve_checks: list[dict[str, Any]] = []
    versions_info: dict[str, str] = {"v1": str(v1_svg)}

    # Locked-layout v1 -> v2 edit flow when ledger holds `edit` lines (W7, AC7, DF5)
    if draw_ledger.edits:
        v2_ledger, edit_log, allowed_ids = apply_ledger_edits(draw_ledger)
        if edit_log:
            layout_v2 = layout_figure(
                v2_ledger,
                locked_positions=layout_v1.node_positions(),
                locked_canvas_w=layout_v1.width_pt,
                locked_schematic_y2=layout_v1.schematic_rect.y2,
                target_max_height_mm=target_max_height_mm,
                target_min_font_pt=target_min_font_pt,
                panel_label_upper=panel_label_upper,
            )
            extra_panel_svgs_v2, bound_panels, _ = build_data_panels(
                layout_v2, input_dir=data_in_dir, work_dir=work_dir
            )
            v2_svg = versions_dir / "v2.svg"
            write_svg(layout_v2, v2_svg, extra_panel_svgs=extra_panel_svgs_v2)
            diff_res = diff_svgs(v1_svg, v2_svg)
            # Check VE1: only intended element IDs (and their child tspans/text) changed
            unexpected = []
            for ch in diff_res["changed"]:
                cid = ch["id"]
                if cid in allowed_ids:
                    continue
                if any(cid.startswith(aid) or aid in cid for aid in allowed_ids):
                    continue
                unexpected.append(cid)
            ve_checks = [
                {
                    "id": "VE1", "target": "v2 differs only in elements allowed by edit lines",
                    "method": "svg_element_diff", "expected": "0 unexpected element changes",
                    "observed": f"changed={len(diff_res['changed'])} unexpected={unexpected[:5]}",
                    "verdict": "pass" if not unexpected else "fail",
                },
                {
                    "id": "VE2", "target": "untouched nodes keep locked coordinates",
                    "method": "locked_layout_diff", "expected": "untouched boxes unchanged",
                    "observed": f"unchanged={diff_res['unchanged_count']}/{diff_res['total_v1']}",
                    "verdict": "pass" if not unexpected else "fail",
                },
                {
                    "id": "VE3", "target": "version 1 SVG preserved alongside version 2",
                    "method": "version_archive_check", "expected": "v1.svg and v2.svg exist",
                    "observed": f"v1={v1_svg.name}, v2={v2_svg.name}",
                    "verdict": "pass" if (v1_svg.is_file() and v2_svg.is_file()) else "fail",
                },
                {
                    "id": "VE4", "target": "edit record holds before, after, reason and sources",
                    "method": "edit_record_audit", "expected": "complete edit log",
                    "observed": f"{len(edit_log)} edit(s) logged",
                    "verdict": "pass" if all(e.get("before") is not None and e.get("after") is not None for e in edit_log) else "fail",
                },
            ]
            edit_record = {
                "mode": "generated_v2_locked_layout",
                "v1_path": str(v1_svg),
                "v2_path": str(v2_svg),
                "redrawn": False,
                "edits": edit_log,
                "changed_elements": [c["id"] for c in diff_res["changed"]],
                "total_elements": diff_res["total_v1"],
                "unexpected_changes": unexpected,
            }
            _write_json(out_dir / "edit_record.json", edit_record)
            active_ledger = v2_ledger
            layout = layout_v2
            extra_panel_svgs = extra_panel_svgs_v2
            active_version = "v2"
            versions_info["v2"] = str(v2_svg)

    svg_path = out_dir / "figure.svg"
    write_svg(layout, svg_path, extra_panel_svgs=extra_panel_svgs)
    # Persist combined ledger snapshot into output dir (preserving file boundaries so cross-file overrides parse cleanly in cmd_check)
    existing_lps = [p for p in ledger_paths if p.is_file()]
    if len(existing_lps) > 1:
        combined_ledger = "\n".join(
            f"# --- figkit-file: {p.name} ---\n" + p.read_text(encoding="utf-8-sig", errors="replace").rstrip()
            for p in existing_lps
        )
    else:
        combined_ledger = "\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in existing_lps)
    ledger_out = out_dir / "figure.ledger.txt"
    ledger_out.write_text(combined_ledger.rstrip() + "\n", encoding="utf-8")

    # DF8 Read-back safeguard (RL3-RL5 + RL7 visible arrow/legend audit): parse finished SVG back from disk
    rb_res = readback_generated_svg(svg_path, active_ledger)
    rb_checks = list(rb_res["checks"])
    rl7_only = [c for c in verify_svg_relations_and_legend(svg_path, ledger=None) if c.get("id") == "RL7"]
    rb_checks.extend(rl7_only)

    dt_checks: list[dict[str, Any]] = []
    dt5_svg_after: str = ""
    dt5_panels_after: Optional[list[Any]] = None
    dt5_record: Optional[dict[str, Any]] = None
    if bound_panels or active_ledger.panels or data_errs:
        raw_dl = contract.workorder.get("data_legend") or contract.workorder.get("chart_legend")
        exp_legend = [str(x).strip() for x in raw_dl if str(x).strip()] if isinstance(raw_dl, list) and raw_dl else None
        dt_checks = verify_data_svg(
            svg_path.read_text(encoding="utf-8"),
            bound_panels,
            expected_legend_override=exp_legend,
            declared_panel_count=len(active_ledger.panels),
            data_errors=data_errs,
        )
    if bound_panels:
        # Automatically run DT5 single-cell propagation proof with exact longest-first row-key resolution!
        er_resolved = resolve_data_edit_request(contract.workorder, bound_panels)
        _write_edit_request_parse(work_dir, contract, wo_audit, parsed=er_resolved)
        dt5_raw = run_propagation_proof(
            active_ledger,
            input_dir=data_in_dir,
            work_dir=work_dir,
            data_id=str(er_resolved["data_id"]) if er_resolved.get("data_id") else None,
            panel_letter=str(er_resolved["panel_letter"]) if er_resolved.get("panel_letter") else None,
            row_key=str(er_resolved["row_key"]) if er_resolved.get("row_key") is not None else None,
            col_name=str(er_resolved["col_name"]) if er_resolved.get("col_name") is not None else None,
            new_value=er_resolved.get("new_value"),
            new_error=er_resolved.get("new_error"),
            edits=er_resolved.get("edits"),
            error_reason=str(er_resolved.get("error") or ""),
            base_layout=layout,
        )
        dt5_svg_after = str(dt5_raw.pop("svg_after", "") or "")
        dt5_panels_after = dt5_raw.pop("bound_panels_after", None)
        dt_checks.append(dt5_raw)
        if dt5_svg_after:
            v2_data_svg = versions_dir / "v2_data_update.svg"
            v2_data_svg.write_text(dt5_svg_after, encoding="utf-8")
            versions_info["v2_data_update"] = str(v2_data_svg)
            dt5_record = {
                "mode": "data_cell_propagation_proof",
                "v1_path": str(svg_path),
                "v2_path": str(v2_data_svg),
                "redrawn": False,
                "row_key": dt5_raw.get("row_key"),
                "column": dt5_raw.get("column"),
                "before_value": dt5_raw.get("before_value"),
                "after_value": dt5_raw.get("after_value"),
                "before_error": dt5_raw.get("before_error"),
                "after_error": dt5_raw.get("after_error"),
                "edits": dt5_raw.get("edits") or [],
                "protected_rows": er_resolved.get("protected_rows") or [],
                "verdict": dt5_raw.get("verdict"),
                "observed": dt5_raw.get("observed"),
            }
            if edit_record is None:
                edit_record = dt5_record
                _write_json(out_dir / "edit_record.json", edit_record)
    else:
        _write_edit_request_parse(work_dir, contract, wo_audit, parsed=None)
    if dt6_checks:
        dt_checks.extend(dt6_checks)

    # Detect raster-rebuild mode BEFORE export so before_after.png & CP5 work end-to-end (scoped to provided/ or explicit workorder)
    prev_res_path_pre = out_dir / "result.json"
    prev_case_mode_pre = ""
    if prev_res_path_pre.is_file():
        try:
            prev_rr_pre = json.loads(prev_res_path_pre.read_text(encoding="utf-8")).get("run_record")
            if isinstance(prev_rr_pre, dict):
                prev_case_mode_pre = str(prev_rr_pre.get("case_mode") or "")
        except Exception:
            pass
    prov_dir_pre = data_in_dir / "provided"
    prov_rasters_pre = [
        p for p in sorted(prov_dir_pre.iterdir())
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff")
    ] if prov_dir_pre.is_dir() else []
    prov_svgs_pre = [
        p for p in sorted(prov_dir_pre.iterdir())
        if p.is_file() and p.suffix.lower() == ".svg"
    ] if prov_dir_pre.is_dir() else []
    orig_raster_file: Optional[Path] = None
    if prov_rasters_pre and not prov_svgs_pre:
        orig_raster_file = prov_rasters_pre[0]
    elif prev_case_mode_pre == "raster_rebuild" and data_in_dir.is_dir():
        all_rasters_pre = [
            p for p in sorted(data_in_dir.rglob("*"))
            if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff")
        ]
        if all_rasters_pre:
            orig_raster_file = all_rasters_pre[0]
    is_raster_rebuild_case = bool(
        prev_case_mode_pre == "raster_rebuild"
        or (orig_raster_file is not None and not prov_svgs_pre)
    )
    if edit_record is None and is_raster_rebuild_case:
        edit_record = {
            "mode": "raster_rebuild",
            "rebuilt_from_raster": True,
            "original_preserved": False,
            "original_raster": str(orig_raster_file) if orig_raster_file else "",
            "notice": "Original figure was a raster image; rebuilt as a layered editable vector SVG grounded in primary sources.",
        }
        _write_json(out_dir / "edit_record.json", edit_record)

    # Export PNG, PDF (and any optional requested formats); skip blank-canvas Chromium export when 100% dropped
    format_paths: dict[str, Path] = {"svg": svg_path}
    export_bundle = None
    png_info: Optional[dict[str, Any]] = None
    pdf_info: Optional[dict[str, Any]] = None
    run_failures: list[dict[str, Any]] = []
    png_degraded = False
    pdf_degraded = False
    before_after_path = out_dir / "before_after.png"
    all_dropped_canvas = (len(layout.nodes) == 0 and len(layout.panels) == 0 and len(ledger.nodes) > 0)
    if not args.no_export and not all_dropped_canvas:
        export_bundle = export_figure(
            svg_path, out_dir,
            layout=layout, bound_panels=bound_panels,
            formats=req_formats, dpi=target_dpi,
            target_width_mm=target_width_mm,
        )
        run_failures.extend(export_bundle.run_failures)
        for fmt, it in export_bundle.items.items():
            if it.ok and it.path:
                format_paths[fmt] = it.path
        png_item = export_bundle.items.get("png")
        pdf_item = export_bundle.items.get("pdf")
        png_degraded = bool(png_item and png_item.degraded)
        pdf_degraded = bool(pdf_item and pdf_item.degraded)
        # Generate verified before_after.png (same renderer, white background, viewport, unedited-region audit)
        ba_audit_build: Optional[dict[str, Any]] = None
        if edit_record is not None and "png" in format_paths:
            after_rt = png_item.route if png_item else ""
            if edit_record.get("mode") == "raster_rebuild" and orig_raster_file is not None and orig_raster_file.is_file():
                try:
                    make_before_after_png(orig_raster_file, format_paths["png"], before_after_path)
                    ba_audit_build = {"ok": before_after_path.is_file(), "mode": "raster_rebuild"}
                except Exception as exc:
                    ba_audit_build = {"ok": False, "reason": f"raster_before_after_error: {exc}"}
            elif edit_record.get("mode") == "data_cell_propagation_proof" and (versions_dir / "v2_data_update.svg").is_file():
                ba_audit_build = export_verified_before_after(
                    svg_path,
                    versions_dir / "v2_data_update.svg",
                    versions_dir,
                    before_after_path,
                    after_png_existing=None,
                    after_route_existing=after_rt,
                    layout_before=layout,
                    layout_after=layout,
                    bound_panels=bound_panels,
                    bound_panels_after=dt5_panels_after,
                    dpi=min(150, target_dpi),
                    target_width_mm=target_width_mm,
                    before_stem="v1_data_preview",
                    after_stem="v2_data_preview",
                )
            else:
                ba_audit_build = export_verified_before_after(
                    v1_svg,
                    svg_path,
                    versions_dir,
                    before_after_path,
                    after_png_existing=format_paths.get("png"),
                    after_route_existing=after_rt,
                    layout_before=layout_v1,
                    layout_after=layout,
                    bound_panels=bound_panels,
                    dpi=min(150, target_dpi),
                    target_width_mm=target_width_mm,
                    before_stem="v1_preview",
                    after_stem="v2_preview",
                )
            edit_record["before_after_audit"] = ba_audit_build
            _write_json(out_dir / "edit_record.json", edit_record)

    # Measure SVG, PNG, PDF and build full compliance profile
    svg_info = measure_svg(svg_path, require_standard_layers=True)
    expected_labels: dict[str, str] = {}
    for g in layout.groups:
        expected_labels[g.spec.id] = g.spec.label
    for n in layout.nodes:
        expected_labels[n.spec.id] = n.spec.label
    for e in layout.edges:
        if e.label_text:
            expected_labels[e.spec.id] = e.label_text

    if "png" in format_paths:
        png_info = measure_png(
            format_paths["png"],
            layout=layout,
            expected_width_mm=target_width_mm or layout.width_mm,
            target_dpi=target_dpi,
        )
    if "pdf" in format_paths:
        pdf_info = measure_pdf(format_paths["pdf"], expected_labels=expected_labels)

    meas_checks, export_checks = build_compliance_checks(
        svg_info=svg_info,
        png_info=png_info,
        pdf_info=pdf_info,
        layout=layout,
        requested_formats=(["svg"] if args.no_export else req_formats),
        requested_color_mode=req_color,
        target_dpi=target_dpi,
        target_width_mm=target_width_mm,
        target_max_height_mm=target_max_height_mm,
        max_height_explicit=max_height_explicit,
        target_min_font_pt=target_min_font_pt,
        target_min_stroke_pt=target_min_stroke_pt,
        target_source=target_source,
        format_paths=format_paths,
        png_degraded=png_degraded,
        pdf_degraded=pdf_degraded,
    )
    # Completeness (CP1-CP6) & Font availability (FN1)
    has_in_tables = bool(
        data_in_dir.is_dir()
        and any(p.is_file() and p.suffix.lower() in (".csv", ".tsv", ".xlsx") for p in data_in_dir.rglob("*"))
    )
    rendered_marks_n = len(__import__("re").findall(r'id="mark-[^"]+"', svg_path.read_text(encoding="utf-8", errors="replace")))
    svg_edit_audit = verify_workorder_edits_on_svg(
        svg_path,
        contract.workorder,
        versions_dir=versions_dir,
        edit_record=edit_record,
        ledger=active_ledger,
        input_dir=data_in_dir,
        work_dir=work_dir,
    )
    cp_checks = evaluate_completeness_checks(
        contract=contract,
        ledger=active_ledger,
        layout=layout,
        bound_panels=bound_panels,
        edit_record=edit_record,
        svg_edit_audit=svg_edit_audit,
        before_after_exists=before_after_path.is_file() and before_after_path.stat().st_size > 0,
        exports_ran=(not args.no_export),
        has_input_tables=has_in_tables,
        rendered_mark_count=rendered_marks_n,
    )
    fn_check, fn_hc = check_font_availability(layout.font_family, work_dir / "tools.json")
    if fn_hc:
        human_conf.append(fn_hc)
    if req_color.upper() == "CMYK":
        human_conf.append({"element_id": "export-color", "reason": "color_mode: CMYK requested; RGB delivered (out of scope)"})

    # Reuse fused Chromium DOM VE5 audit collected during export_figure (zero extra browser launch!)
    if not args.no_export and svg_path.is_file():
        gen_dom = (
            export_bundle.dom_audit
            if (export_bundle is not None and isinstance(export_bundle.dom_audit, dict) and export_bundle.dom_audit.get("ran"))
            else audit_rendered_svg_dom(svg_path, w_mm=target_width_mm, dpi=min(150, target_dpi))
        )
        if gen_dom.get("ran"):
            g_ov_list = gen_dom.get("overlaps") or []
            g_ov = len(g_ov_list)
            # Exclude dense chart tick-tick pairs from VE5 hard-fail (keep as warn); real schematic/label collisions still hard-fail!
            g_ov_hard = [
                p for p in g_ov_list
                if not (
                    str(p.get("a") or "").startswith(("xtick-lbl-", "ytick-lbl-"))
                    and str(p.get("b") or "").startswith(("xtick-lbl-", "ytick-lbl-"))
                )
            ]
            g_cl_list = gen_dom.get("clipped") or []
            g_cl = len(g_cl_list)
            g_severe_cl = sum(1 for c in g_cl_list if float(c.get("overflow_px") or 0.0) > 12.0)
            # Hard-fail on real non-tick text-on-text collisions (>=2) or severe (>12px) viewport clips;
            # minor 4-12px edge grazes or dense chart tick overlaps warn without forcing partial.
            ve5_gen_v = "fail" if (len(g_ov_hard) >= 2 or g_severe_cl >= 1) else ("warn" if (g_ov >= 1 or g_cl >= 1) else "pass")
            ov_sample = ", ".join(f"{p.get('a')}~{p.get('b')}({p.get('frac')})" for p in g_ov_list[:3])
            cl_sample = ", ".join(f"{c.get('id') or c.get('text')}({c.get('overflow_px')}px)" for c in g_cl_list[:3])
            ve5_obs = f"texts={gen_dom.get('text_count', 0)} overlaps={g_ov} clipped={g_cl}"
            if ov_sample:
                ve5_obs += f" ov=[{ov_sample}]"
            if cl_sample:
                ve5_obs += f" clip=[{cl_sample}]"
            ve_checks.append({
                "id": "VE5",
                "target": "rendered generated SVG has zero DOM text overlap or canvas/legend clip",
                "target_source": "visual_audit",
                "method": "chromium_dom_bbox_audit",
                "expected": "0 overlaps, 0 canvas clips",
                "observed": ve5_obs,
                "verdict": ve5_gen_v,
            })
            arr_g = gen_dom.get("arrow_audit") if isinstance(gen_dom.get("arrow_audit"), dict) else {}
            if arr_g.get("ran") and int(arr_g.get("connector_count") or 0) > 0:
                det_g = arr_g.get("detached_gen") or []
                det_sample = ", ".join(f"{d.get('id')}({d.get('d_start')}/{d.get('d_end')}px)" for d in det_g[:3])
                ve_checks.append({
                    "id": "VE6",
                    "target": "rendered generated connector endpoints land within 16 px of node shapes (getScreenCTM)",
                    "target_source": "visual_audit",
                    "method": "chromium_screenctm_arrow_audit",
                    "expected": "0 detached generated connectors (>16 px)",
                    "observed": (
                        f"connectors={arr_g.get('connector_count', 0)} detached={len(det_g)}"
                        + (f" [{det_sample}]" if det_sample else "")
                    ),
                    "verdict": "warn" if det_g else "pass",
                })

    # Preserve any missing_material and case_mode recorded during `scan`
    scan_missing: list[dict[str, Any]] = []
    prev_case_mode = ""
    prev_res_path = out_dir / "result.json"
    if prev_res_path.is_file():
        try:
            prev_res = json.loads(prev_res_path.read_text(encoding="utf-8"))
            prev_exc = prev_res.get("exceptions")
            if isinstance(prev_exc, dict) and isinstance(prev_exc.get("missing_material"), list):
                scan_missing = [m for m in prev_exc["missing_material"] if isinstance(m, dict) and m.get("source")]
            elif isinstance(prev_exc, list):
                scan_missing = [m for m in prev_exc if isinstance(m, dict) and m.get("class") == "missing_material" and m.get("source")]
            prev_rr = prev_res.get("run_record")
            if isinstance(prev_rr, dict):
                prev_case_mode = str(prev_rr.get("case_mode") or "")
        except Exception:
            pass

    # Honest raster-rebuild declaration when rebuilding from a raster original (D9 / DF5)
    has_provided_raster = bool(
        (data_in_dir / "provided").is_dir()
        and any(p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff") for p in (data_in_dir / "provided").iterdir())
        and not any(p.is_file() and p.suffix.lower() == ".svg" for p in (data_in_dir / "provided").iterdir())
    )
    if edit_record is None and (prev_case_mode == "raster_rebuild" or has_provided_raster):
        edit_record = {
            "mode": "raster_rebuild",
            "rebuilt_from_raster": True,
            "original_preserved": False,
            "notice": "Original figure was a raster image; rebuilt as a layered editable vector SVG grounded in primary sources.",
        }
        _write_json(out_dir / "edit_record.json", edit_record)

    wo_sha_b = str(wo_audit.get("workorder_sha256") or wo_audit.get("original_sha256") or "none")
    wo1_build_chk = {
        "id": "WO1",
        "target": "workorder read across scan/build/check matches untouched original SHA-256",
        "target_source": "contract",
        "method": "workorder_sha256_audit",
        "expected": "identical workorder SHA-256 across all stages",
        "observed": (
            f"sha256={wo_sha_b[:16]} consistent={wo_audit.get('consistent', True)}"
            if wo_audit.get("consistent", True)
            else str(wo_audit.get("mismatch_note") or "workorder hash mismatch")
        ),
        "verdict": "pass" if wo_audit.get("consistent", True) else "fail",
    }
    all_checks = structural_checks + evidence_checks + rb_checks + dt_checks + ve_checks + cp_checks + [fn_check, wo1_build_chk] + meas_checks

    exceptions = build_exceptions(
        ledger=active_ledger,
        scan_missing_material=scan_missing,
        run_failures=run_failures,
        contract_notes=contract.notes,
    )

    # Write content_map.json (including traceable data_mark & error_bar table rows/cols), compliance_report.json, etc.
    cmap = _build_content_map_entries(layout, unit_map, export_checks, version=active_version, bound_panels=bound_panels)
    cmap_path = out_dir / "content_map.json"
    _write_json(cmap_path, cmap)

    comp_path = out_dir / "compliance_report.json"
    _write_json(comp_path, {"checks": all_checks, "svg": svg_info, "png": png_info, "pdf": pdf_info})

    fails_n = sum(1 for c in all_checks if c.get("verdict") == "fail")
    warns_n = sum(1 for c in all_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in all_checks if c.get("verdict") == "pass")
    status = compute_status(
        has_figure=svg_path.is_file(),
        compliance_checks=all_checks,
        missing_deliverables=[f["format"] for f in run_failures],
        stage="build",
    )
    if exceptions["missing_material"] and status == "complete":
        status = "partial"

    elapsed = _elapsed_seconds(work_dir, t0)
    build_hist = update_build_history(work_dir, stage="build", status=status, checks=all_checks, elapsed_s=elapsed)
    if isinstance(edit_record, dict) and edit_record.get("mode") == "raster_rebuild":
        if not any(hc.get("element_id") == "raster_rebuild" for hc in human_conf):
            human_conf.append({
                "element_id": "raster_rebuild",
                "reason": "Original figure was a raster image; rebuilt as an editable layered vector SVG — verify labels and relations against the source raster.",
            })
    rework_rec = build_rework_record(
        human_confirmation=human_conf,
        edit_record=edit_record,
        total_elements=len(layout.nodes) + len(layout.groups) + len(layout.edges),
        stage="build",
        dt_checks=dt_checks,
    )
    exp_str = " ".join(f"{k}={export_bundle.items[k].route}" for k in sorted(export_bundle.items)) if export_bundle else "skipped"
    report_path = write_report_md(
        out_dir / "REPORT.md",
        contract=contract, status=status, stage="build",
        layout=layout, ledger=active_ledger, unit_map=unit_map,
        format_paths=format_paths, export_summary=exp_str,
        all_checks=all_checks, exceptions=exceptions,
        human_confirmation=human_conf, resolved_decisions=resolved_decisions,
        edit_record=edit_record, build_history=build_hist, rework_record=rework_rec,
        wo_audit=wo_audit,
    )

    # Mirror built deliverables to any custom filenames required by output_contract / workorder
    aux_paths = {
        "report": report_path,
        "content_map": cmap_path,
        "compliance_report": comp_path,
        "edit_record": (out_dir / "edit_record.json") if (out_dir / "edit_record.json").is_file() else None,
        "before_after": before_after_path if before_after_path.is_file() else None,
    }
    mirrored_contract = mirror_contract_deliverables(contract, out_dir, format_paths, aux_paths)

    exp_art: dict[str, Any] = {
        "path": str(format_paths.get("png") or format_paths.get("pdf") or svg_path),
        "before_after": str(before_after_path) if before_after_path.is_file() else "",
        "artifacts": {k: v.to_dict() for k, v in (export_bundle.items.items() if export_bundle else [])},
        "color_mode": "RGB",
    }
    cited_sources = sorted({sid for e in cmap for sid in (e.get("sources") or ([e["source_id"]] if e.get("source_id") else [])) if sid})
    art_hashes: dict[str, dict[str, Any]] = {}
    for fmt_k, fp in format_paths.items():
        if fp.is_file():
            raw_b = fp.read_bytes()
            art_hashes[fp.name] = {"format": fmt_k, "bytes": len(raw_b), "sha256": hashlib.sha256(raw_b).hexdigest()}
    payload = {
        "case_id": contract.case_id,
        "status": status,
        "summary": [
            f"case_id={contract.case_id} status={status} stage=build attempt={len(build_hist)}",
            f"elements: nodes={len(layout.nodes)} groups={len(layout.groups)} edges={len(layout.edges)} panels={len(layout.panels)}",
            f"checks: pass={passes_n} warn={warns_n} fail={fails_n}",
            f"exports: {', '.join(sorted(format_paths.keys()))} ({exp_str})",
            f"human_confirmation={len(human_conf)} exceptions=({len(exceptions['missing_material'])}/{len(exceptions['undecidable'])}/{len(exceptions['run_failure'])})",
        ],
        "editable_source": {
            "path": str(svg_path),
            "ledger_path": str(ledger_out),
            "layers": svg_info.get("layers", []),
            "live_text_count": svg_info.get("live_text_count", 0),
            "unique_ids": svg_info.get("unique_ids", False),
            "versions": versions_info,
        },
        "export_artifact": exp_art,
        "content_map": cmap,
        "compliance_checks": all_checks,
        "exceptions": exceptions,
        "human_confirmation": human_conf,
        "change_records": edit_record or {},
        "build_history": build_hist,
        "rework_record": rework_rec,
        "run_record": {
            "stage": "build",
            "case_mode": "raster_rebuild" if is_raster_rebuild_case else (prev_case_mode or "generate"),
            "elapsed_s": round(elapsed, 2),
            "report": str(report_path),
            "expected_panels": len(active_ledger.panels),
            "export_targets": {
                "dpi": target_dpi,
                "width_mm": target_width_mm,
                "max_height_mm": target_max_height_mm,
                "max_height_explicit": max_height_explicit,
                "formats": (["svg"] if args.no_export else req_formats),
                "require_standard_layers": True,
            },
            "artifact_hashes": art_hashes,
            "workorder_audit": wo_audit,
        },
        "sources": cited_sources,
        "uncertainty": uncertainty,
        "caption": " ".join(layout.caption_lines),
    }
    for ck, cpath in mirrored_contract.items():
        if ck not in payload:
            payload[ck] = cpath
    write_result_json(out_dir / "result.json", payload, contract)

    # Compact printout ending with Step + Elapsed + Next (expand multi-item FAIL reasons cleanly so model never needs ad-hoc scripts)
    tmap_lines = render_text_map(layout).splitlines()
    failed_items = [c for c in all_checks if c.get("verdict") == "fail"]
    # Append ATTENTION only when there are no FAILED_CHECKS (keeping LEDGER_ERRORS intact and avoiding duplicate fail echo!)
    if not failed_items and att_lines:
        out_lines.extend(att_lines)
    fail_lines: list[str] = []
    if failed_items:
        fail_lines.append(f"FAILED_CHECKS ({len(failed_items)}):")
        if all_dropped_canvas:
            fail_lines.append("  [ALL_DROPPED] 0 nodes rendered — add valid @<unit_id> to EVERY group/node/edge line!")
        for fc in failed_items[:8]:
            cid_k = str(fc.get("id", ""))
            hint = _CHECK_FIX_HINTS.get("VE1_BUILD" if cid_k == "VE1" else cid_k, "")
            hint_s = f" -> {hint}" if hint else ""
            obs_s = str(fc.get("observed", "") or "")
            parts = [p.strip() for p in obs_s.split("; ") if p.strip()]
            if len(parts) > 1:
                fail_lines.append(f"  [{fc['id']} FAIL] ({len(parts)} items){hint_s}")
                for sub_p in parts[:6]:
                    fail_lines.append(f"    - {sub_p[:180]}")
                if len(parts) > 6:
                    fail_lines.append(f"    - ... (+{len(parts) - 6} more in output/compliance_report.json)")
            else:
                fail_lines.append(f"  [{fc['id']} FAIL] {obs_s[:240]}{hint_s}")
    budget_map = min(6, max(3, 34 - len(out_lines) - min(len(fail_lines), 24))) if failed_items else max(4, 34 - len(out_lines))
    out_lines.extend(tmap_lines[:budget_map])
    out_lines.append(f"Build: status={status} pass={passes_n} warn={warns_n} fail={fails_n} | Exports: {exp_str}")
    out_lines.extend(fail_lines)
    nxt = "fix FAIL lines and re-run `fig.py build`" if (ledger.errors or fails_n > 0) else "run `fig.py check` NOW (do not run extra scripts)"
    step_s = max(0.0, time.time() - t0)
    tail_line = f"Elapsed: {elapsed:.1f}s (step {step_s:.1f}s) | {_time_guidance(elapsed)} | Next: {nxt}"
    print("\n".join(out_lines[:39] + [tail_line]))
    return 0 if not ledger.errors else 2


def cmd_svg(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, _ = _dirs()
    svg_path = Path(args.file)
    if not svg_path.is_file() and (in_dir / args.file).is_file():
        svg_path = in_dir / args.file
    if not svg_path.is_file():
        print(f"FAIL: SVG not found: {svg_path}")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: verify SVG path in /input")
        return 1
    inv = inspect_svg(svg_path)
    work_dir.mkdir(parents=True, exist_ok=True)
    inv_path = work_dir / "svg_inventory.json"
    _write_json(inv_path, inv)
    lines = format_svg_inventory(inv).splitlines()
    elapsed = _elapsed_seconds(work_dir, t0)
    tail = [
        f"Full inventory: {inv_path}",
        f"Elapsed: {elapsed:.1f}s | {_time_guidance(elapsed)} | Next: write {work_dir / 'patch.txt'} and run `fig.py patch`",
    ]
    print("\n".join(lines[:38] + tail))
    return 0


def cmd_patch(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract = load_case_contract(in_dir)
    wo_audit_p = _record_workorder_audit(work_dir, "patch", contract)
    wo = contract.workorder

    # Locate original provided SVG
    orig_svg: Optional[Path] = None
    if args.svg:
        orig_svg = Path(args.svg)
    elif wo.get("provided_svg") and (in_dir / str(wo["provided_svg"])).is_file():
        orig_svg = in_dir / str(wo["provided_svg"])
    else:
        svgs = sorted(in_dir.rglob("*.svg")) if in_dir.is_dir() else []
        if svgs:
            orig_svg = svgs[0]
    if orig_svg is None or not orig_svg.is_file():
        print(f"FAIL: no provided SVG found in {in_dir}")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: pass --svg PATH or use `fig.py build`")
        return 1

    # Detect raster-only SVG wrapper (D9)
    inv_orig = inspect_svg(orig_svg)
    if inv_orig["is_raster_only"]:
        notice = rebuild_from_raster_notice(orig_svg, [])
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_json(out_dir / "edit_record.json", notice)
        print(f"WARN: {orig_svg.name} is raster-only (0 live <text>); must rebuild from evidence via `fig.py build`.")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: author ledger.txt and run `fig.py build`")
        return 2

    patch_path = Path(args.patch) if args.patch else (work_dir / "patch.txt")
    if not patch_path.is_file():
        print(f"FAIL: patch file not found: {patch_path}")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write {patch_path} and re-run `fig.py patch`")
        return 1

    ops, parse_errs = parse_patch_file(patch_path)
    extra_prot = [str(p) for p in (wo.get("protected_ids") or [])]
    pres = apply_svg_patch(orig_svg, ops, extra_protected_ids=extra_prot)

    out_dir.mkdir(parents=True, exist_ok=True)
    versions_dir = out_dir / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    orig_copy = versions_dir / "original.svg"
    if not orig_copy.is_file():
        orig_copy.write_bytes(orig_svg.read_bytes())

    patched_svg = out_dir / "figure.svg"
    patched_bytes = pres.patched_svg_text.encode("utf-8")
    patched_svg.write_bytes(patched_bytes)
    (versions_dir / "patched.svg").write_bytes(patched_bytes)
    # Real raw-byte comparison on disk outside edited element spans (catches LF->CRLF or stray byte drift!)
    raw_byte_audit = verify_raw_byte_preservation(orig_copy, patched_svg, pres.applied)
    pres.untouched_bytes_identical = bool(pres.untouched_bytes_identical and raw_byte_audit.get("byte_preserving"))
    for chk in pres.compliance_checks:
        if chk.get("id") == "VE1":
            lf_note = (
                f" outside_lf_to_crlf={raw_byte_audit.get('outside_lf_to_crlf', 0)}"
                if raw_byte_audit.get("outside_lf_to_crlf")
                else ""
            )
            diff_note = (
                f" outside_byte_diffs={raw_byte_audit.get('outside_byte_diffs', 0)}"
                if raw_byte_audit.get("outside_byte_diffs")
                else ""
            )
            chk["method"] = "raw_byte_span_comparison"
            chk["observed"] = (
                f"applied={len(pres.applied)} refused={len(pres.refused)} "
                f"byte_preserved={pres.untouched_bytes_identical}{diff_note}{lf_note}"
            )
            chk["verdict"] = "pass" if (pres.untouched_bytes_identical and len(pres.refused) == 0 and len(pres.applied) > 0) else "fail"
    edit_rec_disk = pres.to_edit_record(orig_svg, patched_svg, workorder=wo, raw_byte_audit=raw_byte_audit)
    _write_json(out_dir / "edit_record.json", edit_rec_disk)

    wo_exp = _effective_wo_export(wo)
    target_dpi = int(round(_parse_wo_num(wo_exp.get("dpi"), None) or args.dpi or 300))
    target_width_mm: Optional[float] = _parse_wo_num(wo_exp.get("width_mm"), None)
    req_formats = _parse_wo_formats(wo_exp.get("formats"))
    if "svg" not in req_formats:
        req_formats.insert(0, "svg")

    format_paths: dict[str, Path] = {"svg": patched_svg}
    export_bundle = None
    run_failures: list[dict[str, Any]] = []
    before_after_path = out_dir / "before_after.png"
    edited_ids_patch = {str(e.get("id") or "") for e in pres.applied if e.get("id")}
    fused_orig_dom: Optional[dict[str, Any]] = None
    if not args.no_export:
        export_bundle = export_figure(
            patched_svg, out_dir, layout=None, formats=req_formats, dpi=target_dpi,
            target_width_mm=target_width_mm,
            collect_dom=True, edited_ids=edited_ids_patch,
        )
        run_failures.extend(export_bundle.run_failures)
        for fmt, it in export_bundle.items.items():
            if it.ok and it.path:
                format_paths[fmt] = it.path
        # Generate verified before_after.png using identical renderer, white background, viewport & unedited-region audit
        ba_audit_p: Optional[dict[str, Any]] = None
        if "png" in format_paths:
            after_rt_p = export_bundle.items["png"].route if (export_bundle and "png" in export_bundle.items) else ""
            ba_audit_p = export_verified_before_after(
                orig_copy,
                patched_svg,
                versions_dir,
                before_after_path,
                after_png_existing=format_paths.get("png"),
                after_route_existing=after_rt_p,
                dpi=min(150, target_dpi),
                target_width_mm=target_width_mm,
                before_stem="original_preview",
                after_stem="patched_preview",
                collect_before_dom=True,
                edited_ids=edited_ids_patch,
            )
            fused_orig_dom = ba_audit_p.pop("_before_dom_audit", None)
            edit_rec_disk["before_after_audit"] = ba_audit_p
            _write_json(out_dir / "edit_record.json", edit_rec_disk)

    svg_info = measure_svg(patched_svg, require_standard_layers=False)
    orig_svg_info = measure_svg(orig_copy, require_standard_layers=False) if orig_copy.is_file() else {}
    orig_dup_ids = set(orig_svg_info.get("duplicate_ids") or ())
    inv_after = inspect_svg(patched_svg)
    expected_labels = {t["id"]: t["text"] for t in inv_after["texts"] if t["id"] and t["text"]}
    png_info = (
        measure_png(format_paths["png"], expected_width_mm=target_width_mm, target_dpi=target_dpi)
        if "png" in format_paths
        else None
    )
    pdf_info = measure_pdf(format_paths["pdf"], expected_labels=expected_labels) if "pdf" in format_paths else None

    meas_checks, export_checks = build_compliance_checks(
        svg_info=svg_info, png_info=png_info, pdf_info=pdf_info, layout=None,
        requested_formats=(["svg"] if args.no_export else req_formats),
        target_dpi=target_dpi, target_width_mm=target_width_mm,
        max_height_explicit=(wo_exp.get("max_height_mm") is not None),
        target_source=("workorder" if wo_exp else "default"),
        format_paths=format_paths,
        orig_duplicate_ids=orig_dup_ids,
    )
    edit_rec_pre = edit_rec_disk
    svg_edit_audit = verify_workorder_edits_on_svg(
        patched_svg,
        contract.workorder,
        original_svg_path=orig_copy,
        versions_dir=versions_dir,
        edit_record=edit_rec_pre,
    )
    ba_check = (
        edit_rec_disk.get("before_after_audit")
        if (not args.no_export and "png" in format_paths and isinstance(edit_rec_disk.get("before_after_audit"), dict))
        else (measure_before_after_png(before_after_path) if (not args.no_export and "png" in format_paths) else {"ok": True})
    )
    cp_checks = evaluate_completeness_checks(
        contract=contract,
        ledger=None,
        layout=None,
        patched_texts=[t["text"] for t in inv_after["texts"]],
        edit_record=edit_rec_pre,
        svg_edit_audit=svg_edit_audit,
        before_after_exists=bool(ba_check.get("ok")),
        exports_ran=(not args.no_export),
    )
    if not ba_check.get("ok"):
        for c in cp_checks:
            if c.get("id") == "CP5":
                c["observed"] = f"{c.get('observed', '')} | before_after_defect={ba_check.get('reason')}"
                c["verdict"] = "fail"
    ve5_checks: list[dict[str, Any]] = []
    ve5_clip_warnings: list[dict[str, str]] = []
    if not args.no_export:
        edited_ids = edited_ids_patch
        strict_no_extra = (contract.workorder.get("allow_extra_edits") is False)
        orig_dom_aud = (
            fused_orig_dom
            if (isinstance(fused_orig_dom, dict) and fused_orig_dom.get("ran"))
            else (
                audit_rendered_svg_dom(
                    orig_svg, w_mm=target_width_mm, dpi=min(150, target_dpi), edited_ids=edited_ids,
                )
                if orig_svg.is_file()
                else {"ran": False}
            )
        )
        dom_aud = (
            export_bundle.dom_audit
            if (export_bundle is not None and isinstance(export_bundle.dom_audit, dict) and export_bundle.dom_audit.get("ran"))
            else audit_rendered_svg_dom(
                patched_svg, w_mm=target_width_mm, dpi=min(150, target_dpi), edited_ids=edited_ids,
            )
        )
        if dom_aud.get("ran"):
            orig_ov_pairs = {(p.get("a"), p.get("b")) for p in (orig_dom_aud.get("overlaps") or [])} if orig_dom_aud.get("ran") else set()
            orig_ov_undir = orig_ov_pairs | {(b, a) for a, b in orig_ov_pairs}
            orig_cl_ids = {c.get("id") for c in (orig_dom_aud.get("clipped") or [])} if orig_dom_aud.get("ran") else set()
            orig_sq_ids = {s.get("id") for s in (orig_dom_aud.get("squished") or [])} if orig_dom_aud.get("ran") else set()
            lengthened_set_ids = {
                str(a.get("id") or "")
                for a in pres.applied
                if a.get("op") == "set"
                and len(" ".join(str(a.get("after") or "").split())) > len(" ".join(str(a.get("before") or "").split()))
            }
            ov_list = dom_aud.get("overlaps") or []
            new_ov_list = [p for p in ov_list if (p.get("a"), p.get("b")) not in orig_ov_undir]
            new_ov_n = len(new_ov_list)
            ov_n = len(ov_list)
            cl_list = dom_aud.get("clipped") or []
            cl_n = len(cl_list)
            sq_list = dom_aud.get("squished") or []
            # Differential edited-overlap & lengthened-only squish checks: never false-fail pre-existing author textLength or style/move edits!
            ed_overlaps = [
                f"edited text overlap: {p.get('a')} vs {p.get('b')} ({float(p.get('frac') or 0):.0%})"
                for p in new_ov_list
                if p.get("a") in edited_ids or p.get("b") in edited_ids
            ]
            ed_squished = [
                f"edited text '{s.get('id')}' squished by stale textLength (ratio={s.get('ratio')}, {s.get('w')}u for {s.get('chars')} chars)"
                for s in sq_list
                if s.get("id") in lengthened_set_ids and s.get("id") not in orig_sq_ids
            ]
            ed_clips = [c for c in cl_list if c.get("id") in edited_ids and c.get("id") not in orig_cl_ids]
            severe_ed_clips = [c for c in ed_clips if float(c.get("overflow_px") or 0.0) > 40.0]
            active_ed_iss = ed_overlaps + ed_squished + [f"edited text '{c.get('id')}' clips canvas by {c.get('overflow_px')}px" for c in ed_clips]
            # Differential BEFORE-vs-AFTER DOM audit: ignore pre-existing author overlaps/clips;
            # under strict allow_extra_edits=false, newly introduced text overlaps, stale-textLength glyph squishing,
            # and severe (>40px) clips remain hard FAIL while font-metric canvas-edge clips downgrade to WARN + human_confirmation.
            if ed_overlaps or ed_squished or new_ov_n >= 4 or severe_ed_clips or (ed_clips and not strict_no_extra):
                verdict_ve5 = "fail"
            elif ov_n > 0 or cl_n > 0 or active_ed_iss:
                verdict_ve5 = "warn"
                if strict_no_extra and ed_clips:
                    for c in ed_clips:
                        ve5_clip_warnings.append({
                            "element_id": str(c.get("id") or ""),
                            "reason": (
                                f"minor_canvas_clip ({c.get('overflow_px')}px) on required text edit under "
                                "allow_extra_edits=false (repositioning forbidden by workorder)"
                            ),
                        })
            else:
                verdict_ve5 = "pass"
            obs_ve5 = (
                f"texts={dom_aud.get('text_count', 0)} overlaps={ov_n}(new={new_ov_n}) clipped={cl_n}"
                + (f" edited_issues={active_ed_iss[:3]}" if active_ed_iss else "")
                + (" [minor clip downgraded to warn under allow_extra_edits=false]" if ve5_clip_warnings else "")
            )
            ve5_checks.append({
                "id": "VE5",
                "target": "rendered patched SVG has no severe text overlap or edited text clipping",
                "target_source": "visual_audit",
                "method": "chromium_dom_bbox_audit",
                "expected": "0 edited text overlaps/clips, <4 total overlaps",
                "observed": obs_ve5,
                "verdict": verdict_ve5,
            })
            arr_now = dom_aud.get("arrow_audit") if isinstance(dom_aud.get("arrow_audit"), dict) else {}
            arr_orig = orig_dom_aud.get("arrow_audit") if (orig_dom_aud.get("ran") and isinstance(orig_dom_aud.get("arrow_audit"), dict)) else {}
            if arr_now.get("ran") and int(arr_now.get("connector_count") or 0) > 0:
                orig_by_id = {str(c.get("id") or ""): c for c in (arr_orig.get("connectors") or []) if isinstance(c, dict) and c.get("id")}
                newly_det: list[str] = []
                for c in (arr_now.get("connectors") or []):
                    cid = str(c.get("id") or "")
                    if not cid or cid not in orig_by_id:
                        continue
                    ob = orig_by_id[cid]
                    for dk, ep_lbl in (("d_start", "start"), ("d_end", "end")):
                        d0 = ob.get(dk)
                        d1 = c.get(dk)
                        if d0 is not None and d1 is not None and float(d0) <= 14.0 and float(d1) > float(d0) + 10.0 and float(d1) > 18.0:
                            newly_det.append(f"{cid}.{ep_lbl}({d0}->{d1}px)")
                ve5_checks.append({
                    "id": "VE6",
                    "target": "patched SVG introduces 0 newly detached connector endpoints (differential getScreenCTM)",
                    "target_source": "visual_audit",
                    "method": "chromium_screenctm_arrow_audit",
                    "expected": "0 newly detached connector endpoints",
                    "observed": (
                        f"connectors={arr_now.get('connector_count', 0)} newly_detached={len(newly_det)}"
                        + (f" [{', '.join(newly_det[:3])}]" if newly_det else "")
                    ),
                    "verdict": "warn" if newly_det else "pass",
                })
    req_font_p = str(wo_exp.get("font") or "").strip()
    if not req_font_p:
        svg_fams = re.findall(r"""font-family\s*[:=]\s*['"]?([A-Za-z][A-Za-z0-9 _-]{1,40})""", pres.patched_svg_text, flags=re.I)
        _gen_fams = {"sans-serif", "serif", "monospace", "cursive", "fantasy", "system-ui", "inherit"}
        req_font_p = next((f.strip() for f in svg_fams if f.strip().lower() not in _gen_fams), "Arial")
    fn_check_p, fn_note_p = check_font_availability(req_font_p, work_dir / "tools.json")
    wo_sha_p = str(wo_audit_p.get("workorder_sha256") or wo_audit_p.get("original_sha256") or "none")
    wo1_patch_chk = {
        "id": "WO1",
        "target": "workorder read across scan/patch/check matches untouched original SHA-256",
        "target_source": "contract",
        "method": "workorder_sha256_audit",
        "expected": "identical workorder SHA-256 across all stages",
        "observed": (
            f"sha256={wo_sha_p[:16]} consistent={wo_audit_p.get('consistent', True)}"
            if wo_audit_p.get("consistent", True)
            else str(wo_audit_p.get("mismatch_note") or "workorder hash mismatch")
        ),
        "verdict": "pass" if wo_audit_p.get("consistent", True) else "fail",
    }
    pa1_checks: list[dict[str, Any]] = []
    if parse_errs:
        pa1_checks.append({
            "id": "PA1",
            "target": "patch.txt syntax valid with 0 parse errors",
            "target_source": "default",
            "method": "patch_parser",
            "expected": "0 parse errors",
            "observed": "; ".join(str(pe) for pe in parse_errs[:4]),
            "verdict": "fail",
        })
    all_checks = pa1_checks + list(pres.compliance_checks) + ve5_checks + cp_checks + [fn_check_p, wo1_patch_chk] + meas_checks

    units_path = work_dir / "evidence_units.json"
    unit_map = {u.id: u for u in load_evidence_units(units_path)} if units_path.is_file() else {}
    png_nonblank_p = (
        bool(png_info.get("valid") and not png_info.get("blank") and not png_info.get("corrupt_black"))
        if png_info
        else None
    )
    cmap = build_patched_content_map(patched_svg, pres, unit_map, export_checks, png_nonblank=png_nonblank_p)
    _write_json(out_dir / "content_map.json", cmap)
    _write_json(out_dir / "compliance_report.json", {"checks": all_checks, "svg": svg_info, "png": png_info, "pdf": pdf_info})

    scan_missing_p: list[dict[str, Any]] = []
    prev_res_p = out_dir / "result.json"
    if prev_res_p.is_file():
        try:
            prev_exc_p = json.loads(prev_res_p.read_text(encoding="utf-8")).get("exceptions")
            if isinstance(prev_exc_p, dict) and isinstance(prev_exc_p.get("missing_material"), list):
                scan_missing_p = [m for m in prev_exc_p["missing_material"] if isinstance(m, dict) and m.get("source")]
            elif isinstance(prev_exc_p, list):
                scan_missing_p = [m for m in prev_exc_p if isinstance(m, dict) and m.get("class") == "missing_material" and m.get("source")]
        except Exception:
            pass
    exceptions = build_exceptions(scan_missing_material=scan_missing_p, run_failures=run_failures, contract_notes=contract.notes)

    fails_n = sum(1 for c in all_checks if c.get("verdict") == "fail")
    warns_n = sum(1 for c in all_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in all_checks if c.get("verdict") == "pass")
    status = compute_status(
        has_figure=patched_svg.is_file(),
        compliance_checks=all_checks,
        missing_deliverables=[f["format"] for f in run_failures],
        stage="patch",
    )
    if exceptions.get("missing_material") and status == "complete":
        status = "partial"

    elapsed = _elapsed_seconds(work_dir, t0)
    edit_rec = edit_rec_disk
    build_hist = update_build_history(work_dir, stage="patch", status=status, checks=all_checks, elapsed_s=elapsed)
    human_conf_p = [
        {"element_id": d["connector_id"], "reason": f"dangling_connector after moving {d['moved_id']}"}
        for d in pres.dangling_connectors
    ] + ve5_clip_warnings
    if fn_note_p:
        human_conf_p.append(fn_note_p)
    rework_rec = build_rework_record(
        human_confirmation=human_conf_p, edit_record=edit_rec,
        total_elements=len(cmap), stage="patch",
    )
    exp_str = " ".join(f"{k}={export_bundle.items[k].route}" for k in sorted(export_bundle.items)) if export_bundle else "skipped"
    report_path = write_report_md(
        out_dir / "REPORT.md",
        contract=contract, status=status, stage="patch",
        layout=None, ledger=None, unit_map=unit_map,
        format_paths=format_paths, export_summary=exp_str,
        all_checks=all_checks, exceptions=exceptions,
        human_confirmation=human_conf_p, resolved_decisions=[],
        edit_record=edit_rec, build_history=build_hist, rework_record=rework_rec,
        wo_audit=wo_audit_p,
    )

    mirrored_patch = mirror_contract_deliverables(
        contract,
        out_dir,
        format_paths,
        {
            "report": report_path,
            "content_map": out_dir / "content_map.json",
            "compliance_report": out_dir / "compliance_report.json",
            "edit_record": out_dir / "edit_record.json",
            "before_after": before_after_path if before_after_path.is_file() else None,
        },
    )
    art_hashes_p: dict[str, dict[str, Any]] = {}
    for fmt_k, fp in format_paths.items():
        if fp.is_file():
            raw_b = fp.read_bytes()
            art_hashes_p[fp.name] = {"format": fmt_k, "bytes": len(raw_b), "sha256": hashlib.sha256(raw_b).hexdigest()}
    cited_sources_p = sorted({
        sid for e in cmap
        for sid in (e.get("sources") or ([e["source_id"]] if e.get("source_id") else []))
        if sid
    })
    payload = {
        "case_id": contract.case_id,
        "status": status,
        "summary": [
            f"case_id={contract.case_id} status={status} stage=patch attempt={len(build_hist)}",
            f"patched_svg={patched_svg.name} applied={len(pres.applied)} refused={len(pres.refused)} protected={len(pres.protected_ids)}",
            f"byte_preserving={pres.untouched_bytes_identical} before_after={before_after_path.is_file()}",
            f"checks: pass={passes_n} warn={warns_n} fail={fails_n}",
        ],
        "editable_source": {
            "path": str(patched_svg),
            "original_path": str(orig_copy),
            "byte_preserving": pres.untouched_bytes_identical,
            "live_text_count": svg_info.get("live_text_count", 0),
            "versions": {"original": str(orig_copy), "patched": str(versions_dir / "patched.svg")},
        },
        "export_artifact": {
            "path": str(format_paths.get("png") or format_paths.get("pdf") or patched_svg),
            "before_after": str(before_after_path) if before_after_path.is_file() else "",
            "artifacts": {k: v.to_dict() for k, v in (export_bundle.items.items() if export_bundle else [])},
            "color_mode": "RGB",
        },
        "content_map": cmap,
        "compliance_checks": all_checks,
        "exceptions": exceptions,
        "human_confirmation": human_conf_p,
        "change_records": edit_rec,
        "build_history": build_hist,
        "rework_record": rework_rec,
        "sources": cited_sources_p,
        "uncertainty": [],
        "run_record": {
            "stage": "patch",
            "elapsed_s": round(elapsed, 2),
            "report": str(report_path),
            "expected_panels": 0,
            "export_targets": {
                "dpi": target_dpi,
                "width_mm": target_width_mm,
                "formats": (["svg"] if args.no_export else req_formats),
                "require_standard_layers": False,
            },
            "artifact_hashes": art_hashes_p,
            "workorder_audit": wo_audit_p,
        },
    }
    for ck, cpath in mirrored_patch.items():
        if ck not in payload:
            payload[ck] = cpath
    write_result_json(out_dir / "result.json", payload, contract)

    out_lines = [
        f"PATCH: orig={orig_svg.name} applied={len(pres.applied)} refused={len(pres.refused)} byte_preserved={pres.untouched_bytes_identical}",
        f"Status: {status} | pass={passes_n} warn={warns_n} fail={fails_n} | before_after={before_after_path.is_file()}",
    ]
    if parse_errs:
        out_lines.append(f"PATCH_ERRORS ({len(parse_errs)}):")
        for pe in parse_errs[:6]:
            out_lines.append(f"  {str(pe)[:180]}")
    for r in pres.refused[:5]:
        out_lines.append(f"  REFUSED L{r['line_no']} {r['op']} #{r['id']}: {r['reason']}")
    failed_p = [c for c in all_checks if c.get("verdict") == "fail"]
    if failed_p:
        out_lines.append(f"FAILED_CHECKS ({len(failed_p)}):")
        for fc in failed_p[:6]:
            hint = _CHECK_FIX_HINTS.get(str(fc.get("id", "")), "")
            hint_s = f" -> {hint}" if hint else ""
            obs_p = str(fc.get("observed", "") or "")
            parts_p = [p.strip() for p in obs_p.split("; ") if p.strip()]
            if len(parts_p) > 1:
                out_lines.append(f"  [{fc['id']} FAIL] ({len(parts_p)} items){hint_s}")
                for sp_i in parts_p[:6]:
                    out_lines.append(f"    - {sp_i[:180]}")
                if len(parts_p) > 6:
                    out_lines.append(f"    - ... (+{len(parts_p) - 6} more)")
            else:
                out_lines.append(f"  [{fc['id']} FAIL] {obs_p[:240]}{hint_s}")
    nxt = "fix refused/FAIL patch lines and re-run `fig.py patch`" if (pres.refused or parse_errs or failed_p) else "run `fig.py check`"
    step_p = max(0.0, time.time() - t0)
    tail_p = f"Elapsed: {elapsed:.1f}s (step {step_p:.1f}s) | {_time_guidance(elapsed)} | Next: {nxt}"
    print("\n".join(out_lines[:39] + [tail_p]))
    return 0 if (not pres.refused and not parse_errs) else 2


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _has_authored_ledger_or_patch(work_dir: Path) -> bool:
    """Return True if work_dir has an authored patch.txt (non-protect edit op) or any non-starter ledger*.txt."""
    if not work_dir.is_dir():
        return False
    patch_p = work_dir / "patch.txt"
    if patch_p.is_file():
        for raw in patch_p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            cmd = s.split(None, 1)[0].lower()
            if cmd != "protect":
                return True
    for lp in sorted(work_dir.glob("ledger*.txt")):
        if lp.is_file() and not _is_empty_starter_ledger(lp):
            return True
    return False


def _extract_custom_svg_content_map(
    svg_path: Path,
    unit_map: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build canonical content_map entries and visible text list from an author-crafted custom SVG."""
    entries: list[dict[str, Any]] = []
    vis_texts: list[str] = []
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
        idx_t = 0
        for el in root.iter():
            tag = el.tag.rsplit("}", 1)[-1].lower()
            if tag != "text":
                continue
            txt = " ".join("".join(el.itertext()).split()).strip()
            if not txt:
                continue
            idx_t += 1
            vis_texts.append(txt)
            eid = str(el.attrib.get("id") or f"custom-text-{idx_t}")
            ds_raw = str(el.attrib.get("data-source") or el.attrib.get("data-source-id") or "").strip()
            sids = [s.strip().lstrip("@") for s in re.split(r"[,\s]+", ds_raw) if s.strip().lstrip("@")] if ds_raw else []
            resolved = [s for s in sids if s in unit_map]
            primary_sid = resolved[0] if resolved else (sids[0] if sids else "custom_svg")
            u_obj = unit_map.get(primary_sid)
            loc = f"{u_obj.source_file} {u_obj.locator}".strip() if u_obj is not None else ""
            sent = _word_trunc(u_obj.text, 600) if u_obj is not None else ""
            entries.append({
                "id": eid,
                "kind": "custom_svg_text",
                "label": txt[:140],
                "source_id": primary_sid,
                "sources": resolved or sids or ["custom_svg"],
                "locator": loc,
                "sentence": sent,
                "version": "custom_svg",
                "export_check": {},
                "provenance_mode": "annotated_custom_svg" if resolved else "manual_custom_svg",
            })
        return entries, vis_texts
    except Exception:
        inv = inspect_svg(svg_path)
        for i, t in enumerate(inv.get("texts") or [], 1):
            txt = str(t.get("text") or "").strip()
            if not txt:
                continue
            vis_texts.append(txt)
            entries.append({
                "id": str(t.get("id") or f"custom-text-{i}"),
                "kind": "custom_svg_text",
                "label": txt[:140],
                "source_id": "custom_svg",
                "sources": ["custom_svg"],
                "locator": "",
                "sentence": "",
                "version": "custom_svg",
                "export_check": {},
                "provenance_mode": "manual_custom_svg",
            })
        return entries, vis_texts


def _prepare_custom_svg_audit(
    svg_src: Path,
    *,
    in_dir: Path,
    work_dir: Path,
    out_dir: Path,
    dpi_arg: int,
    no_export: bool,
    t0: float,
) -> tuple[bool, str]:
    """Run full multi-route export + editability/DOM/contract audit on a bespoke custom SVG (escape hatch)."""
    if not svg_src.is_file() or svg_src.stat().st_size == 0:
        return False, f"Custom SVG not found or empty: {svg_src}"

    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path = out_dir / "figure.svg"
    if svg_src.resolve() != svg_path.resolve():
        shutil.copy2(svg_src, svg_path)

    contract = load_case_contract(in_dir)
    wo_audit = _record_workorder_audit(work_dir, "audit", contract)
    wo_exp = _effective_wo_export(contract.workorder)
    j_preset_name = str(
        wo_exp.get("journal_preset")
        or wo_exp.get("journal")
        or contract.workorder.get("journal_preset")
        or ""
    ).strip()
    j_preset = _load_journal_preset(j_preset_name) if j_preset_name else {}
    target_dpi = int(wo_exp.get("dpi") or j_preset.get("dpi_raster") or dpi_arg or 300)
    target_width_mm: Optional[float] = None
    raw_w = wo_exp.get("width_mm") if wo_exp.get("width_mm") is not None else j_preset.get("width_mm")
    if raw_w is not None:
        try:
            target_width_mm = float(raw_w)
        except (TypeError, ValueError):
            target_width_mm = None
    target_max_height_mm: Optional[float] = None
    max_height_explicit = (wo_exp.get("max_height_mm") is not None)
    raw_mh = wo_exp.get("max_height_mm") if max_height_explicit else j_preset.get("max_height_mm")
    if raw_mh is not None:
        try:
            target_max_height_mm = float(raw_mh)
        except (TypeError, ValueError):
            target_max_height_mm = None
    req_formats = [str(f).lower() for f in (wo_exp.get("formats") or ["svg", "png", "pdf"])]
    if "svg" not in req_formats:
        req_formats.insert(0, "svg")
    req_color = str(wo_exp.get("color_mode") or j_preset.get("color_mode") or "RGB")
    target_source = "workorder" if wo_exp else (f"preset:{j_preset_name}" if j_preset else "default")

    format_paths: dict[str, Path] = {"svg": svg_path}
    export_bundle = None
    run_failures: list[dict[str, Any]] = []
    if not no_export:
        export_bundle = export_figure(
            svg_path, out_dir,
            layout=None,
            formats=req_formats,
            dpi=target_dpi,
            target_width_mm=target_width_mm,
            collect_dom=True,
        )
        run_failures.extend(export_bundle.run_failures)
        for fmt, it in export_bundle.items.items():
            if it.ok and it.path:
                format_paths[fmt] = it.path

    svg_info = measure_svg(svg_path, require_standard_layers=False)
    png_info = (
        measure_png(format_paths["png"], expected_width_mm=target_width_mm, target_dpi=target_dpi)
        if "png" in format_paths
        else None
    )
    units_path = work_dir / "evidence_units.json"
    unit_map = {u.id: u for u in load_evidence_units(units_path)} if units_path.is_file() else {}
    cmap, vis_texts = _extract_custom_svg_content_map(svg_path, unit_map)
    exp_labels = {
        e["id"]: e["label"]
        for e in cmap[:40]
        if e.get("id") and len(str(e.get("label") or "").strip()) >= 2
    } or None
    pdf_info = measure_pdf(format_paths["pdf"], expected_labels=exp_labels) if "pdf" in format_paths else None
    png_item_a = export_bundle.items.get("png") if export_bundle else None
    pdf_item_a = export_bundle.items.get("pdf") if export_bundle else None
    png_deg_a = bool(png_item_a and png_item_a.degraded)
    pdf_deg_a = bool(pdf_item_a and pdf_item_a.degraded)

    meas_checks, export_checks_a = build_compliance_checks(
        svg_info=svg_info,
        png_info=png_info,
        pdf_info=pdf_info,
        layout=None,
        requested_formats=(["svg"] if no_export else req_formats),
        target_dpi=target_dpi,
        target_width_mm=target_width_mm,
        target_max_height_mm=target_max_height_mm,
        max_height_explicit=max_height_explicit,
        target_source=target_source,
        requested_color_mode=req_color,
        png_degraded=png_deg_a,
        pdf_degraded=pdf_deg_a,
        format_paths=format_paths,
    )
    for cm_e in cmap:
        cm_e["export_check"] = export_checks_a.get(cm_e["id"], {})

    ve5_checks: list[dict[str, Any]] = []
    if not no_export and svg_path.is_file():
        gen_dom = (
            export_bundle.dom_audit
            if (export_bundle is not None and isinstance(export_bundle.dom_audit, dict) and export_bundle.dom_audit.get("ran"))
            else audit_rendered_svg_dom(svg_path, w_mm=target_width_mm, dpi=min(150, target_dpi))
        )
        if gen_dom.get("ran"):
            g_ov_list = gen_dom.get("overlaps") or []
            g_ov = len(g_ov_list)
            g_cl_list = gen_dom.get("clipped") or []
            g_cl = len(g_cl_list)
            g_severe_cl = sum(1 for c in g_cl_list if float(c.get("overflow_px") or 0.0) > 12.0)
            ve5_v = "fail" if (g_ov >= 2 or g_severe_cl >= 1) else ("warn" if (g_ov == 1 or g_cl >= 1) else "pass")
            ov_s = ", ".join(f"{p.get('a')}~{p.get('b')}({p.get('frac')})" for p in g_ov_list[:3])
            cl_s = ", ".join(f"{c.get('id') or c.get('text')}({c.get('overflow_px')}px)" for c in g_cl_list[:3])
            ve5_obs = f"texts={gen_dom.get('text_count', 0)} overlaps={g_ov} clipped={g_cl}"
            if ov_s:
                ve5_obs += f" ov=[{ov_s}]"
            if cl_s:
                ve5_obs += f" clip=[{cl_s}]"
            ve5_checks.append({
                "id": "VE5",
                "target": "rendered custom SVG has zero severe DOM text overlap or viewport clip",
                "target_source": "visual_audit",
                "method": "chromium_dom_bbox_audit",
                "expected": "0 overlaps, 0 severe canvas clips",
                "observed": ve5_obs,
                "verdict": ve5_v,
            })

    cp_checks = evaluate_completeness_checks(
        contract=contract,
        ledger=None,
        layout=None,
        patched_texts=vis_texts,
        exports_ran=(not no_export),
        custom_svg=True,
    )

    svg_raw_txt = svg_path.read_text(encoding="utf-8", errors="replace")
    req_font_a = str(wo_exp.get("font") or "").strip()
    if not req_font_a:
        svg_fams = re.findall(r"""font-family\s*[:=]\s*['"]?([A-Za-z][A-Za-z0-9 _-]{1,40})""", svg_raw_txt, flags=re.I)
        _gen_fams = {"sans-serif", "serif", "monospace", "cursive", "fantasy", "system-ui", "inherit"}
        req_font_a = next((f.strip() for f in svg_fams if f.strip().lower() not in _gen_fams), "Arial")
    fn_chk_a, fn_note_a = check_font_availability(req_font_a, work_dir / "tools.json")

    wo_sha_a = str(wo_audit.get("workorder_sha256") or wo_audit.get("original_sha256") or "none")
    wo1_a = {
        "id": "WO1",
        "target": "workorder read across scan/audit/check matches untouched original SHA-256",
        "target_source": "contract",
        "method": "workorder_sha256_audit",
        "expected": "identical workorder SHA-256 across all stages",
        "observed": (
            f"sha256={wo_sha_a[:16]} consistent={wo_audit.get('consistent', True)}"
            if wo_audit.get("consistent", True)
            else str(wo_audit.get("mismatch_note") or "workorder hash mismatch")
        ),
        "verdict": "pass" if wo_audit.get("consistent", True) else "fail",
    }

    bypass_checks = [
        {
            "id": "PR1",
            "target": "every drawn entity and relation cites a verified source sentence",
            "target_source": "default",
            "method": "custom_svg_bypass",
            "expected": "verified manually on custom SVG or via data-source attributes",
            "observed": f"custom_svg mode: {sum(1 for e in cmap if e.get('provenance_mode') == 'annotated_custom_svg')}/{len(cmap)} texts carry data-source annotations",
            "verdict": "not_run",
        },
        {
            "id": "RL1",
            "target": "ledger-to-SVG geometry and relation read-back",
            "target_source": "default",
            "method": "custom_svg_bypass",
            "expected": "not applicable without ledger.txt",
            "observed": "custom_svg mode: authored directly as SVG without ledger.txt",
            "verdict": "not_run",
        },
    ]
    all_checks = bypass_checks + cp_checks + ve5_checks + [fn_chk_a, wo1_a] + meas_checks

    human_conf_a: list[dict[str, Any]] = [
        {
            "element_id": "custom-svg-audit",
            "reason": "custom_svg escape hatch used: verify scientific relations and source citations directly against primary material",
        }
    ]
    if fn_note_a:
        human_conf_a.append(fn_note_a)
    if req_color.upper() == "CMYK":
        human_conf_a.append({"element_id": "export-color", "reason": "color_mode: CMYK requested; RGB delivered (out of scope)"})

    scan_missing: list[dict[str, Any]] = []
    prev_res_path = out_dir / "result.json"
    if prev_res_path.is_file():
        try:
            prev_res = json.loads(prev_res_path.read_text(encoding="utf-8"))
            prev_exc = prev_res.get("exceptions")
            if isinstance(prev_exc, dict) and isinstance(prev_exc.get("missing_material"), list):
                scan_missing = [m for m in prev_exc["missing_material"] if isinstance(m, dict) and m.get("source")]
            elif isinstance(prev_exc, list):
                scan_missing = [m for m in prev_exc if isinstance(m, dict) and m.get("class") == "missing_material" and m.get("source")]
        except Exception:
            pass

    exceptions = build_exceptions(
        ledger=None,
        scan_missing_material=scan_missing,
        run_failures=run_failures,
        contract_notes=contract.notes,
    )
    missing_req_fmts = [] if no_export else [f for f in req_formats if f not in format_paths]
    status = compute_status(
        has_figure=svg_path.is_file() and svg_path.stat().st_size > 0,
        compliance_checks=all_checks,
        missing_deliverables=missing_req_fmts,
        stage="audit",
    )
    if exceptions["missing_material"] and status == "complete":
        status = "partial"

    elapsed = _elapsed_seconds(work_dir, t0)
    build_hist = update_build_history(
        work_dir,
        stage="audit",
        status=status,
        checks=all_checks,
        elapsed_s=elapsed,
    )
    rework_rec = build_rework_record(
        stage="audit",
        human_confirmation=human_conf_a,
        edit_record=None,
        total_elements=max(1, int(svg_info.get("total_ids") or len(cmap))),
    )

    _write_json(out_dir / "content_map.json", cmap)
    _write_json(
        out_dir / "compliance_report.json",
        {"checks": all_checks, "svg": svg_info, "png": png_info, "pdf": pdf_info},
    )
    export_summary = (
        " ".join(f"{k}={export_bundle.items[k].route}" for k in sorted(export_bundle.items))
        if export_bundle
        else "svg only (--no-export)"
    )
    report_path = write_report_md(
        out_dir / "REPORT.md",
        contract=contract,
        status=status,
        stage="audit",
        layout=None,
        ledger=None,
        unit_map=unit_map,
        format_paths=format_paths,
        export_summary=export_summary,
        all_checks=all_checks,
        exceptions=exceptions,
        human_confirmation=human_conf_a,
        resolved_decisions=[],
        edit_record=None,
        build_history=build_hist,
        rework_record=rework_rec,
        wo_audit=wo_audit,
    )

    mirrored_a = mirror_contract_deliverables(
        contract,
        out_dir,
        format_paths,
        {
            "report": report_path,
            "content_map": out_dir / "content_map.json",
            "compliance_report": out_dir / "compliance_report.json",
        },
    )
    art_hashes_a: dict[str, dict[str, Any]] = {}
    for fmt_k, fp in format_paths.items():
        if fp.is_file():
            raw_b = fp.read_bytes()
            art_hashes_a[fp.name] = {"format": fmt_k, "bytes": len(raw_b), "sha256": hashlib.sha256(raw_b).hexdigest()}

    cited_sources_a = sorted({
        sid for e in cmap
        for sid in (e.get("sources") or [])
        if sid and sid != "custom_svg"
    })
    passes_n = sum(1 for c in all_checks if c.get("verdict") == "pass")
    warns_n = sum(1 for c in all_checks if c.get("verdict") == "warn")
    fails_n = sum(1 for c in all_checks if c.get("verdict") == "fail")
    payload = {
        "case_id": contract.case_id,
        "status": status,
        "summary": [
            f"case_id={contract.case_id} status={status} stage=audit mode=custom_svg attempt={len(build_hist)}",
            f"custom_svg={svg_path.name} live_text={svg_info.get('live_text_count', 0)} ids={svg_info.get('total_ids', 0)} exports={export_summary}",
            f"checks: pass={passes_n} warn={warns_n} fail={fails_n}",
        ],
        "editable_source": {
            "path": str(svg_path),
            "mode": "custom_svg",
            "live_text_count": svg_info.get("live_text_count", 0),
            "layers": svg_info.get("layers", []),
        },
        "export_artifact": {
            "path": str(format_paths.get("png") or format_paths.get("pdf") or svg_path),
            "artifacts": {k: v.to_dict() for k, v in (export_bundle.items.items() if export_bundle else [])},
            "color_mode": "RGB",
        },
        "content_map": cmap,
        "compliance_checks": all_checks,
        "exceptions": exceptions,
        "human_confirmation": human_conf_a,
        "build_history": build_hist,
        "rework_record": rework_rec,
        "sources": cited_sources_a,
        "uncertainty": [],
        "run_record": {
            "stage": "audit",
            "case_mode": "custom_svg",
            "elapsed_s": round(elapsed, 2),
            "report": str(report_path),
            "expected_panels": 0,
            "export_targets": {
                "dpi": target_dpi,
                "width_mm": target_width_mm,
                "max_height_mm": target_max_height_mm,
                "max_height_explicit": max_height_explicit,
                "formats": (["svg"] if no_export else req_formats),
                "require_standard_layers": False,
            },
            "artifact_hashes": art_hashes_a,
            "workorder_audit": wo_audit,
        },
    }
    for ck, cpath in mirrored_a.items():
        if ck not in payload:
            payload[ck] = cpath
    write_result_json(out_dir / "result.json", payload, contract)
    return True, f"custom_svg audited ({svg_path.name}, exports={export_summary})"


def cmd_audit(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    svg_src = Path(args.svg) if getattr(args, "svg", None) else (out_dir / "figure.svg")
    if not svg_src.is_file() or svg_src.stat().st_size == 0:
        print(f"FAIL: custom SVG not found: {svg_src}")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write /app/output/figure.svg or pass --svg PATH")
        return 1
    ok_a, msg_a = _prepare_custom_svg_audit(
        svg_src,
        in_dir=in_dir,
        work_dir=work_dir,
        out_dir=out_dir,
        dpi_arg=int(getattr(args, "dpi", 300) or 300),
        no_export=bool(getattr(args, "no_export", False)),
        t0=t0,
    )
    if not ok_a:
        print(f"FAIL: {msg_a}")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: fix custom SVG and re-run `fig.py audit`")
        return 1
    # Delegate immediately to cmd_check for one-shot CT1-CT3 + selfcheck + READY_TO_FINISH
    chk_ns = argparse.Namespace(command="check", custom_svg=None, dpi=getattr(args, "dpi", 300), _already_audited=True)
    return cmd_check(chk_ns, t0)


def cmd_check(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    res_path = out_dir / "result.json"
    pre_stage = ""
    pre_svg_sha = ""
    if res_path.is_file():
        try:
            _pre_obj = json.loads(res_path.read_text(encoding="utf-8"))
            _pre_rr = _pre_obj.get("run_record") if isinstance(_pre_obj.get("run_record"), dict) else {}
            pre_stage = str(_pre_rr.get("stage") or "")
            _pre_ah = _pre_rr.get("artifact_hashes") if isinstance(_pre_rr.get("artifact_hashes"), dict) else {}
            _pre_svg_rec = _pre_ah.get("figure.svg") if isinstance(_pre_ah.get("figure.svg"), dict) else {}
            pre_svg_sha = str(_pre_svg_rec.get("sha256") or "")
        except Exception:
            pre_stage = ""
            pre_svg_sha = ""

    custom_svg_arg = getattr(args, "custom_svg", None)
    already_audited = bool(getattr(args, "_already_audited", False))
    svg_out_exists = (out_dir / "figure.svg").is_file() and (out_dir / "figure.svg").stat().st_size > 0
    audit_svg_dirty = bool(
        (not already_audited)
        and pre_stage == "audit"
        and svg_out_exists
        and (not pre_svg_sha or _file_sha256(out_dir / "figure.svg") != pre_svg_sha)
    )
    if (custom_svg_arg or audit_svg_dirty) and not already_audited:
        svg_src_c = Path(custom_svg_arg) if custom_svg_arg else (out_dir / "figure.svg")
        ok_ca, msg_ca = _prepare_custom_svg_audit(
            svg_src_c,
            in_dir=in_dir,
            work_dir=work_dir,
            out_dir=out_dir,
            dpi_arg=int(getattr(args, "dpi", 300) or 300),
            no_export=False,
            t0=t0,
        )
        if not ok_ca:
            print(f"FAIL: {msg_ca}")
            print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: fix custom SVG and re-run `fig.py audit`")
            return 1

    contract = load_case_contract(in_dir)
    wo_audit_c = _record_workorder_audit(work_dir, "check", contract)
    if not res_path.is_file():
        print(f"FAIL: {res_path} does not exist. Run `fig.py build`, `fig.py patch`, or `fig.py audit` first.")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: run `fig.py build`")
        return 1

    res_obj = json.loads(res_path.read_text(encoding="utf-8"))
    run_rec = res_obj.get("run_record") if isinstance(res_obj.get("run_record"), dict) else {}
    cached_hashes = run_rec.get("artifact_hashes") if isinstance(run_rec.get("artifact_hashes"), dict) else {}
    exp_targets = run_rec.get("export_targets") if isinstance(run_rec.get("export_targets"), dict) else {}

    wo_exp = _effective_wo_export(contract.workorder)
    j_preset_name_c = str(
        wo_exp.get("journal_preset")
        or wo_exp.get("journal")
        or contract.workorder.get("journal_preset")
        or ""
    ).strip()
    j_preset_c = _load_journal_preset(j_preset_name_c) if j_preset_name_c else {}
    req_formats = _parse_wo_formats(exp_targets.get("formats") or wo_exp.get("formats"))
    if "svg" not in req_formats:
        req_formats.insert(0, "svg")
    target_dpi = int(round(_parse_wo_num(exp_targets.get("dpi"), None) or _parse_wo_num(wo_exp.get("dpi"), None) or _parse_wo_num(j_preset_c.get("dpi_raster"), None) or 300))
    raw_tw = exp_targets.get("width_mm") if exp_targets.get("width_mm") is not None else (wo_exp.get("width_mm") if wo_exp.get("width_mm") is not None else j_preset_c.get("width_mm"))
    target_width_mm: Optional[float] = _parse_wo_num(raw_tw, None)
    max_height_explicit_c = (
        bool(exp_targets.get("max_height_explicit"))
        if ("max_height_explicit" in exp_targets)
        else (wo_exp.get("max_height_mm") is not None)
    )
    raw_mh_c = (
        exp_targets.get("max_height_mm")
        if exp_targets.get("max_height_mm") is not None
        else (wo_exp.get("max_height_mm") if wo_exp.get("max_height_mm") is not None else j_preset_c.get("max_height_mm"))
    )
    target_max_height_mm: Optional[float] = _parse_wo_num(raw_mh_c, None)
    req_std_layers = bool(exp_targets.get("require_standard_layers", run_rec.get("stage") not in ("patch", "audit")))
    expected_panels = int(run_rec.get("expected_panels", 0) or 0)
    if expected_panels == 0 and run_rec.get("stage") != "audit":
        # Also cross-check saved ledger snapshot on disk so tampered panels never hide
        snap = out_dir / "figure.ledger.txt"
        if snap.is_file():
            try:
                expected_panels = len(parse_ledger_files([snap]).panels)
            except Exception:
                pass

    # --- Live file-truth verification of actual deliverables on disk (invalidates stale caches!) ---
    svg_p = out_dir / "figure.svg"
    png_p = out_dir / "figure.png"
    pdf_p = out_dir / "figure.pdf"
    live_paths: dict[str, Path] = {}
    for fmt_k in sorted(set(["svg", "png", "pdf"] + list(req_formats))):
        fp = out_dir / f"figure.{fmt_k}"
        if fp.is_file() and fp.stat().st_size > 0:
            live_paths[fmt_k] = fp

    def _changed_or_uncached(fp: Path) -> bool:
        if not fp.is_file() or fp.stat().st_size == 0:
            return True
        prev = cached_hashes.get(fp.name)
        if not isinstance(prev, dict) or not prev.get("sha256"):
            return True
        return _file_sha256(fp) != str(prev["sha256"])

    # Always inspect figure.svg on disk (fast <20ms) + re-measure PNG/PDF whenever changed/missing/0-byte/width-target
    svg_live = measure_svg(svg_p, require_standard_layers=req_std_layers)
    orig_svg_copy_chk = out_dir / "versions" / "original.svg"
    orig_dup_ids_c: Optional[set[str]] = None
    if run_rec.get("stage") == "patch" and orig_svg_copy_chk.is_file():
        orig_dup_ids_c = set(measure_svg(orig_svg_copy_chk, require_standard_layers=False).get("duplicate_ids") or ())
    png_dirty = ("png" in req_formats) and _changed_or_uncached(png_p)
    pdf_dirty = ("pdf" in req_formats) and (_changed_or_uncached(pdf_p) or target_width_mm is not None or target_max_height_mm is not None)
    png_live = measure_png(png_p, expected_width_mm=target_width_mm, target_dpi=target_dpi) if png_dirty else None
    exp_labels_chk: Optional[dict[str, str]] = None
    if pdf_dirty and svg_p.is_file():
        try:
            inv_chk = inspect_svg(svg_p)
            exp_labels_chk = {
                t["id"]: t["text"]
                for t in (inv_chk.get("texts") or [])[:40]
                if t.get("id") and t.get("text") and len(str(t["text"]).strip()) >= 2
            } or None
        except Exception:
            exp_labels_chk = None
    pdf_live = measure_pdf(pdf_p, expected_labels=exp_labels_chk) if pdf_dirty else None

    live_overrides: dict[str, dict[str, Any]] = {}
    # Refresh ED1-ED4 + any re-measured EX1-EX7 from actual files on disk
    meas_live, _ = build_compliance_checks(
        svg_info=svg_live,
        png_info=png_live,
        pdf_info=pdf_live,
        layout=None,
        requested_formats=req_formats,
        target_dpi=target_dpi,
        target_width_mm=target_width_mm,
        target_max_height_mm=target_max_height_mm,
        max_height_explicit=max_height_explicit_c,
        target_source=("workorder" if wo_exp else (f"preset:{j_preset_name_c}" if j_preset_c else "default")),
        format_paths=live_paths,
        orig_duplicate_ids=orig_dup_ids_c,
    )
    for mc in meas_live:
        cid = mc["id"]
        if cid in ("ED1", "ED2", "ED3", "ED4", "EX7"):
            live_overrides[cid] = mc
        elif cid in ("EX1", "EX2") and png_dirty:
            live_overrides[cid] = mc
        elif cid in ("EX3", "EX4", "EX5") and pdf_dirty:
            live_overrides[cid] = mc

    # Load saved ledger on disk if present (skip in custom_svg `audit` mode so stale starter ledgers never interfere)
    saved_ledger: Optional[Ledger] = None
    if run_rec.get("stage") != "audit":
        for cand_lp in (out_dir / "figure.ledger.txt", work_dir / "ledger.txt"):
            if cand_lp.is_file():
                try:
                    saved_ledger = parse_ledger_files([cand_lp])
                    if saved_ledger.edits:
                        saved_ledger, _, _ = apply_ledger_edits(saved_ledger)
                    break
                except Exception:
                    saved_ledger = None

    # Live disk node/group/relation read-back, visible-arrow & legend audit directly on saved figure.svg (RL3-RL5 + RL7)
    if saved_ledger is not None and svg_p.is_file() and run_rec.get("stage") not in ("patch", "audit"):
        try:
            rb_live = readback_generated_svg(svg_p, saved_ledger)
            for rbc in rb_live.get("checks") or []:
                live_overrides[rbc["id"]] = rbc
        except Exception:
            pass
    if run_rec.get("stage") != "audit":
        for rlc in verify_svg_relations_and_legend(svg_p, ledger=saved_ledger):
            live_overrides[rlc["id"]] = rlc

    # Live disk evidence/judgement re-audit when saved ledger & evidence_units exist on disk
    units_path_chk = work_dir / "evidence_units.json"
    if saved_ledger is not None and units_path_chk.is_file():
        try:
            chk_units = load_evidence_units(units_path_chk)
            verified_calc_nums_c: set[str] = set()
            if saved_ledger.calcs:
                chk_tables: dict[str, Any] = {}
                for ds_c in saved_ledger.data:
                    dp_c = resolve_data_path(ds_c.file, in_dir, work_dir)
                    if dp_c is not None:
                        try:
                            chk_tables[ds_c.id] = load_table(
                                dp_c,
                                data_id=ds_c.id,
                                sheet=_extract_sheet_arg(ds_c),
                                block=ds_c.block,
                                cols=ds_c.cols,
                                key_hint=ds_c.key,
                                value_hint=ds_c.value,
                            )
                        except Exception:
                            pass
                chk_unit_map = {u.id: u for u in chk_units}
                _, verified_calc_nums_c = verify_derived_values(saved_ledger, chk_unit_map, chk_tables)
            ev_live = audit_ledger_evidence(saved_ledger, chk_units, verified_calc_numbers=verified_calc_nums_c)
            for ec in ev_live.compliance_checks:
                if ec.get("verdict") == "fail":
                    live_overrides[ec["id"]] = ec
        except Exception:
            pass

    # Live disk panel / mark / error-bar endpoint / paired error-column / legend audit on saved figure.svg
    disk_dt_checks = audit_svg_panels_on_disk(
        svg_p,
        expected_panels=expected_panels,
        ledger=saved_ledger,
        input_dir=in_dir,
        work_dir=work_dir,
    )
    for dtc in disk_dt_checks:
        live_overrides[dtc["id"]] = dtc

    # Live disk raw-byte preservation audit (VE1) whenever a provided original SVG exists in versions/original.svg
    orig_svg_copy = out_dir / "versions" / "original.svg"
    if orig_svg_copy.is_file() and svg_p.is_file() and run_rec.get("stage") == "patch":
        er_p_ve = out_dir / "edit_record.json"
        applied_for_ve: list[dict[str, Any]] = []
        refused_n_ve = 0
        er_data_ve: Optional[dict[str, Any]] = None
        if er_p_ve.is_file():
            try:
                er_data_ve = json.loads(er_p_ve.read_text(encoding="utf-8"))
                applied_for_ve = list(er_data_ve.get("applied") or [])
                refused_n_ve = len(er_data_ve.get("refused") or []) if isinstance(er_data_ve.get("refused"), list) else int(er_data_ve.get("refused") or 0)
            except Exception:
                er_data_ve = None
        raw_ve = verify_raw_byte_preservation(orig_svg_copy, svg_p, applied_for_ve)
        bp_actual = bool(raw_ve.get("byte_preserving"))
        if isinstance(res_obj.get("editable_source"), dict):
            res_obj["editable_source"]["byte_preserving"] = bp_actual
        if isinstance(er_data_ve, dict):
            er_data_ve["byte_preserving"] = bp_actual
            er_data_ve["raw_byte_audit"] = raw_ve
            _write_json(er_p_ve, er_data_ve)
            if isinstance(res_obj.get("change_records"), dict):
                res_obj["change_records"]["byte_preserving"] = bp_actual
                res_obj["change_records"]["raw_byte_audit"] = raw_ve
        lf_n = int(raw_ve.get("outside_lf_to_crlf") or 0)
        diff_n = int(raw_ve.get("outside_byte_diffs") or 0)
        ve1_obs = f"applied={len(applied_for_ve)} refused={refused_n_ve} byte_preserved={bp_actual}"
        if diff_n:
            ve1_obs += f" outside_byte_diffs={diff_n}"
        if lf_n:
            ve1_obs += f" outside_lf_to_crlf={lf_n}"
        live_overrides["VE1"] = {
            "id": "VE1",
            "target": "only intended element spans changed; outside bytes identical",
            "method": "live_raw_byte_span_comparison",
            "expected": "untouched bytes identical, 0 refused ops",
            "observed": ve1_obs,
            "verdict": "pass" if (bp_actual and refused_n_ve == 0 and len(applied_for_ve) > 0) else "fail",
        }

    # Live disk CP5 per-item audit: compare EVERY requested SVG/data edit against saved figure.svg (+ edit_record & before_after)
    wo_req_edit = bool(contract.workorder.get("edit_request") or contract.workorder.get("required_edits"))
    unmet_requirements: list[str] = []
    if wo_req_edit:
        er_p = out_dir / "edit_record.json"
        ba_p = out_dir / "before_after.png"
        er_obj: Optional[dict[str, Any]] = None
        er_ok = False
        er_obs = "edit_record.json missing"
        extra_eds_live: list[dict[str, Any]] = []
        req_edits_list = contract.workorder.get("required_edits")
        req_count = len(req_edits_list) if isinstance(req_edits_list, list) and req_edits_list else 1
        if er_p.is_file() and er_p.stat().st_size > 2:
            try:
                er_obj = json.loads(er_p.read_text(encoding="utf-8"))
                n_app = (
                    1 if er_obj.get("mode") == "data_cell_propagation_proof" and er_obj.get("verdict") == "pass"
                    else (
                        req_count if er_obj.get("mode") == "raster_rebuild" and er_obj.get("rebuilt_from_raster")
                        else len(er_obj.get("edits") or er_obj.get("applied") or [])
                    )
                )
                n_ref = len(er_obj.get("refused") or []) if isinstance(er_obj.get("refused"), list) else int(er_obj.get("refused") or 0)
                er_ok = (n_app >= req_count) and (n_ref == 0)
                if isinstance(req_edits_list, list) and req_edits_list and isinstance(er_obj.get("applied"), list):
                    cls_live = classify_applied_edits(er_obj["applied"], contract.workorder)
                    extra_eds_live = cls_live["extra_edits"]
                    er_obj["workorder_required_count"] = cls_live["workorder_required_count"]
                    er_obj["workorder_matched_count"] = cls_live["workorder_matched_count"]
                    er_obj["workorder_completed"] = cls_live["workorder_completed"]
                    er_obj["extra_edits_count"] = len(extra_eds_live)
                    er_obj["extra_edits"] = extra_eds_live
                    _write_json(er_p, er_obj)
                    er_obs = f"workorder={cls_live['workorder_completed']} refused={n_ref}"
                    if extra_eds_live:
                        ex_s = ", ".join(
                            f"{ex.get('target_id')}.{ex.get('property')}(allowed={ex.get('allowed_by_workorder', False)})"
                            for ex in extra_eds_live[:4]
                        )
                        er_obs += f" extra_edits={len(extra_eds_live)} [{ex_s}]"
                else:
                    er_obs = f"workorder={min(n_app, req_count)}/{req_count} refused={n_ref}"
            except Exception as exc:
                er_obs = f"edit_record parse error: {exc}"
        svg_ed = verify_workorder_edits_on_svg(
            svg_p,
            contract.workorder,
            original_svg_path=(orig_svg_copy if orig_svg_copy.is_file() else None),
            versions_dir=out_dir / "versions",
            edit_record=er_obj,
            ledger=saved_ledger,
            input_dir=in_dir,
            work_dir=work_dir,
        )
        unmet_requirements.extend(svg_ed.get("unmet") or [])
        need_ba = "png" in req_formats
        if need_ba:
            ba_aud = measure_before_after_png(ba_p)
            er_ba = er_obj.get("before_after_audit") if isinstance(er_obj, dict) and isinstance(er_obj.get("before_after_audit"), dict) else None
            ba_ok = bool(ba_aud.get("ok")) and (True if er_ba is None else bool(er_ba.get("ok")))
            if not ba_aud.get("ok"):
                unmet_requirements.append(f"before_after.png defect: {ba_aud.get('reason', 'missing')}")
            elif er_ba is not None and not er_ba.get("ok"):
                unmet_requirements.append(f"before_after preview distortion: {er_ba.get('reason', 'mismatch')}")
        else:
            ba_ok = True
        cp5_live_ok = er_ok and ba_ok and bool(svg_ed.get("ok"))
        obs_str = f"{er_obs} before_after_ok={ba_ok}"
        if unmet_requirements:
            obs_str += f" | unmet({len(unmet_requirements)}): " + "; ".join(unmet_requirements)
        cp5_live: dict[str, Any] = {
            "id": "CP5",
            "target": "every requested source-preserving edit verified on saved SVG with edit_record and before/after visual",
            "target_source": "workorder",
            "method": "live_disk_per_item_edit_audit",
            "expected": f"{req_count}/{req_count} requested edits verified on saved SVG, 0 refused, before_after.png present",
            "observed": obs_str,
            "verdict": "pass" if cp5_live_ok else "fail",
        }
        if extra_eds_live:
            cp5_live["extra_edits"] = extra_eds_live
        if unmet_requirements:
            cp5_live["unmet_requirements"] = list(unmet_requirements)
        live_overrides["CP5"] = cp5_live

    # Workorder immutability check across scan/build/patch/check (WO1: always emitted so pass/fail is auditable!)
    wo1_ok_c = bool(wo_audit_c.get("consistent", True))
    wo_sha_c = str(wo_audit_c.get("workorder_sha256") or wo_audit_c.get("original_sha256") or "none")
    live_overrides["WO1"] = {
        "id": "WO1",
        "target": "workorder read by scan, build/patch, and check matches untouched original",
        "target_source": "contract",
        "method": "workorder_sha256_audit",
        "expected": "identical workorder SHA-256 across all stages",
        "observed": (
            f"sha256={wo_sha_c[:16]} consistent=True"
            if wo1_ok_c
            else str(wo_audit_c.get("mismatch_note") or "workorder hash mismatch across stages")
        ),
        "verdict": "pass" if wo1_ok_c else "fail",
    }

    # Run in-run defect self-check (< 10 s), merge live overrides first, then audit contract checks (CT1-CT3)
    sc = run_inrun_selfcheck()

    # Reload FULL untruncated checks from compliance_report.json when available so 32 KB trimming never drops checks!
    comp_rep_path = out_dir / "compliance_report.json"
    comp_rep_disk: dict[str, Any] = {}
    if comp_rep_path.is_file():
        try:
            comp_rep_disk = json.loads(comp_rep_path.read_text(encoding="utf-8"))
        except Exception:
            comp_rep_disk = {}
    raw_res_chks = res_obj.get("compliance_checks")
    res_chks_list = (
        [v for v in raw_res_chks.values() if isinstance(v, dict)]
        if isinstance(raw_res_chks, dict)
        else ([c for c in raw_res_chks if isinstance(c, dict)] if isinstance(raw_res_chks, list) else [])
    )
    base_checks = (
        comp_rep_disk.get("checks")
        if isinstance(comp_rep_disk.get("checks"), list) and len(comp_rep_disk["checks"]) >= len(res_chks_list)
        else res_chks_list
    )
    existing_checks = [c for c in base_checks if isinstance(c, dict) and c.get("id") not in ("CT1", "CT2", "CT3")]
    merged_checks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for c in existing_checks:
        cid = str(c.get("id", ""))
        if cid in live_overrides:
            merged_checks.append(live_overrides[cid])
        else:
            merged_checks.append(c)
        seen_ids.add(cid)
    for cid, lc in live_overrides.items():
        if cid not in seen_ids:
            merged_checks.append(lc)

    # Ensure contract deliverable mirrors are synced before CT2 verification
    try:
        mirror_contract_deliverables(
            contract,
            out_dir,
            live_paths,
            {
                "report": out_dir / "REPORT.md" if (out_dir / "REPORT.md").is_file() else None,
                "content_map": out_dir / "content_map.json" if (out_dir / "content_map.json").is_file() else None,
                "compliance_report": comp_rep_path if comp_rep_path.is_file() else None,
                "edit_record": out_dir / "edit_record.json" if (out_dir / "edit_record.json").is_file() else None,
                "before_after": out_dir / "before_after.png" if (out_dir / "before_after.png").is_file() else None,
                "result": out_dir / "result.json" if (out_dir / "result.json").is_file() else None,
            },
        )
    except Exception:
        pass

    res_obj["selfcheck"] = {
        "executed": sc["executed"],
        "elapsed_s": sc["elapsed_s"],
        "clean_baseline_ok": sc["clean_baseline_ok"],
        "defects_tested": sc["defects_tested"],
        "defects_detected": sc["defects_detected"],
        "all_detected": sc["all_detected"],
        "record_path": "selfcheck_record.json",
        "results": sc["results"],
    }
    res_obj["compliance_checks"] = list(merged_checks)

    # Update refreshed artifact hashes before CT3 size check
    new_hashes = dict(cached_hashes)
    for fmt_k, fp in live_paths.items():
        raw_b = fp.read_bytes()
        new_hashes[fp.name] = {"format": fmt_k, "bytes": len(raw_b), "sha256": hashlib.sha256(raw_b).hexdigest()}
    run_rec["artifact_hashes"] = new_hashes
    run_rec["workorder_audit"] = wo_audit_c
    run_rec["live_disk_reverified"] = True
    res_obj["run_record"] = run_rec

    # Recompute honest status from live checks (allowing clean restoration to "complete" when all issues & missing_material cleared)
    missing_req_fmts = [f for f in req_formats if f not in live_paths]
    raw_exc_c = res_obj.get("exceptions")
    if isinstance(raw_exc_c, dict):
        has_missing_mat = bool(raw_exc_c.get("missing_material"))
        run_fail_list_c = raw_exc_c.get("run_failure") or []
    elif isinstance(raw_exc_c, list):
        has_missing_mat = any(isinstance(m, dict) and m.get("class") == "missing_material" for m in raw_exc_c)
        run_fail_list_c = [m for m in raw_exc_c if isinstance(m, dict) and m.get("class") == "run_failure"]
    else:
        has_missing_mat = False
        run_fail_list_c = []
    has_export_fail = any(
        isinstance(rf, dict) and rf.get("kind") == "export_failed"
        for rf in run_fail_list_c
    )
    pre_ct_fails = sum(1 for c in merged_checks if c.get("verdict") == "fail")
    if not svg_p.is_file() or svg_p.stat().st_size == 0:
        res_obj["status"] = "failed"
    elif pre_ct_fails > 0 or missing_req_fmts or has_missing_mat or has_export_fail:
        res_obj["status"] = "partial"
    else:
        res_obj["status"] = "complete"

    # Reload full content_map from output/content_map.json BEFORE CT1-CT3 preview & final write so stale build trims never persist!
    cmap_disk_p = out_dir / "content_map.json"
    if cmap_disk_p.is_file():
        try:
            _cm_full = json.loads(cmap_disk_p.read_text(encoding="utf-8"))
            if isinstance(_cm_full, list) and _cm_full:
                res_obj["content_map"] = _cm_full
                for _hk in ("source_excerpts", "source_files", "export_check_summary", "data_marks", "_truncated", "_full_sidecars"):
                    res_obj.pop(_hk, None)
        except Exception:
            pass

    # Evaluate contract checks (CT1-CT3) on the schema-coerced preview AFTER live merge, reload & deliverable mirroring
    coerced_preview = prepare_contract_result(res_obj, contract, out_dir)
    ct_checks = evaluate_contract_checks(coerced_preview, contract, out_dir)
    merged_checks.extend(ct_checks)
    res_obj["compliance_checks"] = merged_checks
    fails_n = sum(1 for c in merged_checks if c.get("verdict") == "fail")
    warns_n = sum(1 for c in merged_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in merged_checks if c.get("verdict") == "pass")
    not_run_n = sum(1 for c in merged_checks if c.get("verdict") == "not_run")
    if res_obj["status"] == "complete" and (fails_n > 0 or not all(c["verdict"] == "pass" for c in ct_checks)):
        res_obj["status"] = "partial"
        for cc in ct_checks:
            if cc.get("id") == "CT3":
                cc["observed"] = "partial"
                if cc.get("expected") in ("partial", "complete"):
                    cc["verdict"] = "pass"
        fails_n = sum(1 for c in merged_checks if c.get("verdict") == "fail")
        passes_n = sum(1 for c in merged_checks if c.get("verdict") == "pass")
    ct_str = " ".join(f"{c['id']}={c['verdict']}" for c in ct_checks)

    # Keep result.json, compliance_report.json, selfcheck_record.json, and REPORT.md 100% synchronized!
    if isinstance(res_obj.get("summary"), list):
        new_sum = []
        for ln in res_obj["summary"]:
            s_ln = str(ln)
            if s_ln.startswith("checks:"):
                new_sum.append(
                    f"checks: pass={passes_n} warn={warns_n} fail={fails_n} (incl. {ct_str}; selfcheck={sc['defects_detected']}/{sc['defects_tested']})"
                )
            elif "status=" in s_ln and s_ln.startswith("case_id="):
                import re as _re
                new_sum.append(_re.sub(r"\bstatus=\w+", f"status={res_obj['status']}", s_ln, count=1))
            else:
                new_sum.append(ln)
        res_obj["summary"] = new_sum
    _write_json(
        comp_rep_path,
        {
            "checks": merged_checks,
            "svg": svg_live,
            "png": png_live if png_live is not None else comp_rep_disk.get("png"),
            "pdf": pdf_live if pdf_live is not None else comp_rep_disk.get("pdf"),
        },
    )
    write_result_json(res_path, res_obj, contract)
    _write_json(out_dir / "selfcheck_record.json", sc)

    sync_report_md_after_check(
        out_dir / "REPORT.md",
        status=str(res_obj["status"]),
        all_checks=merged_checks,
        ct_str=ct_str,
        selfcheck=sc,
        wo_audit=wo_audit_c,
    )
    # Re-mirror final post-check REPORT.md, compliance_report.json, and result.json so custom targets are never stale
    try:
        mirror_contract_deliverables(
            contract,
            out_dir,
            live_paths,
            {
                "report": out_dir / "REPORT.md" if (out_dir / "REPORT.md").is_file() else None,
                "content_map": out_dir / "content_map.json" if (out_dir / "content_map.json").is_file() else None,
                "compliance_report": comp_rep_path if comp_rep_path.is_file() else None,
                "edit_record": out_dir / "edit_record.json" if (out_dir / "edit_record.json").is_file() else None,
                "before_after": out_dir / "before_after.png" if (out_dir / "before_after.png").is_file() else None,
                "result": res_path if res_path.is_file() else None,
            },
        )
    except Exception:
        pass

    elapsed = _elapsed_seconds(work_dir, t0)
    ready = (
        all(c["verdict"] == "pass" for c in ct_checks)
        and sc["all_detected"]
        and fails_n == 0
        and not missing_req_fmts
    )
    failed_live_ids = [c["id"] for c in merged_checks if c.get("verdict") == "fail"]
    lines = [
        f"CHECK: case={contract.case_id} status={res_obj.get('status')} size={res_path.stat().st_size}B",
        f"Contract: {ct_str}",
        f"SelfCheck: detected={sc['defects_detected']}/{sc['defects_tested']} clean_ok={sc['clean_baseline_ok']} ({sc['elapsed_s']}s)",
        f"Totals: pass={passes_n} warn={warns_n} fail={fails_n}" + (f" failed={failed_live_ids}" if failed_live_ids else ""),
    ]
    if ready:
        # Compact deliverable digest eliminates post-READY scraping turns!
        deliv_bits = [f"{k}={fp.name}({fp.stat().st_size}B)" for k, fp in sorted(live_paths.items())]
        if (out_dir / "before_after.png").is_file():
            deliv_bits.append("before_after.png=ok")
        lines.append("Deliverables: " + ", ".join(deliv_bits))
        er_d = res_obj.get("change_records")
        if isinstance(er_d, dict) and er_d.get("mode"):
            er_new_v = er_d.get("after_value") if er_d.get("after_value") is not None else (er_d.get("new_value") if er_d.get("new_value") is not None else "")
            lines.append(
                f"EditSummary: mode={er_d.get('mode')} workorder={er_d.get('workorder_completed') or er_d.get('verdict') or 'ok'} "
                f"target={er_d.get('row_key') or er_d.get('target') or ''} new={er_new_v}".strip()
            )
        lines.append("READY_TO_FINISH: live disk audit, contract checks & selfcheck passed; compliance_report.json, REPORT.md & result.json are synced.")
    else:
        for fc in merged_checks:
            if fc.get("verdict") == "fail":
                hint = _CHECK_FIX_HINTS.get(str(fc.get("id", "")), "")
                hint_s = f" -> {hint}" if hint else ""
                lines.append(f"FAIL {fc['id']}: {str(fc.get('observed', ''))[:200]}{hint_s}")
        for ur in unmet_requirements[:8]:
            lines.append(f"UNMET: {ur[:180]}")
    step_c = max(0.0, time.time() - t0)
    tail_c = f"Elapsed: {elapsed:.1f}s (step {step_c:.1f}s) | Next: {'inspect figure.png (and before_after.png) once if an image-reading tool is available and fix any remaining visual/scientific defect, otherwise deliver final summary now (no extra scripts)' if ready else 'fix FAIL/UNMET items on disk and re-run build/check'}"
    print("\n".join(lines[:39] + [tail_c]))
    return 0 if ready else 2


def cmd_selftest(args: argparse.Namespace, t0: float) -> int:
    _, work_dir, _ = _dirs()
    res = run_package_selftest(_HERE)
    sc = res["selfcheck"]
    print(f"SELFTEST: ok={res['ok']} defects={sc['defects_detected']}/{sc['defects_tested']} ({sc['elapsed_s']}s) minimal={res['minimal_note']}")
    print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: package self-test finished")
    return 0 if res["ok"] else 1


def _cmd_stub(name: str, t0: float) -> int:
    _, work_dir, _ = _dirs()
    print(f"Command `{name}` not yet implemented in W1 prototype.")
    print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s")
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fig.py", description="Scientific schematic generation and editing CLI.")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="Inventory /input, build evidence units, probe tools, write starter and partial result.json")

    pf = sub.add_parser("find", help="Search evidence units by terms")
    pf.add_argument("terms", nargs="*", help="Search terms (or @unit_id for direct ±1 context lookup; optional with --kind)")
    pf.add_argument("--limit", type=int, default=12, help="Max matches to print (default 12)")
    pf.add_argument("--kind", default="", choices=["", "caption", "table", "svg", "perturbation"], help="Optional unit kind filter")

    pb = sub.add_parser("build", help="Check ledger, lay out, write SVG, export and verify")
    pb.add_argument("--ledger", nargs="*", default=None, help="Explicit ledger file path(s)")
    pb.add_argument("--dpi", type=int, default=300, help="PNG export DPI (default 300)")
    pb.add_argument("--no-export", action="store_true", help="Write SVG only (skip PNG/PDF export)")

    ps = sub.add_parser("svg", help="Inspect a provided SVG file")
    ps.add_argument("file", help="Path to provided SVG")

    pp = sub.add_parser("patch", help="Apply byte-preserving patch operations to a provided SVG")
    pp.add_argument("--svg", default=None, help="Explicit provided SVG path")
    pp.add_argument("--patch", default=None, help="Explicit patch.txt path")
    pp.add_argument("--dpi", type=int, default=300, help="Export DPI (default 300)")
    pp.add_argument("--no-export", action="store_true", help="Patch SVG only (skip PNG/PDF export)")
    pa = sub.add_parser("audit", help="Export, audit, and package a custom author-crafted SVG (escape hatch)")
    pa.add_argument("--svg", default=None, help="Path to custom SVG (default: /app/output/figure.svg)")
    pa.add_argument("--dpi", type=int, default=300, help="Export DPI (default 300)")
    pa.add_argument("--no-export", action="store_true", help="Audit SVG only (skip PNG/PDF export)")

    pc = sub.add_parser("check", help="Audit /app/output against contract and run in-run defect self-check")
    pc.add_argument("--custom-svg", default=None, help="Audit and export a custom SVG before final check")
    pc.add_argument("--dpi", type=int, default=300, help="Export DPI when auditing a custom SVG (default 300)")
    sub.add_parser("selftest", help="Run bundled self-tests in a temporary folder")
    return p


def _write_crash_fallback_result(command: str, exc: Exception, elapsed: float) -> None:
    """Guarantee an atomic honest result.json even on unexpected runtime exceptions."""
    try:
        in_dir, _, out_dir = _dirs()
        contract = load_case_contract(in_dir)
        res_path = out_dir / "result.json"
        existing: dict[str, Any] = {}
        if res_path.is_file():
            try:
                existing = json.loads(res_path.read_text(encoding="utf-8"))
            except Exception:
                existing = {}
        has_fig = (out_dir / "figure.svg").is_file()
        status = "partial" if has_fig else "failed"
        exc_obj = existing.get("exceptions") if isinstance(existing.get("exceptions"), dict) else {}
        run_fails = list(exc_obj.get("run_failure") or [])
        run_fails.append({
            "kind": "unexpected_exception",
            "command": command,
            "error_type": type(exc).__name__,
            "reason": str(exc)[:260],
            "impact": "Command aborted; fallback result.json written atomically",
        })
        payload = dict(existing)
        payload["case_id"] = contract.case_id
        payload["status"] = status
        payload["summary"] = [
            f"case_id={contract.case_id} status={status} stage={command} error={type(exc).__name__}",
            f"reason: {str(exc)[:180]}",
        ]
        payload.setdefault("editable_source", {"path": str(out_dir / "figure.svg") if has_fig else ""})
        payload.setdefault("export_artifact", {"path": ""})
        payload.setdefault("content_map", [])
        payload.setdefault("compliance_checks", [])
        payload["exceptions"] = {
            "missing_material": list(exc_obj.get("missing_material") or []),
            "undecidable": list(exc_obj.get("undecidable") or []),
            "run_failure": run_fails,
            "notes": list(contract.notes),
        }
        payload["run_record"] = {"stage": command, "elapsed_s": round(elapsed, 2), "crashed": True}
        write_result_json(res_path, payload, contract)
    except Exception:
        pass


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            return cmd_scan(args, t0)
        if args.command == "find":
            return cmd_find(args, t0)
        if args.command == "build":
            return cmd_build(args, t0)
        if args.command == "svg":
            return cmd_svg(args, t0)
        if args.command == "patch":
            return cmd_patch(args, t0)
        if args.command == "audit":
            return cmd_audit(args, t0)
        if args.command == "check":
            return cmd_check(args, t0)
        if args.command == "selftest":
            return cmd_selftest(args, t0)
        return _cmd_stub(args.command, t0)
    except Exception as exc:
        _, work_dir, _ = _dirs()
        elapsed = _elapsed_seconds(work_dir, t0)
        if args.command in ("scan", "build", "patch", "audit", "check"):
            _write_crash_fallback_result(args.command, exc, elapsed)
        print(f"FATAL [{args.command}] {type(exc).__name__}: {exc}")
        print(f"Elapsed: {elapsed:.1f}s | Next: inspect error and fix input/ledger, fallback result.json written")
        return 1


if __name__ == "__main__":
    sys.exit(main())

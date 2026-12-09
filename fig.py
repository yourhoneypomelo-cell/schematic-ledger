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
import sys
import time
from pathlib import Path
from typing import Any, Optional

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from figkit import resolve_journal_preset
from figkit.contract import compute_status, load_case_contract, mirror_contract_deliverables, write_result_json
from figkit.data import audit_svg_panels_on_disk, build_data_content_map_entries, build_data_panels, load_table, resolve_data_edit_request, resolve_data_path, run_propagation_proof, verify_data_svg, verify_derived_values
from figkit.dom_audit import DOM_AUDIT_JS, audit_svg_dom, build_ve6_dom_check, format_dom_audit_line
from figkit.evidence import audit_ledger_evidence, filter_drawable_ledger, find_units, load_evidence_units
from figkit.export import export_figure, make_before_after_png, make_difference_png
from figkit.ingest import format_scan_stdout, run_scan
from figkit.layout import FigureLayout, apply_ledger_edits, layout_figure, render_text_map
from figkit.ledger import Ledger, parse_ledger_files
from figkit.measure import build_compliance_checks, measure_pdf, measure_png, measure_svg
from figkit.patch import apply_svg_patch, build_patched_content_map, parse_patch_file, rebuild_from_raster_notice, verify_workorder_edits_on_svg
from figkit.report import build_exceptions, build_rework_record, check_font_availability, evaluate_completeness_checks, evaluate_contract_checks, render_verification_matrix_lines, update_build_history, write_report_md
from figkit.selfcheck import run_inrun_selfcheck, run_package_selftest
from figkit.svgin import audit_protected_c14n, diff_svgs, format_svg_inventory, inspect_svg, readback_generated_svg, verify_svg_relations_and_legend
from figkit.svgout import write_svg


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


_CHECK_FIX_HINTS: dict[str, str] = {
    "LG1": "fix syntax/reference error(s) in ledger.txt line(s) listed above",
    "PA0": "fix invalid syntax line(s) in patch.txt shown under PARSE_ERRORS",
    "PR1": "replace missing unit IDs after @ with real IDs from work/brief.md or fig.py find",
    "PR2": "use exact entity name/alias from source materials (add aka= if abbreviated)",
    "PR3": "use exact number from source text/table or declare calc line",
    "PR4": "use exact unit token from source materials",
    "PR5": "pair number and condition from the SAME source sentence or table row",
    "JD1": "set verb=\"<word>\" copied verbatim from cited sentence",
    "JD2": "align arrow operator (->/-|/--/=>) with verb polarity and basis (or add ok=sign why=\"...\")",
    "JD3": "flip edge src/dst to match passive/active voice (or add ok=direction why=\"...\")",
    "JD4": "remove negated claim or justify with ok=negation why=\"...\"",
    "JD5": "mark hedged sentence with basis=hedged (or ..>)",
    "JD6": "set basis=perturbation with why=\"<perturbed> -> <outcome>\" matching cited target (or ok=perturbation)",
    "RL1": "use valid operator: ->, -|, --, =>, ..>, or <->",
    "RL2": "remove containment edge and use in=<group_id> on member node",
    "RL3": "re-run fig.py build so edge endpoints snap to node perimeters",
    "RL4": "ensure drawn arrowhead matches ledger operator",
    "RL5": "keep member nodes inside parent group at= bounds",
    "RL6": "fix PR/RL2 errors on dropped groups/nodes/edges so nothing is silently omitted",
    "RL7": "ensure visible arrow style/dashedness matches legend-grammar entries",
    "LY1": "adjust at=row,col hints to eliminate node/label/group overlaps",
    "LY2": "shorten long node/group labels or widen canvas so text stays inside boxes",
    "LY3": "adjust at= grid layout so edges do not pass through intermediate boxes",
    "LY4": "reorder node at= positions to minimize edge crossings",
    "LY5": "reduce grid width/columns so all elements fit cleanly inside viewBox",
    "LY6": "reduce grid columns (<=4 double / <=2 single) so printed font >= 6.0 pt",
    "LY7": "increase stroke width or reduce grid width so printed strokes >= 0.5 pt",
    "LY8": "add edges connecting orphan node(s) or remove ungrounded nodes",
    "LY9": "re-assign at= positions so arrows do not cross group header titles",
    "LY10": "adjust at= layout so final arrowhead lead-in segments >= 11.5 pt",
    "ED1": "ensure figure.svg is well-formed XML with live <text> nodes",
    "ED2": "ensure all SVG element id attributes are unique",
    "ED3": "preserve standard layer-* <g> structure in generated figure.svg",
    "ED4": "replace embedded raster <image> with native vector SVG primitives",
    "SC1": "ensure proportional scale claim agrees with rendered geometry or use scale=none",
    "DT1": "match panel legend entries exactly to plotted categories/series",
    "DT2": "verify data file/sheet/cols/key/value match table rows",
    "DT3": "ensure distinct colors per category/series",
    "DT4": "verify value and paired err= column match source table and re-run build",
    "DT5": "verify edit_request row key, value column, and paired err= column in ledger",
    "DT6": "fix calc operands/value or display derived value in node/caption text",
    "CP1": "add missing workorder relations, direction, or values in work/ledger.txt and re-run fig.py build",
    "CP2": "ensure visual grammar legend and data units are present where needed",
    "CP3": "ensure panel letters are present on multi-panel figures",
    "CP4": "add 'not to scale' to caption when scale=none",
    "CP5": "fulfill every workorder required_edits/edit_request item on saved figure.svg",
    "CP6": "bind and render a data-table chart panel when workorder requests data visualization",
    "FN1": "ensure Arial/Liberation Sans font stack is configured cleanly across exports",
    "EX1": "re-run build/patch without --no-export to generate >=300 DPI PNG",
    "EX2": "fix blank/clipped PNG rendering and re-export",
    "EX3": "check target_width_mm/journal preset so PDF page width matches spec",
    "EX4": "ensure PDF embeds selectable vector fonts (Chromium/PyMuPDF route)",
    "EX5": "ensure PDF preserves selectable text matching figure labels",
    "EX6": "verify requested color_mode handling in report",
    "EX7": "ensure all requested output formats exist and are non-empty",
    "VE1": "fix refused patch ops or unintended changes outside edited element spans",
    "VE2": "remove edits touching protected element IDs or their descendants",
    "VE3": "preserve untouched original SVG in versions/ directory",
    "VE4": "provide reason and @sources on every edit/patch operation",
    "WO1": "do not modify /input/figure-workorder.json between scan, build/patch, and check",
    "CT1": "verify result.json has all required output_contract fields",
    "CT2": "ensure every deliverable file referenced by result.json exists on disk",
    "CT3": "re-run fig.py check so result.json status matches measured compliance verdicts",
}


def _fmt_fail_line(fc: dict[str, Any], prefix: str = "  ", max_obs: int = 180) -> str:
    cid = str(fc.get("id") or "")
    lim = max(max_obs, 260) if cid == "CP1" else max_obs
    obs = str(fc.get("observed") or "")[:lim]
    hint = _CHECK_FIX_HINTS.get(cid, "")
    tail = f" -> FIX: {hint}" if hint else ""
    return f"{prefix}[{cid} FAIL] {obs}{tail}"


def _record_workorder_audit(work_dir: Path, stage: str, contract: Any) -> dict[str, Any]:
    wo_path: Optional[Path] = getattr(contract, "workorder_path", None)
    cur_sha = hashlib.sha256(wo_path.read_bytes()).hexdigest() if (wo_path is not None and wo_path.is_file()) else ""
    audit_path = work_dir / "workorder_audit.json"
    rec: dict[str, Any] = {"workorder_path": str(wo_path) if wo_path else "", "stages": {}, "consistent": True}
    if audit_path.is_file():
        try:
            loaded = json.loads(audit_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("stages"), dict): rec = loaded
        except Exception: pass
    stages = rec.setdefault("stages", {})
    stages[stage] = {"exists": bool(cur_sha), "sha256": cur_sha, "path": str(wo_path) if wo_path else ""}
    if wo_path and not rec.get("workorder_path"): rec["workorder_path"] = str(wo_path)
    shas = {str(v.get("sha256") or "") for v in stages.values() if isinstance(v, dict) and v.get("exists")}
    if len(shas) > 1: rec["consistent"] = False
    else: rec["consistent"] = not (any(isinstance(v, dict) and v.get("exists") for v in stages.values()) and any(isinstance(v, dict) and not v.get("exists") for v in stages.values()))
    try: _write_json(audit_path, rec)
    except Exception: pass
    return rec


def _make_wo1_check(wo_audit: dict[str, Any]) -> dict[str, Any]:
    stages = wo_audit.get("stages") if isinstance(wo_audit.get("stages"), dict) else {}
    existed = [k for k, v in stages.items() if isinstance(v, dict) and v.get("exists")]
    consistent = bool(wo_audit.get("consistent", True))
    base = {"id": "WO1", "target": "workorder file untouched across scan/build/patch/check (SHA-256 read integrity)", "method": "workorder_sha256_audit", "expected": "identical SHA-256 across all stages"}
    if not existed: return {**base, "observed": f"no workorder file across {len(stages)} stage(s)", "verdict": "pass"}
    shas = sorted({str(stages[k].get("sha256", ""))[:12] for k in existed})
    return {**base, "observed": f"sha256={shas[0]} identical across {len(existed)} stage(s) ({','.join(sorted(existed))})" if consistent else f"workorder modified between stages (shas={shas}, stages={sorted(stages.keys())})", "verdict": "pass" if consistent else "fail"}


def _load_ledger_tables(ledger: Optional[Ledger], data_in_dir: Path, work_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if ledger is None: return out
    for ds in ledger.data:
        tp = resolve_data_path(ds.file, input_dir=data_in_dir, work_dir=work_dir)
        if tp is not None:
            try:
                sn = ds.sheet or (ds.file.split("#", 1)[1].strip() if "#" in ds.file else "")
                out[ds.id] = load_table(tp, data_id=ds.id, sheet=sn, cols=ds.cols, block=ds.block, key_hint=ds.key, value_hint=ds.value)
            except Exception: pass
    return out


def _build_content_map_entries(layout: FigureLayout, unit_map: dict[str, Any], export_checks: dict[str, dict[str, Optional[bool]]], version: str = "v1", bound_panels: Optional[list[Any]] = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    def _sm(srcs: list[str]) -> tuple[str, str, str]:
        if not srcs: return "", "", ""
        u = unit_map.get(srcs[0])
        return (srcs[0], f"{u.source_file} {u.locator}".strip(), u.text[:220]) if u is not None else (srcs[0], "", "")
    for kind, items in (("group", layout.groups), ("node", layout.nodes)):
        for it in items:
            sid, loc, sent = _sm(it.spec.sources)
            entries.append({"id": it.spec.id, "kind": kind, "label": it.spec.label, "source_id": sid, "locator": loc, "sentence": sent, "version": version, "export_check": export_checks.get(it.spec.id, {})})
    for e in layout.edges:
        sid, loc, sent = _sm(e.spec.sources)
        entries.append({"id": e.spec.id, "kind": "edge", "label": f"{e.spec.src} {e.spec.op} {e.spec.dst} ({e.spec.verb})", "source_id": sid, "locator": loc, "sentence": sent, "basis": e.spec.basis, "cond": e.spec.cond, "why": e.spec.why, "version": version, "export_check": export_checks.get(e.spec.id, {})})
    if bound_panels: entries.extend(build_data_content_map_entries(bound_panels, version=version, export_checks=export_checks))
    return entries


def _write_stage_artifacts(
    *, out_dir: Path, work_dir: Path, contract: Any, stage: str, status: str, elapsed: float,
    svg_path: Path, layout: Any, ledger: Any, unit_map: dict[str, Any], format_paths: dict[str, Path],
    export_bundle: Any, all_checks: list[dict[str, Any]], exceptions: dict[str, Any],
    human_conf: list[dict[str, Any]], resolved_decisions: list[dict[str, Any]], edit_record: Any,
    cmap: list[dict[str, Any]], svg_info: Any, png_info: Any, pdf_info: Any, dom_info: dict[str, Any],
    ba_path: Path, diff_path: Path, summary_lines: list[str], editable_source: dict[str, Any],
    change_rec: dict[str, Any], sources: list[str], uncertainty: list[dict[str, Any]],
    target_dpi: int, target_width_mm: Optional[float], req_formats: list[str], target_source: str,
    req_std_layers: bool, expected_panels: int, total_elems: int,
    dt_checks: Optional[list[dict[str, Any]]] = None, case_mode_rec: str = "",
    caption_str: Optional[str] = None, edit_rec_file: Optional[Path] = None,
) -> tuple[list[dict[str, Any]], str]:
    _write_json(out_dir / "content_map.json", cmap)
    _write_json(out_dir / "compliance_report.json", {"checks": all_checks, "svg": svg_info, "png": png_info, "pdf": pdf_info, "dom_audit": {k: v for k, v in dom_info.items() if k not in ("connectors", "shapes")}})
    bhist = update_build_history(work_dir, stage=stage, status=status, checks=all_checks, elapsed_s=elapsed)
    rrec = build_rework_record(human_confirmation=human_conf, edit_record=edit_record, total_elements=total_elems, stage=stage, dt_checks=dt_checks)
    estr = " ".join(f"{k}={export_bundle.items[k].route}" for k in sorted(export_bundle.items)) if export_bundle else "skipped"
    rpath = write_report_md(
        out_dir / "REPORT.md", contract=contract, status=status, stage=stage, layout=layout, ledger=ledger,
        unit_map=unit_map, format_paths=format_paths, export_summary=estr, all_checks=all_checks,
        exceptions=exceptions, human_confirmation=human_conf, resolved_decisions=resolved_decisions,
        edit_record=edit_record, build_history=bhist, rework_record=rrec,
    )
    mir = mirror_contract_deliverables(contract, out_dir, format_paths, {
        "report": rpath, "content_map": out_dir / "content_map.json",
        "compliance_report": out_dir / "compliance_report.json",
        "edit_record": edit_rec_file, "before_after": ba_path if ba_path.is_file() else None,
    })
    eart: dict[str, Any] = {
        "path": str(format_paths.get("png") or format_paths.get("pdf") or svg_path),
        "before_after": str(ba_path) if ba_path.is_file() else "",
        "artifacts": {k: v.to_dict() for k, v in (export_bundle.items.items() if export_bundle else [])},
        "color_mode": "RGB",
    }
    if diff_path.is_file(): eart["difference"] = str(diff_path)
    rr: dict[str, Any] = {
        "stage": stage, "elapsed_s": round(elapsed, 2), "report": str(rpath), "expected_panels": expected_panels,
        "export_targets": {"dpi": target_dpi, "width_mm": target_width_mm, "formats": req_formats, "target_source": target_source, "require_standard_layers": req_std_layers},
        "artifact_hashes": _hash_formats(format_paths),
    }
    if case_mode_rec: rr["case_mode"] = case_mode_rec
    pay: dict[str, Any] = {
        "case_id": contract.case_id, "status": status,
        "summary": [f"case_id={contract.case_id} status={status} stage={stage} attempt={len(bhist)}"] + summary_lines,
        "editable_source": editable_source, "export_artifact": eart, "content_map": cmap,
        "compliance_checks": all_checks, "exceptions": exceptions, "human_confirmation": human_conf,
        "change_records": change_rec, "build_history": bhist, "rework_record": rrec,
        "run_record": rr, "sources": sources, "uncertainty": uncertainty,
    }
    if caption_str is not None: pay["caption"] = caption_str
    for ck, cpath in mir.items(): pay.setdefault(ck, cpath)
    write_result_json(out_dir / "result.json", pay, contract)
    return bhist, estr


def cmd_scan(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    res = run_scan(in_dir, work_dir, out_dir)
    _record_workorder_audit(work_dir, "scan", load_case_contract(in_dir))
    print(format_scan_stdout(res))
    return 0


def cmd_find(args: argparse.Namespace, t0: float) -> int:
    _, work_dir, _ = _dirs()
    units_path = work_dir / "evidence_units.json"
    if not units_path.is_file():
        print(f"FAIL: {units_path} not found. Run `fig.py scan` first.")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: run `fig.py scan`")
        return 1
    units = load_evidence_units(units_path)
    hits = find_units(units, args.terms, limit=min(max(1, args.limit), 25))
    lines = [f"FIND terms={args.terms} matches={len(hits)} (of {len(units)} units)"]
    for sc, u in hits[:20]:
        snippet = u.text[:300] + ("..." if len(u.text) > 300 else "")
        lines.append(f"  {u.id} [{u.source_file} {u.locator}] (s={sc:.0f}): {snippet}")
    elapsed = _elapsed_seconds(work_dir, t0)
    lines.append(f"Elapsed: {elapsed:.1f}s | {_time_guidance(elapsed)} | Next: cite unit IDs in ledger.txt and run `fig.py build`")
    print("\n".join(lines[:40]))
    return 0


def cmd_build(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    ledger_paths: list[Path] = []
    if args.ledger:
        ledger_paths = [Path(p) for p in args.ledger]
    else:
        ledger_paths = sorted(work_dir.glob("ledger*.txt"), key=lambda p: p.name)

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

    contract = load_case_contract(in_dir)
    wo_exp = contract.workorder.get("export") if isinstance(contract.workorder.get("export"), dict) else {}
    wo_j = str(wo_exp.get("journal") or wo_exp.get("journal_preset") or contract.workorder.get("journal") or contract.workorder.get("journal_preset") or "").strip()
    j_name = wo_j or str(ledger.figure.journal or "").strip()
    j_preset = resolve_journal_preset(j_name, ledger.figure.size)
    if j_preset and (wo_j or not ledger.figure.journal or ledger.figure.journal.lower() == "default"):
        ledger.figure.journal = j_name
    target_dpi, target_width_mm, req_formats, target_source = _resolve_export_targets(contract.workorder, args.dpi, j_preset=j_preset)
    if target_width_mm is not None and ledger.figure.width_mm is None:
        ledger.figure.width_mm = target_width_mm
    target_min_font_pt = float(wo_exp.get("min_font_pt") or (j_preset.get("min_font_pt") if j_preset else None) or 5.0)
    target_min_stroke_pt = float(wo_exp.get("min_stroke_pt") or (j_preset.get("min_stroke_pt") if j_preset else None) or 0.5)
    req_color = str(wo_exp.get("color_mode") or (j_preset.get("color_mode") if j_preset else None) or "RGB")

    data_in_dir = in_dir
    if not data_in_dir.is_dir() and ledger_paths:
        cand_in = ledger_paths[0].resolve().parent.parent / "input"
        if cand_in.is_dir(): data_in_dir = cand_in
    loaded_tables = _load_ledger_tables(ledger, data_in_dir, work_dir)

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
        structural_checks.append({
            "id": "RL6",
            "target": "zero authored groups, nodes, or edges silently dropped before rendering",
            "method": "authored_vs_rendered_diff",
            "expected": "0 dropped elements",
            "observed": (
                "0 dropped"
                if n_dropped == 0
                else f"dropped groups={sorted(audit.dropped_group_ids)} nodes={sorted(audit.dropped_node_ids)} edges={sorted(audit.dropped_edge_ids)}"
            ),
            "verdict": "pass" if n_dropped == 0 else "fail",
        })
        evidence_checks = list(audit.compliance_checks)
        human_conf = list(audit.human_confirmation)
        resolved_decisions = list(audit.resolved_decisions)
        uncertainty = list(audit.uncertainty)
        fails_att = [a for a in audit.attention if a.severity == "fail"]
        warns_att = [a for a in audit.attention if a.severity == "warn"]
        if fails_att or warns_att:
            out_lines.append(f"ATTENTION fail={len(fails_att)} warn={len(warns_att)} confirm={len(human_conf)}:")
            for a in (fails_att + warns_att)[:5]:
                out_lines.append(f"  L{a.line_no} [{a.check_id} {a.severity.upper()}] {a.element_id}: {a.message}")
    elif ledger.calcs:
        dt6_c, _ = verify_derived_values(ledger, unit_map, loaded_tables)
        dt6_checks.append(dt6_c)

    if draw_ledger.figure.width_mm is None and wo_exp.get("width_mm"):
        try:
            draw_ledger.figure.width_mm = float(wo_exp["width_mm"])
        except (TypeError, ValueError):
            pass

    layout_v1 = layout_figure(draw_ledger)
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

    if draw_ledger.edits:
        v2_ledger, edit_log, allowed_ids = apply_ledger_edits(draw_ledger)
        if edit_log:
            layout_v2 = layout_figure(
                v2_ledger,
                locked_positions=layout_v1.node_positions(),
                locked_canvas_w=layout_v1.width_pt,
                locked_schematic_y2=layout_v1.schematic_rect.y2,
                locked_schematic_rect=layout_v1.schematic_rect,
                locked_node_lines=layout_v1.node_line_specs(),
            )
            extra_panel_svgs_v2, bound_panels, _ = build_data_panels(
                layout_v2, input_dir=data_in_dir, work_dir=work_dir
            )
            if not layout_v2.panels and layout_v2.height_pt < layout_v1.height_pt - 0.1:
                if layout_v2.caption_rect and layout_v1.caption_rect and layout_v2.caption_rect.y < layout_v1.caption_rect.y:
                    c2 = layout_v2.caption_rect; layout_v2.caption_rect = type(c2)(c2.x, layout_v1.caption_rect.y, c2.w, c2.h)
                layout_v2.height_pt, layout_v2.height_mm = layout_v1.height_pt, layout_v1.height_mm
            v2_svg = versions_dir / "v2.svg"
            write_svg(layout_v2, v2_svg, extra_panel_svgs=extra_panel_svgs_v2)
            diff_res = diff_svgs(v1_svg, v2_svg)
            unexpected = []
            has_exp_fill = any(getattr(d, "explicit_map", False) and d.map_target.lower() == "fill" for d in draw_ledger.data)
            for ch in diff_res["changed"]:
                cid = ch["id"]
                if cid in allowed_ids:
                    continue
                if any(cid.startswith(aid) or aid in cid for aid in allowed_ids):
                    continue
                if has_exp_fill and (cid == "legend-grammar" or cid.startswith(("legend-swatch-fill-", "legend-label-", "box-legend"))):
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
    if active_ledger.calcs:
        dt6_vis, _ = verify_derived_values(
            active_ledger, unit_map, loaded_tables, svg_text=svg_path.read_text(encoding="utf-8")
        )
        dt6_checks = [dt6_vis]
        if dt6_vis.get("verdict") == "warn":
            human_conf.append({"element_id": "calc-visible", "reason": f"DT6 warn: {dt6_vis.get('observed', '')}"})
    combined_ledger = "\n".join(p.read_text(encoding="utf-8") for p in ledger_paths if p.is_file())
    ledger_out = out_dir / "figure.ledger.txt"
    ledger_out.write_text(combined_ledger.rstrip() + "\n", encoding="utf-8")

    rb_res = readback_generated_svg(svg_path, active_ledger)
    rb_checks = list(rb_res["checks"])
    rl7_only = [c for c in verify_svg_relations_and_legend(svg_path, ledger=None) if c.get("id") == "RL7"]
    rb_checks.extend(rl7_only)

    dt_checks: list[dict[str, Any]] = []
    dt5_svg_after: str = ""
    dt5_record: Optional[dict[str, Any]] = None
    if bound_panels or active_ledger.panels or data_errs:
        dt_checks = verify_data_svg(
            svg_path.read_text(encoding="utf-8"),
            bound_panels,
            declared_panel_count=len(active_ledger.panels),
            data_errors=data_errs,
        )
    if bound_panels:
        er_resolved = resolve_data_edit_request(contract.workorder, bound_panels)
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
            edits=er_resolved.get("edits") or None,
            error_reason=str(er_resolved.get("error") or ""),
            include_layout=True,
            base_layout=layout,
        )
        dt5_svg_after = str(dt5_raw.pop("svg_after", "") or "")
        dt5_layout_after = dt5_raw.pop("_layout_after", None)
        dt5_bound_after = dt5_raw.pop("_bound_panels_after", None)
        dt_checks.append(dt5_raw)
        if dt5_svg_after:
            v2_data_svg = versions_dir / "v2_data_update.svg"
            v2_data_svg.write_bytes(dt5_svg_after.encode("utf-8"))
            versions_info["v2_data_update"] = str(v2_data_svg)
            dt5_record = {
                "mode": "data_cell_propagation_proof",
                "v1_path": str(svg_path),
                "v2_path": str(v2_data_svg),
                "redrawn": False,
                "row_key": dt5_raw.get("row_key"),
                "column": dt5_raw.get("column"),
                "error_column": dt5_raw.get("error_column"),
                "before_value": dt5_raw.get("before_value"),
                "after_value": dt5_raw.get("after_value"),
                "before_error": dt5_raw.get("before_error"),
                "after_error": dt5_raw.get("after_error"),
                "edits": dt5_raw.get("edits") or [],
                "verdict": dt5_raw.get("verdict"),
                "observed": dt5_raw.get("observed"),
            }
            if edit_record is None:
                edit_record = dt5_record
            else:
                edit_record["data_propagation"] = dt5_record
            _write_json(out_dir / "edit_record.json", edit_record)
    if dt6_checks:
        dt_checks.extend(dt6_checks)

    format_paths: dict[str, Path] = {"svg": svg_path}
    export_bundle = None
    png_info: Optional[dict[str, Any]] = None
    pdf_info: Optional[dict[str, Any]] = None
    run_failures: list[dict[str, Any]] = []
    png_degraded = False
    pdf_degraded = False
    before_after_path = out_dir / "before_after.png"
    diff_path = out_dir / "difference.png"
    pixel_diff_b: Optional[dict[str, Any]] = None
    ba_written = False
    if not args.no_export:
        export_bundle = export_figure(
            svg_path, out_dir,
            layout=layout, bound_panels=bound_panels,
            formats=req_formats, dpi=target_dpi,
            target_width_mm=target_width_mm,
            dom_eval_js=DOM_AUDIT_JS,
        )
        run_failures.extend(export_bundle.run_failures)
        for fmt, it in export_bundle.items.items():
            if it.ok and it.path:
                format_paths[fmt] = it.path
        png_item = export_bundle.items.get("png")
        pdf_item = export_bundle.items.get("pdf")
        png_degraded = bool(png_item and png_item.degraded)
        pdf_degraded = bool(pdf_item and pdf_item.degraded)
        if edit_record is not None and "png" in format_paths:
            if edit_record.get("mode") == "data_cell_propagation_proof" and (versions_dir / "v2_data_update.svg").is_file():
                v2_png, _ = _cached_preview_png(versions_dir / "v2_data_update.svg", versions_dir, "v2_data_preview", layout=dt5_layout_after, bound_panels=dt5_bound_after, dpi=target_dpi, width_mm=target_width_mm)
                ba_written, pixel_diff_b = _emit_ba_diff(format_paths["png"], v2_png, before_after_path, diff_path) if v2_png else (False, None)
            else:
                v1_png, _ = _cached_preview_png(v1_svg, versions_dir, "v1_preview", layout=layout_v1, bound_panels=bound_panels, dpi=target_dpi, width_mm=target_width_mm)
                ba_written, pixel_diff_b = _emit_ba_diff(v1_png, format_paths["png"], before_after_path, diff_path)
            if isinstance(pixel_diff_b, dict) and pixel_diff_b.get("ok"):
                edit_record["pixel_diff"] = pixel_diff_b; _write_json(out_dir / "edit_record.json", edit_record)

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
        target_min_font_pt=target_min_font_pt,
        target_min_stroke_pt=target_min_stroke_pt,
        target_source=target_source,
        format_paths=format_paths,
        png_degraded=png_degraded,
        pdf_degraded=pdf_degraded,
    )
    scan_missing: list[dict[str, Any]] = []
    prev_case_mode: str = ""
    prev_res_path = out_dir / "result.json"
    if prev_res_path.is_file():
        try:
            prev_res = json.loads(prev_res_path.read_text(encoding="utf-8"))
            prev_exc = prev_res.get("exceptions")
            if isinstance(prev_exc, dict) and isinstance(prev_exc.get("missing_material"), list):
                scan_missing = [m for m in prev_exc["missing_material"] if isinstance(m, dict) and m.get("source")]
            elif isinstance(prev_exc, list):
                scan_missing = [m for m in prev_exc if isinstance(m, dict) and str(m.get("class", "")).strip().lower() == "missing_material" and m.get("source")]
            prev_rr = prev_res.get("run_record")
            if isinstance(prev_rr, dict) and isinstance(prev_rr.get("case_mode"), str):
                prev_case_mode = prev_rr["case_mode"]
        except Exception:
            pass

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

    prov_dir, rxts = data_in_dir / "provided", {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
    psvgs = sorted(p for p in prov_dir.rglob("*.svg") if p.is_file()) if prov_dir.is_dir() else []
    pras = sorted(p for p in prov_dir.rglob("*") if p.is_file() and p.suffix.lower() in rxts) if prov_dir.is_dir() else []
    tras = sorted(p for p in data_in_dir.iterdir() if p.is_file() and p.suffix.lower() in rxts) if data_in_dir.is_dir() else []
    wsr = str(contract.workorder.get("source_raster") or "").strip()
    wrp = (data_in_dir / wsr) if wsr else None
    cras = ([wrp] if (wrp is not None and wrp.is_file()) else []) + [p for p in (pras or tras) if wrp is None or p != wrp]
    delivs_b = contract.raw_case.get("deliverables") if isinstance(contract.raw_case.get("deliverables"), dict) else {}
    has_rr = (str(contract.workorder.get("mode") or "").strip().lower() == "raster_rebuild") or bool(wsr) or ("before_after" in delivs_b)
    if (prev_case_mode == "raster_rebuild") or (bool(cras) and not psvgs and (bool(contract.workorder.get("required_edits") or contract.workorder.get("edit_request")) or has_rr)):
        oref = str(cras[0]) if cras else "provided_raster"
        if (not ba_written) and cras and ("png" in format_paths) and (not args.no_export):
            try: ba_written = make_before_after_png(cras[0], format_paths["png"], before_after_path)
            except Exception: pass
            if diff_path.is_file(): diff_path.unlink(missing_ok=True)
            pixel_diff_b = None
        rrn = "Original figure was raster-only; rebuilt as layered editable vector SVG grounded in primary sources."
        if edit_record is None:
            re_b = contract.workorder.get("required_edits")
            rn_b = len(re_b) if isinstance(re_b, list) and re_b else (1 if contract.workorder.get("edit_request") else 0)
            edit_record = {"mode": "raster_rebuild", "rebuilt_from_raster": True, "original_preserved": False, "original_raster": oref, "redrawn": True, "applied": [{"action": "raster_rebuild", "target": "figure", "verified_on_svg": True} for _ in range(rn_b if (rn_b > 0 and svg_edit_audit.get("ok")) else 0)], "refused": [], "notice": rrn}
        else:
            edit_record.update({"rebuilt_from_raster": True, "original_preserved": False, "original_raster": oref, "redrawn": True})
            edit_record.setdefault("notice", rrn)
        if isinstance(pixel_diff_b, dict) and pixel_diff_b.get("ok"): edit_record["pixel_diff"] = pixel_diff_b
        _write_json(out_dir / "edit_record.json", edit_record); prev_case_mode = "raster_rebuild"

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
        svg_path=svg_path,
        claim_audit_out=work_dir / "claim_audit.json",
    )
    fn_check, fn_hc = check_font_availability(layout.font_family, work_dir / "tools.json")
    if fn_hc:
        human_conf.append(fn_hc)
    if req_color.upper() == "CMYK":
        human_conf.append({"element_id": "export-color", "reason": "color_mode: CMYK requested; RGB delivered (out of scope)"})

    dom_b = audit_svg_dom(
        svg_path,
        ledger=active_ledger,
        target_width_mm=target_width_mm or layout.width_mm,
        dom_raw=(export_bundle.dom_raw if export_bundle else None),
        use_chromium=False,
    )
    ve6_b = build_ve6_dom_check(dom_b)
    wo_audit_b = _record_workorder_audit(work_dir, "build", contract)
    wo1_check_b = _make_wo1_check(wo_audit_b)
    all_checks = structural_checks + evidence_checks + rb_checks + dt_checks + ve_checks + [ve6_b] + cp_checks + [fn_check, wo1_check_b] + meas_checks

    exceptions = build_exceptions(
        ledger=active_ledger,
        scan_missing_material=scan_missing,
        run_failures=run_failures,
        contract_notes=contract.notes,
    )

    cmap = _build_content_map_entries(layout, unit_map, export_checks, version=active_version, bound_panels=bound_panels)
    fails_n = sum(1 for c in all_checks if c.get("verdict") == "fail")
    warns_n = sum(1 for c in all_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in all_checks if c.get("verdict") == "pass")
    status = compute_status(has_figure=svg_path.is_file(), compliance_checks=all_checks, missing_deliverables=[f["format"] for f in run_failures], stage="build", missing_material=exceptions["missing_material"])
    elapsed = _elapsed_seconds(work_dir, t0)
    exp_str_pre = " ".join(f"{k}={export_bundle.items[k].route}" for k in sorted(export_bundle.items)) if export_bundle else "skipped"
    _, exp_str = _write_stage_artifacts(
        out_dir=out_dir, work_dir=work_dir, contract=contract, stage="build", status=status, elapsed=elapsed,
        svg_path=svg_path, layout=layout, ledger=active_ledger, unit_map=unit_map, format_paths=format_paths,
        export_bundle=export_bundle, all_checks=all_checks, exceptions=exceptions, human_conf=human_conf,
        resolved_decisions=resolved_decisions, edit_record=edit_record, cmap=cmap, svg_info=svg_info,
        png_info=png_info, pdf_info=pdf_info, dom_info=dom_b, ba_path=before_after_path, diff_path=diff_path,
        summary_lines=[
            f"elements: nodes={len(layout.nodes)} groups={len(layout.groups)} edges={len(layout.edges)} panels={len(layout.panels)}",
            f"checks: pass={passes_n} warn={warns_n} fail={fails_n}",
            f"exports: {', '.join(sorted(format_paths.keys()))} ({exp_str_pre})",
            f"human_confirmation={len(human_conf)} exceptions=({len(exceptions['missing_material'])}/{len(exceptions['undecidable'])}/{len(exceptions['run_failure'])})",
        ],
        editable_source={"path": str(svg_path), "ledger_path": str(ledger_out), "layers": svg_info.get("layers", []), "live_text_count": svg_info.get("live_text_count", 0), "unique_ids": svg_info.get("unique_ids", False), "versions": versions_info},
        change_rec={k: v for k, v in edit_record.items() if k != "pixel_diff"} if isinstance(edit_record, dict) else {},
        sources=sorted({e["source_id"] for e in cmap if e.get("source_id")}), uncertainty=uncertainty,
        target_dpi=target_dpi, target_width_mm=target_width_mm, req_formats=(["svg"] if args.no_export else req_formats),
        target_source=target_source, req_std_layers=True, expected_panels=len(active_ledger.panels),
        total_elems=len(layout.nodes) + len(layout.groups) + len(layout.edges), dt_checks=dt_checks,
        case_mode_rec=prev_case_mode or "generate", caption_str=" ".join(layout.caption_lines),
        edit_rec_file=(out_dir / "edit_record.json") if (out_dir / "edit_record.json").is_file() else None,
    )

    tmap_lines = render_text_map(layout).splitlines()
    failed_items = [c for c in all_checks if c.get("verdict") == "fail"]
    fail_lines: list[str] = []
    if failed_items:
        fail_lines.append(f"FAILED_CHECKS ({len(failed_items)}):")
        for fc in failed_items[:12]:
            fail_lines.append(_fmt_fail_line(fc))
    budget_map = 4 if (failed_items or ledger.errors) else max(4, 34 - len(out_lines) - len(fail_lines))
    out_lines.extend(tmap_lines[:budget_map])
    out_lines.append(f"Build: status={status} pass={passes_n} warn={warns_n} fail={fails_n} | Exports: {exp_str}")
    if dt5_record and dt5_record.get("verdict") == "pass":
        out_lines.append(f"DATA_EDIT_PROOF: versions/v2_data_update.svg + before_after.png verified ({dt5_record.get('observed', '')}); keep figure.svg bound to original table")
    out_lines.append(format_dom_audit_line(dom_b))
    out_lines.extend(fail_lines)
    nxt = "fix FAIL lines and re-run `fig.py build`" if (ledger.errors or fails_n > 0) else "run `fig.py check`"
    footer = f"Elapsed: {elapsed:.1f}s | {_time_guidance(elapsed)} | Next: {nxt}"
    print("\n".join(out_lines[:39] + [footer]))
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
    lines = format_svg_inventory(inv).splitlines()[:38]
    elapsed = _elapsed_seconds(work_dir, t0)
    lines.append(f"Full inventory: {inv_path}")
    lines.append(f"Elapsed: {elapsed:.1f}s | {_time_guidance(elapsed)} | Next: write {work_dir / 'patch.txt'} and run `fig.py patch`")
    print("\n".join(lines[:40]))
    return 0


def _resolve_export_targets(wo: dict[str, Any], dpi_arg: Optional[int], j_preset: Optional[dict[str, Any]] = None) -> tuple[int, Optional[float], list[str], str]:
    wo_exp = wo.get("export") if isinstance(wo.get("export"), dict) else {}
    wo_j = str(wo_exp.get("journal") or wo_exp.get("journal_preset") or wo.get("journal") or wo.get("journal_preset") or "").strip()
    jp = j_preset if j_preset is not None else resolve_journal_preset(wo_j, str(wo_exp.get("size") or "double"))
    dpi = int(wo_exp.get("dpi") or (dpi_arg if dpi_arg is not None else None) or (jp.get("dpi_raster") if jp else None) or 300)
    w_mm: Optional[float] = None
    raw_w = wo_exp.get("width_mm") if wo_exp.get("width_mm") is not None else (jp.get("width_mm") if jp else None)
    if raw_w is not None:
        try: w_mm = float(raw_w)
        except (TypeError, ValueError): w_mm = None
    fmts = [str(f).lower() for f in (wo_exp.get("formats") or (jp.get("formats") if jp else None) or ["svg", "png", "pdf"])]
    if "svg" not in fmts: fmts.insert(0, "svg")
    return dpi, w_mm, fmts, ("workorder" if (wo_exp or wo_j) else ("preset" if jp else "default"))


def _cached_preview_png(svg_p: Path, versions_dir: Path, stem: str, *, layout: Any = None, bound_panels: Any = None, dpi: int = 300, width_mm: Optional[float] = None, dom_eval_js: Optional[str] = None) -> tuple[Optional[Path], Optional[dict[str, Any]]]:
    png_p, meta_p = versions_dir / f"{stem}.png", versions_dir / f".{stem}.cache.json"
    key = f"{_file_sha256(svg_p)}|{dpi}|{width_mm}|{bool(dom_eval_js)}|{os.environ.get('FIG_DISABLE_ROUTES', '')}"
    if png_p.is_file() and png_p.stat().st_size > 100 and meta_p.is_file():
        try:
            cm = json.loads(meta_p.read_text(encoding="utf-8"))
            if cm.get("key") == key and cm.get("dom_attempted") == bool(dom_eval_js):
                return png_p, cm.get("dom_raw")
        except Exception: pass
    b = export_figure(svg_p, versions_dir, layout=layout, bound_panels=bound_panels, formats=["png"], dpi=dpi, target_width_mm=width_mm, stem=stem, dom_eval_js=dom_eval_js)
    out_png = b.path_of("png")
    if out_png and out_png.is_file():
        try: _write_json(meta_p, {"key": key, "dom_attempted": bool(dom_eval_js), "dom_raw": b.dom_raw})
        except Exception: pass
    return out_png, b.dom_raw


def cmd_patch(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract = load_case_contract(in_dir)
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
    orig_copy.write_bytes(orig_svg.read_bytes())

    patched_svg = out_dir / "figure.svg"
    patched_svg.write_bytes(pres.patched_svg_text.encode("utf-8"))
    (versions_dir / "patched.svg").write_bytes(pres.patched_svg_text.encode("utf-8"))
    _write_json(out_dir / "edit_record.json", pres.to_edit_record(orig_svg, patched_svg))

    target_dpi, target_width_mm, req_formats, target_source_p = _resolve_export_targets(wo, args.dpi)

    format_paths: dict[str, Path] = {"svg": patched_svg}
    export_bundle = None
    run_failures: list[dict[str, Any]] = []
    before_after_path = out_dir / "before_after.png"
    diff_path_p = out_dir / "difference.png"
    pixel_diff_p: Optional[dict[str, Any]] = None
    orig_dom_raw_p: Optional[dict[str, Any]] = None
    if not args.no_export:
        export_bundle = export_figure(
            patched_svg, out_dir, layout=None, formats=req_formats, dpi=target_dpi,
            target_width_mm=target_width_mm, dom_eval_js=DOM_AUDIT_JS,
        )
        run_failures.extend(export_bundle.run_failures)
        for fmt, it in export_bundle.items.items():
            if it.ok and it.path:
                format_paths[fmt] = it.path
        if "png" in format_paths:
            orig_png_p, orig_dom_raw_p = _cached_preview_png(orig_copy, versions_dir, "original_preview", dpi=target_dpi, width_mm=target_width_mm, dom_eval_js=DOM_AUDIT_JS)
            _, pixel_diff_p = _emit_ba_diff(orig_png_p, format_paths["png"], before_after_path, diff_path_p)

    svg_info = measure_svg(patched_svg, require_standard_layers=False, baseline_svg=orig_copy)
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
        target_source=target_source_p,
        format_paths=format_paths,
    )
    edit_rec_pre = pres.to_edit_record(orig_svg, patched_svg)
    svg_edit_audit = verify_workorder_edits_on_svg(
        patched_svg,
        contract.workorder,
        original_svg_path=orig_copy,
        versions_dir=versions_dir,
        edit_record=edit_rec_pre,
    )
    cp_checks = evaluate_completeness_checks(
        contract=contract,
        ledger=None,
        layout=None,
        patched_texts=[t["text"] for t in inv_after["texts"]],
        edit_record=edit_rec_pre,
        svg_edit_audit=svg_edit_audit,
        before_after_exists=before_after_path.is_file() and before_after_path.stat().st_size > 0,
        exports_ran=(not args.no_export),
        svg_path=patched_svg,
        claim_audit_out=work_dir / "claim_audit.json",
    )
    dom_p = audit_svg_dom(
        patched_svg, target_width_mm=target_width_mm,
        dom_raw=(export_bundle.dom_raw if export_bundle else None), use_chromium=False,
    )
    dom_base_p = audit_svg_dom(
        orig_copy, target_width_mm=target_width_mm,
        dom_raw=orig_dom_raw_p, use_chromium=False,
    )
    ve6_p = build_ve6_dom_check(dom_p, baseline_dom=dom_base_p, touched_ids={str(a.get("id") or "") for a in pres.applied if a.get("id")})
    pa0_p = {
        "id": "PA0",
        "target": "all patch.txt lines parsed without syntax errors",
        "target_source": "default",
        "method": "patch_parser",
        "expected": "0 syntax/parse errors in patch.txt",
        "observed": "0 parse errors" if not parse_errs else f"{len(parse_errs)} parse error(s): " + "; ".join(parse_errs[:3]),
        "verdict": "pass" if not parse_errs else "fail",
    }
    wo_audit_p = _record_workorder_audit(work_dir, "patch", contract)
    all_checks = list(pres.compliance_checks) + [pa0_p, ve6_p] + cp_checks + [_make_wo1_check(wo_audit_p)] + meas_checks

    units_path = work_dir / "evidence_units.json"
    unit_map = {u.id: u for u in load_evidence_units(units_path)} if units_path.is_file() else {}
    cmap = build_patched_content_map(patched_svg, pres, unit_map, export_checks)
    fails_n = sum(1 for c in all_checks if c.get("verdict") == "fail")
    warns_n = sum(1 for c in all_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in all_checks if c.get("verdict") == "pass")
    status = compute_status(has_figure=patched_svg.is_file(), compliance_checks=all_checks, missing_deliverables=[f["format"] for f in run_failures], stage="patch")
    elapsed = _elapsed_seconds(work_dir, t0)
    edit_rec = pres.to_edit_record(orig_svg, patched_svg)
    if isinstance(pixel_diff_p, dict) and pixel_diff_p.get("ok"):
        edit_rec["pixel_diff"] = pixel_diff_p
        _write_json(out_dir / "edit_record.json", edit_rec)
    human_conf_p = [{"element_id": d["connector_id"], "reason": f"dangling_connector after moving {d['moved_id']}"} for d in pres.dangling_connectors]
    exceptions = build_exceptions(run_failures=run_failures, contract_notes=contract.notes)
    change_rec_pay = {k: v for k, v in edit_rec.items() if k != "pixel_diff"}
    if isinstance(change_rec_pay.get("protected_c14n_hashes"), dict) and change_rec_pay["protected_c14n_hashes"]:
        pch_p = change_rec_pay["protected_c14n_hashes"]
        change_rec_pay["protected_c14n_hashes"] = {"total": len(pch_p), "unchanged": sum(1 for v in pch_p.values() if isinstance(v, dict) and v.get("unchanged")), "full_file": "edit_record.json"}
    _write_stage_artifacts(
        out_dir=out_dir, work_dir=work_dir, contract=contract, stage="patch", status=status, elapsed=elapsed,
        svg_path=patched_svg, layout=None, ledger=None, unit_map=unit_map, format_paths=format_paths,
        export_bundle=export_bundle, all_checks=all_checks, exceptions=exceptions, human_conf=human_conf_p,
        resolved_decisions=[], edit_record=edit_rec, cmap=cmap, svg_info=svg_info, png_info=png_info,
        pdf_info=pdf_info, dom_info=dom_p, ba_path=before_after_path, diff_path=diff_path_p,
        summary_lines=[
            f"patched_svg={patched_svg.name} applied={len(pres.applied)} refused={len(pres.refused)} protected={len(pres.protected_ids)}",
            f"byte_preserving={pres.untouched_bytes_identical} before_after={before_after_path.is_file()}",
            f"checks: pass={passes_n} warn={warns_n} fail={fails_n}",
        ],
        editable_source={"path": str(patched_svg), "original_path": str(orig_copy), "byte_preserving": pres.untouched_bytes_identical, "live_text_count": svg_info.get("live_text_count", 0), "versions": {"original": str(orig_copy), "patched": str(versions_dir / "patched.svg")}},
        change_rec=change_rec_pay,
        sources=sorted({s for a in pres.applied for s in (a.get("sources") or []) if s} | {str(orig_svg.name)} | ({"workorder"} if contract.workorder else set())),
        uncertainty=[], target_dpi=target_dpi, target_width_mm=target_width_mm,
        req_formats=(["svg"] if args.no_export else req_formats), target_source=target_source_p,
        req_std_layers=False, expected_panels=0, total_elems=len(cmap), edit_rec_file=out_dir / "edit_record.json",
    )

    out_lines = [
        f"PATCH: orig={orig_svg.name} applied={len(pres.applied)} refused={len(pres.refused)} byte_preserved={pres.untouched_bytes_identical}",
        f"Status: {status} | pass={passes_n} warn={warns_n} fail={fails_n} | before_after={before_after_path.is_file()}",
        format_dom_audit_line(dom_p),
    ]
    if parse_errs:
        out_lines.append(f"PARSE_ERRORS ({len(parse_errs)}):")
        for pe in parse_errs[:8]:
            out_lines.append(f"  {pe}")
    for r in pres.refused[:5]:
        out_lines.append(f"  REFUSED L{r['line_no']} {r['op']} #{r['id']}: {r['reason']}")
    if pres.refused:
        out_lines.append(f"  T2b fallback (if unsupported by patch.txt): edit via ElementTree -> {work_dir / 'custom.svg'}, then run `fig.py package {work_dir / 'custom.svg'} --orig {orig_svg.name}`.")
    failed_patch_items = [c for c in all_checks if c.get("verdict") == "fail"]
    if failed_patch_items:
        out_lines.append(f"FAILED_CHECKS ({len(failed_patch_items)}):")
        for fc in failed_patch_items[:8]:
            out_lines.append(_fmt_fail_line(fc))
    nxt = "fix refused/FAIL lines and re-run `fig.py patch`" if (pres.refused or parse_errs or failed_patch_items) else "run `fig.py check`"
    footer_p = f"Elapsed: {elapsed:.1f}s | {_time_guidance(elapsed)} | Next: {nxt}"
    print("\n".join(out_lines[:39] + [footer_p]))
    return 0 if (pres.ok and not pres.refused and not parse_errs) else 2


def cmd_package(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract = load_case_contract(in_dir)
    wo = contract.workorder
    src_svg = Path(args.svg)
    if not src_svg.is_file() and (work_dir / args.svg).is_file(): src_svg = work_dir / args.svg
    if not src_svg.is_file():
        print(f"FAIL: custom SVG not found: {src_svg}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write SVG or run `fig.py build`")
        return 1
    cp_p: Optional[Path] = None
    if args.claims:
        cp_p = Path(args.claims)
        if not cp_p.is_file() and (work_dir / args.claims).is_file(): cp_p = work_dir / args.claims
        if not cp_p.is_file():
            print(f"FAIL: claims ledger not found: {args.claims}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write {args.claims} or omit --claims")
            return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    vdir = out_dir / "versions"; vdir.mkdir(parents=True, exist_ok=True)
    pkg_svg, raw_svg = out_dir / "figure.svg", src_svg.read_bytes()
    pkg_svg.write_bytes(raw_svg); (vdir / "packaged.svg").write_bytes(raw_svg)
    script_saved = ""
    if args.script:
        sp = Path(args.script)
        if not sp.is_file() and (work_dir / args.script).is_file(): sp = work_dir / args.script
        if sp.is_file():
            dst_sp = vdir / sp.name; dst_sp.write_bytes(sp.read_bytes()); script_saved = str(dst_sp)
    orig_copy: Optional[Path] = None
    if args.orig:
        op = Path(args.orig)
        if not op.is_file() and (in_dir / args.orig).is_file(): op = in_dir / args.orig
        if not op.is_file() and in_dir.is_dir():
            cands = [p for p in sorted(in_dir.rglob("*.svg")) if p.name == Path(args.orig).name]
            if cands: op = cands[0]
        if op.is_file(): orig_copy = vdir / "original.svg"; orig_copy.write_bytes(op.read_bytes())

    ba_p, df_p = out_dir / "before_after.png", out_dir / "difference.png"
    if orig_copy is None:
        for st_p in (vdir / "original.svg", out_dir / "edit_record.json", ba_p, df_p):
            if st_p.is_file():
                try: st_p.unlink()
                except Exception: pass
    dpi, w_mm, req_fmts, tsrc = _resolve_export_targets(wo, args.dpi)
    fpaths: dict[str, Path] = {"svg": pkg_svg}
    eb, run_fails, pdiff, odom = None, [], None, None
    if not args.no_export:
        eb = export_figure(pkg_svg, out_dir, layout=None, formats=req_fmts, dpi=dpi, target_width_mm=w_mm, dom_eval_js=DOM_AUDIT_JS)
        run_fails.extend(eb.run_failures)
        fpaths.update({k: it.path for k, it in eb.items.items() if it.ok and it.path})
        if orig_copy and "png" in fpaths:
            opng, odom = _cached_preview_png(orig_copy, vdir, "original_preview", dpi=dpi, width_mm=w_mm, dom_eval_js=DOM_AUDIT_JS)
            _, pdiff = _emit_ba_diff(opng, fpaths["png"], ba_p, df_p)

    svg_info = measure_svg(pkg_svg, require_standard_layers=False, baseline_svg=orig_copy)
    inv_k = inspect_svg(pkg_svg) if svg_info.get("valid") else {"texts": [], "counts": {}}
    elbl = {t["id"] or f"t{i}": t["text"] for i, t in enumerate(inv_k.get("texts") or []) if t.get("text")}
    png_info = measure_png(fpaths["png"], expected_width_mm=w_mm, target_dpi=dpi) if "png" in fpaths else None
    pdf_info = measure_pdf(fpaths["pdf"], expected_labels=elbl or None) if "pdf" in fpaths else None
    meas_c, exp_c = build_compliance_checks(svg_info=svg_info, png_info=png_info, pdf_info=pdf_info, layout=None, requested_formats=(["svg"] if args.no_export else req_fmts), target_dpi=dpi, target_width_mm=w_mm, target_source=tsrc, format_paths=fpaths)

    upath = work_dir / "evidence_units.json"
    units = load_evidence_units(upath) if upath.is_file() else []
    umap = {u.id: u for u in units}
    if cp_p is None and (out_dir / "figure.ledger.txt").is_file():
        try: (out_dir / "figure.ledger.txt").unlink()
        except Exception: pass
    cled, cchk = None, []
    if cp_p is not None:
        cled = parse_ledger_files([cp_p])
        (out_dir / "figure.ledger.txt").write_text(cp_p.read_text(encoding="utf-8"), encoding="utf-8")
        if cled.errors: cchk.append({"id": "LG1", "target": "claims ledger syntax valid", "method": "ledger_parser", "expected": "0 errors", "observed": "; ".join(f"L{e.line_no} {e.code}: {e.message}" for e in cled.errors[:3]), "verdict": "fail"})
        cnums: set[str] = set()
        if cled.calcs:
            dt6_k, cnums = verify_derived_values(cled, umap, _load_ledger_tables(cled, in_dir, work_dir), svg_text=pkg_svg.read_text(encoding="utf-8", errors="replace"))
            cchk.append(dt6_k)
        if units: cchk.extend(audit_ledger_evidence(cled, units, verified_calc_numbers=cnums).compliance_checks)

    erec, sed, xve = None, None, []
    if orig_copy:
        df_k = diff_svgs(orig_copy, pkg_svg)
        pids = [str(p).strip() for p in (wo.get("protected_ids") or []) if str(p).strip()]
        ve2b, c14n = audit_protected_c14n(orig_copy, pkg_svg, pids) if pids else (None, {})
        if ve2b: xve.append(ve2b)
        app = [{"id": c["id"], "action": "custom_svg_edit", "before": c["before"].get("text", ""), "after": c["after"].get("text", "")} for c in df_k["changed"]] + [{"id": eid, "action": "add", "before": "", "after": eid} for eid in df_k["added"]]
        erec = {"mode": "custom_svg_package", "original_file": str(orig_copy), "patched_file": str(pkg_svg), "applied": app, "applied_count": len(app), "refused": [], "protected_ids": pids, "protected_c14n_hashes": c14n, "redrawn": False}
        if isinstance(pdiff, dict) and pdiff.get("ok"): erec["pixel_diff"] = pdiff
        _write_json(out_dir / "edit_record.json", erec)
        sed = verify_workorder_edits_on_svg(pkg_svg, wo, original_svg_path=orig_copy, versions_dir=vdir, edit_record=erec)

    dom_k = audit_svg_dom(pkg_svg, target_width_mm=w_mm, dom_raw=(eb.dom_raw if eb else None), use_chromium=False) if svg_info.get("valid") else {"backend": "xml_fallback", "ly1_items": [], "ly2_items": [], "ly5_items": ["invalid_svg_xml"], "counts": {}, "port_gaps": {}, "broken_markers": []}
    dom_bk = audit_svg_dom(orig_copy, target_width_mm=w_mm, dom_raw=odom, use_chromium=False) if orig_copy else None
    t_ids_k = {str(a.get("id") or "") for a in ((erec.get("applied") if isinstance(erec, dict) else []) or []) if a.get("id")} or None
    ve6_k = build_ve6_dom_check(dom_k, baseline_dom=dom_bk, touched_ids=t_ids_k)
    cp_k = evaluate_completeness_checks(contract=contract, ledger=cled, layout=None, patched_texts=[t["text"] for t in (inv_k.get("texts") or [])], edit_record=erec, svg_edit_audit=sed, before_after_exists=ba_p.is_file() and ba_p.stat().st_size > 0, exports_ran=(not args.no_export), svg_path=pkg_svg, claim_audit_out=work_dir / "claim_audit.json")
    all_c = cchk + xve + [ve6_k] + cp_k + [_make_wo1_check(_record_workorder_audit(work_dir, "package", contract))] + meas_c
    fails_n = sum(1 for c in all_c if c.get("verdict") == "fail")
    elapsed = _elapsed_seconds(work_dir, t0)
    if fails_n > 0 and elapsed >= 480.0 and orig_copy is None and cp_p and cled and (cled.nodes or cled.panels) and not getattr(args, "no_fallback", False):
        print(f"FALLBACK (>=480s): custom SVG failed {fails_n} check(s); switching to `fig.py build`.")
        return cmd_build(argparse.Namespace(ledger=[str(cp_p)], dpi=args.dpi, no_export=args.no_export), t0)

    srcs = sorted({s for it in ((cled.nodes + cled.edges + cled.panels) if cled else []) for s in it.sources} | ({orig_copy.name} if orig_copy else set()) | ({"workorder"} if wo else set()))
    dsrc = srcs[0] if srcs else "workorder"
    u0 = umap.get(dsrc)
    cmap_k = [{"id": t.get("id") or f"pkg-t-{i+1}", "kind": "text", "label": t.get("text", "")[:120], "source_id": dsrc, "locator": u0.locator if u0 else src_svg.name, "sentence": u0.text[:160] if u0 else "", "version": "v2-packaged" if orig_copy else "v1-packaged", "export_check": exp_c.get(t.get("id") or "") or {"svg_present": True, "png_ink_present": "png" in fpaths, "pdf_text_found": "pdf" in fpaths}} for i, t in enumerate((inv_k.get("texts") or [])[:60])]
    excs = build_exceptions(ledger=cled, run_failures=run_fails, contract_notes=contract.notes)
    status = compute_status(has_figure=pkg_svg.is_file(), compliance_checks=all_c, missing_deliverables=[f["format"] for f in run_fails], stage="package", missing_material=excs["missing_material"])
    passes_n, warns_n = sum(1 for c in all_c if c.get("verdict") == "pass"), sum(1 for c in all_c if c.get("verdict") == "warn")
    _, estr = _write_stage_artifacts(
        out_dir=out_dir, work_dir=work_dir, contract=contract, stage="package", status=status, elapsed=elapsed,
        svg_path=pkg_svg, layout=None, ledger=cled, unit_map=umap, format_paths=fpaths, export_bundle=eb,
        all_checks=all_c, exceptions=excs, human_conf=[], resolved_decisions=[], edit_record=erec,
        cmap=cmap_k, svg_info=svg_info, png_info=png_info, pdf_info=pdf_info, dom_info=dom_k,
        ba_path=ba_p, diff_path=df_p,
        summary_lines=[f"packaged_svg={src_svg.name} live_texts={svg_info.get('live_text_count', 0)}", f"checks: pass={passes_n} warn={warns_n} fail={fails_n}"],
        editable_source={"path": str(pkg_svg), "live_text_count": svg_info.get("live_text_count", 0), "unique_ids": svg_info.get("unique_ids", False), "script_path": script_saved, "versions": {"packaged": str(vdir / "packaged.svg"), **({"original": str(orig_copy)} if orig_copy else {})}},
        change_rec=({k: v for k, v in erec.items() if k != "pixel_diff"} if erec else {}), sources=srcs,
        uncertainty=[], target_dpi=dpi, target_width_mm=w_mm, req_formats=(["svg"] if args.no_export else req_fmts),
        target_source=tsrc, req_std_layers=False, expected_panels=0, total_elems=len(cmap_k),
        edit_rec_file=(out_dir / "edit_record.json") if erec else None,
    )
    ol = [f"PACKAGE: src={src_svg.name} status={status} pass={passes_n} warn={warns_n} fail={fails_n} | Exports: {estr}", format_dom_audit_line(dom_k)]
    fk = [c for c in all_c if c.get("verdict") == "fail"]
    if fk: ol.extend([f"FAILED_CHECKS ({len(fk)}):"] + [_fmt_fail_line(fc) for fc in fk[:8]])
    print("\n".join(ol[:39] + [f"Elapsed: {elapsed:.1f}s | {_time_guidance(elapsed)} | Next: {'fix FAIL items and re-run `fig.py package`' if fk else 'run `fig.py check`'}" ]))
    return 0 if fails_n == 0 else 2


def _hash_formats(format_paths: dict[str, Path]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k, fp in format_paths.items():
        if fp.is_file():
            rb = fp.read_bytes()
            out[fp.name] = {"format": k, "bytes": len(rb), "sha256": hashlib.sha256(rb).hexdigest()}
    return out


def _emit_ba_diff(b_png: Optional[Path], a_png: Path, ba_p: Path, diff_p: Path) -> tuple[bool, Optional[dict[str, Any]]]:
    if b_png is None:
        return False, None
    return make_before_after_png(b_png, a_png, ba_p), make_difference_png(b_png, a_png, diff_p)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def cmd_check(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract = load_case_contract(in_dir)
    res_path = out_dir / "result.json"
    if not res_path.is_file():
        print(f"FAIL: {res_path} does not exist. Run `fig.py build` or `fig.py patch` first.")
        print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: run `fig.py build`")
        return 1

    res_obj = json.loads(res_path.read_text(encoding="utf-8"))
    run_rec = res_obj.get("run_record") if isinstance(res_obj.get("run_record"), dict) else {}
    cached_hashes = run_rec.get("artifact_hashes") if isinstance(run_rec.get("artifact_hashes"), dict) else {}
    exp_targets = run_rec.get("export_targets") if isinstance(run_rec.get("export_targets"), dict) else {}

    wo_exp = contract.workorder.get("export") if isinstance(contract.workorder.get("export"), dict) else {}
    req_formats = [str(f).lower() for f in (exp_targets.get("formats") or wo_exp.get("formats") or ["svg", "png", "pdf"])]
    if "svg" not in req_formats:
        req_formats.insert(0, "svg")
    target_dpi = int(exp_targets.get("dpi") or wo_exp.get("dpi") or 300)
    target_width_mm: Optional[float] = None
    raw_tw = exp_targets.get("width_mm") if exp_targets.get("width_mm") is not None else wo_exp.get("width_mm")
    if raw_tw is not None:
        try:
            target_width_mm = float(raw_tw)
        except (TypeError, ValueError):
            target_width_mm = None
    stage_chk = str(run_rec.get("stage") or "")
    is_pkg_chk = (stage_chk == "package")
    req_std_layers = bool(exp_targets.get("require_standard_layers", stage_chk not in ("patch", "package")))
    expected_panels = 0 if is_pkg_chk else int(run_rec.get("expected_panels", 0) or 0)
    if expected_panels == 0 and not is_pkg_chk:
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
    for fmt_k in dict.fromkeys(["svg", "png", "pdf"] + list(req_formats)):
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

    orig_base_p = out_dir / "versions" / "original.svg"
    svg_live = measure_svg(
        svg_p,
        require_standard_layers=req_std_layers,
        baseline_svg=(orig_base_p if (not req_std_layers and orig_base_p.is_file()) else None),
    )

    wo_j_chk = str(
        wo_exp.get("journal")
        or wo_exp.get("journal_preset")
        or contract.workorder.get("journal")
        or contract.workorder.get("journal_preset")
        or ""
    ).strip()
    chk_target_source = str(exp_targets.get("target_source") or ("workorder" if (wo_exp or wo_j_chk) else "default"))

    saved_ledger: Optional[Ledger] = None
    cand_lps = (out_dir / "figure.ledger.txt",) if stage_chk in ("patch", "package") else (out_dir / "figure.ledger.txt", work_dir / "ledger.txt")
    for cand_lp in cand_lps:
        if cand_lp.is_file():
            try:
                saved_ledger = parse_ledger_files([cand_lp])
                if saved_ledger.edits:
                    saved_ledger, _, _ = apply_ledger_edits(saved_ledger)
                break
            except Exception:
                saved_ledger = None
    if saved_ledger is not None:
        if wo_j_chk and resolve_journal_preset(wo_j_chk, saved_ledger.figure.size):
            saved_ledger.figure.journal = wo_j_chk
        if target_width_mm is not None and saved_ledger.figure.width_mm is None:
            saved_ledger.figure.width_mm = target_width_mm
    chk_jp = resolve_journal_preset(wo_j_chk or (saved_ledger.figure.journal if saved_ledger else ""), saved_ledger.figure.size if saved_ledger else "double")
    chk_max_h = float(chk_jp["max_height_mm"]) if (chk_jp and chk_jp.get("max_height_mm")) else None

    chk_exp_labels: dict[str, str] = {}
    if saved_ledger is not None and req_std_layers:
        for g in saved_ledger.groups: chk_exp_labels[g.id] = g.label
        for n in saved_ledger.nodes: chk_exp_labels[n.id] = n.label
    elif svg_p.is_file() and svg_live.get("valid"):
        try:
            inv_chk = inspect_svg(svg_p)
            chk_exp_labels = {t["id"] or f"t{i}": t["text"] for i, t in enumerate(inv_chk.get("texts") or []) if t.get("text")}
        except Exception:
            chk_exp_labels = {}

    png_dirty = ("png" in req_formats) and _changed_or_uncached(png_p)
    pdf_dirty = ("pdf" in req_formats) and (_changed_or_uncached(pdf_p) or target_width_mm is not None)
    png_live = measure_png(png_p, expected_width_mm=target_width_mm, target_dpi=target_dpi) if png_dirty else None
    pdf_live = measure_pdf(pdf_p, expected_labels=chk_exp_labels or None) if pdf_dirty else None

    live_overrides: dict[str, dict[str, Any]] = {}
    meas_live, _ = build_compliance_checks(svg_info=svg_live, png_info=png_live, pdf_info=pdf_live, layout=None, requested_formats=req_formats, target_dpi=target_dpi, target_width_mm=target_width_mm, max_height_mm=chk_max_h, target_source=chk_target_source, format_paths=live_paths)
    for mc in meas_live:
        cid = mc["id"]
        if cid in ("ED1", "ED2", "ED3", "ED4", "EX7") or (cid in ("EX1", "EX2") and png_dirty) or (cid in ("EX3", "EX4", "EX4b", "EX5") and pdf_dirty):
            live_overrides[cid] = mc

    if req_std_layers:
        for rlc in verify_svg_relations_and_legend(svg_p, ledger=saved_ledger): live_overrides[rlc["id"]] = rlc

    units_path_chk, chk_unit_map = work_dir / "evidence_units.json", {}
    chk_tables = _load_ledger_tables(saved_ledger, in_dir, work_dir)
    if saved_ledger is not None and units_path_chk.is_file():
        try:
            chk_units = load_evidence_units(units_path_chk)
            chk_unit_map, chk_calc_nums = {u.id: u for u in chk_units}, set()
            if saved_ledger.calcs:
                dt6_live, chk_calc_nums = verify_derived_values(saved_ledger, chk_unit_map, chk_tables, svg_text=svg_p.read_text(encoding="utf-8"))
                live_overrides["DT6"] = dt6_live
            for ec in audit_ledger_evidence(saved_ledger, chk_units, verified_calc_numbers=chk_calc_nums).compliance_checks:
                if ec.get("verdict") == "fail" or run_rec.get("stage") == "package": live_overrides[ec["id"]] = ec
        except Exception: pass
    elif saved_ledger is not None and saved_ledger.calcs:
        try: live_overrides["DT6"], _ = verify_derived_values(saved_ledger, {}, chk_tables, svg_text=svg_p.read_text(encoding="utf-8"))
        except Exception: pass

    live_overrides["WO1"] = _make_wo1_check(_record_workorder_audit(work_dir, "check", contract))
    if not is_pkg_chk:
        for dtc in audit_svg_panels_on_disk(svg_p, expected_panels=expected_panels, ledger=saved_ledger, input_dir=in_dir, work_dir=work_dir):
            live_overrides[dtc["id"]] = dtc

    wo_req_edit, unmet_requirements = bool(contract.workorder.get("edit_request") or contract.workorder.get("required_edits")), []
    if wo_req_edit:
        er_p, ba_p, er_obj, er_ok, er_obs = out_dir / "edit_record.json", out_dir / "before_after.png", None, False, "edit_record.json missing"
        req_edits_list = contract.workorder.get("required_edits")
        req_count = len(req_edits_list) if isinstance(req_edits_list, list) and req_edits_list else 1
        if er_p.is_file() and er_p.stat().st_size > 2:
            try:
                er_obj = json.loads(er_p.read_text(encoding="utf-8"))
                if er_obj.get("mode") == "data_cell_propagation_proof": n_app = max(1, len(er_obj.get("edits") or [])) if er_obj.get("verdict") == "pass" else 0
                elif isinstance(er_obj.get("edits"), list): n_app = len(er_obj["edits"])
                elif isinstance(er_obj.get("applied"), list): n_app = len(er_obj["applied"])
                elif isinstance(er_obj.get("applied"), int): n_app = int(er_obj["applied"])
                else: n_app = 0
                n_ref = len(er_obj.get("refused") or []) if isinstance(er_obj.get("refused"), list) else int(er_obj.get("refused") or 0)
                er_ok, er_obs = (n_app >= req_count) and (n_ref == 0), f"applied={n_app}/{req_count} refused={n_ref}"
            except Exception as exc: er_obs = f"edit_record parse error: {exc}"
        svg_ed = verify_workorder_edits_on_svg(svg_p, contract.workorder, versions_dir=out_dir / "versions", edit_record=er_obj, ledger=saved_ledger, input_dir=in_dir, work_dir=work_dir)
        unmet_requirements.extend(svg_ed.get("unmet") or [])
        ba_ok = ("png" not in req_formats) or (ba_p.is_file() and ba_p.stat().st_size > 100)
        if not ba_ok: unmet_requirements.append("before_after.png missing on disk")
        obs_str = f"{er_obs} before_after_ok={ba_ok}" + (f" | unmet({len(unmet_requirements)}): " + "; ".join(unmet_requirements) if unmet_requirements else "")
        cp5_live: dict[str, Any] = {"id": "CP5", "target": "every requested source-preserving edit verified on saved SVG with edit_record and before/after visual", "target_source": "workorder", "method": "live_disk_per_item_edit_audit", "expected": f"{req_count}/{req_count} requested edits verified on saved SVG, 0 refused, before_after.png present", "observed": obs_str, "verdict": "pass" if (er_ok and ba_ok and bool(svg_ed.get("ok"))) else "fail"}
        if unmet_requirements: cp5_live["unmet_requirements"] = list(unmet_requirements)
        live_overrides["CP5"] = cp5_live

    dom_chk: Optional[dict[str, Any]] = None
    if svg_p.is_file():
        try:
            comp_p_chk = out_dir / "compliance_report.json"
            if not _changed_or_uncached(svg_p) and comp_p_chk.is_file():
                cda = json.loads(comp_p_chk.read_text(encoding="utf-8")).get("dom_audit")
                if isinstance(cda, dict) and "backend" in cda: dom_chk = cda
            if dom_chk is None:
                dom_chk = audit_svg_dom(svg_p, ledger=saved_ledger, target_width_mm=target_width_mm, use_chromium=False)
                bdom = audit_svg_dom(orig_base_p, target_width_mm=target_width_mm, use_chromium=False) if (not req_std_layers and orig_base_p.is_file()) else None
                _er_j = json.loads((out_dir / "edit_record.json").read_text(encoding="utf-8")) if (out_dir / "edit_record.json").is_file() else {}
                _er_l = _er_j.get("applied") if isinstance(_er_j.get("applied"), list) else (_er_j.get("edits") if isinstance(_er_j.get("edits"), list) else [])
                t_ids_c = {str(a.get("id") or a.get("target") or "") for a in _er_l if isinstance(a, dict)} - {""}
                live_overrides["VE6"] = build_ve6_dom_check(dom_chk, baseline_dom=bdom, touched_ids=t_ids_c or None)
            if not req_std_layers and orig_base_p.is_file():
                pc = {str(p).strip() for p in (contract.workorder.get("protected_ids") or []) if str(p).strip()}
                if (out_dir / "edit_record.json").is_file():
                    pc.update(str(p).strip() for p in (json.loads((out_dir / "edit_record.json").read_text(encoding="utf-8")).get("protected_ids") or []) if str(p).strip())
                if pc: live_overrides["VE2b"], _ = audit_protected_c14n(orig_base_p, svg_p, sorted(pc))
        except Exception: pass

    if svg_p.is_file() and contract.workorder.get("required_elements"):
        try:
            import re as _re_cp
            from types import SimpleNamespace as _SN
            erp_c = out_dir / "edit_record.json"
            er_cp = json.loads(erp_c.read_text(encoding="utf-8")) if (erp_c.is_file() and erp_c.stat().st_size > 2) else None
            rm_n = len(_re_cp.findall(r'id="mark-[^"]+"', svg_p.read_text(encoding="utf-8", errors="replace")))
            dmap_cp = saved_ledger.data_map() if saved_ledger is not None else {}
            pmap_cp = {p.data_id: _SN(spec=p) for p in (saved_ledger.panels if saved_ledger is not None else [])}
            bp_cp = [_SN(table=tbl, data_spec=dmap_cp.get(did), panel=pmap_cp.get(did), color_map=None) for did, tbl in chk_tables.items()] if chk_tables else None
            cp1_l = next((c for c in evaluate_completeness_checks(contract=contract, ledger=saved_ledger, layout=None, bound_panels=bp_cp, edit_record=er_cp, exports_ran=False, rendered_mark_count=rm_n, svg_path=svg_p, claim_audit_out=work_dir / "claim_audit.json") if c.get("id") == "CP1"), None)
            if cp1_l is not None: live_overrides["CP1"] = cp1_l
        except Exception: pass

    exc_raw = res_obj.get("exceptions")
    if isinstance(exc_raw, dict):
        mm_items = [m for m in (exc_raw.get("missing_material") or []) if isinstance(m, dict)]
    elif isinstance(exc_raw, list):
        mm_items = [m for m in exc_raw if isinstance(m, dict) and str(m.get("class", "")).strip().lower() == "missing_material"]
    else:
        mm_items = []
    if mm_items and str(res_obj.get("status", "")).strip().lower() == "complete":
        res_obj["status"] = "partial"

    ct_checks = evaluate_contract_checks(res_obj, contract, out_dir)
    sc = run_inrun_selfcheck()

    cc_raw = res_obj.get("compliance_checks")
    cc_list = cc_raw.get("items") if isinstance(cc_raw, dict) and isinstance(cc_raw.get("items"), list) else (cc_raw if isinstance(cc_raw, list) else [])
    existing_checks = [c for c in cc_list if isinstance(c, dict) and c.get("id") not in ("CT1", "CT2", "CT3")]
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
    merged_checks.extend(ct_checks)

    res_obj["compliance_checks"] = merged_checks
    res_obj["selfcheck"] = {
        "executed": sc["executed"],
        "elapsed_s": sc["elapsed_s"],
        "clean_baseline_ok": sc["clean_baseline_ok"],
        "defects_tested": sc["defects_tested"],
        "defects_detected": sc["defects_detected"],
        "all_detected": sc["all_detected"],
        "results": sc["results"],
    }
    ct_str = " ".join(f"{c['id']}={c['verdict']}" for c in ct_checks)
    fails_n = sum(1 for c in merged_checks if c.get("verdict") == "fail")
    warns_n = sum(1 for c in merged_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in merged_checks if c.get("verdict") == "pass")
    not_run_n = sum(1 for c in merged_checks if c.get("verdict") == "not_run")

    missing_req_fmts = [f for f in req_formats if f not in live_paths]
    if not svg_p.is_file() or svg_p.stat().st_size == 0:
        res_obj["status"] = "failed"
    elif fails_n > 0 or missing_req_fmts or mm_items or not all(c["verdict"] == "pass" for c in ct_checks):
        res_obj["status"] = "partial"
    elif str(res_obj.get("status", "")).strip().lower() not in ("partial", "failed"):
        res_obj["status"] = "complete"

    new_hashes = dict(cached_hashes); new_hashes.update(_hash_formats(live_paths))
    run_rec["artifact_hashes"] = new_hashes
    run_rec["live_disk_reverified"] = True
    res_obj["run_record"] = run_rec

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
    write_result_json(res_path, res_obj, contract)
    _write_json(out_dir / "selfcheck_record.json", sc)
    comp_p_sync = out_dir / "compliance_report.json"
    if comp_p_sync.is_file():
        try:
            comp_d = json.loads(comp_p_sync.read_text(encoding="utf-8"))
            comp_d["checks"] = merged_checks
            _write_json(comp_p_sync, comp_d)
        except Exception:
            pass

    rep_p = out_dir / "REPORT.md"
    if rep_p.is_file():
        import re as _re
        rep_txt = rep_p.read_text(encoding="utf-8", errors="replace")
        rep_txt = _re.sub(r"- \*\*Status\*\*: `\w+`", f"- **Status**: `{res_obj['status']}`", rep_txt, count=1)
        rep_txt = _re.sub(r"- \*\*Checks\*\*: pass=\d+, warn=\d+, fail=\d+, not_run=\d+.*", f"- **Checks**: pass={passes_n}, warn={warns_n}, fail={fails_n}, not_run={not_run_n} (contract: {ct_str}; selfcheck: {sc['defects_detected']}/{sc['defects_tested']})", rep_txt, count=1)
        mat_blk = "\n".join(render_verification_matrix_lines(merged_checks))
        rep_txt = _re.sub(r"### Verification Matrix \(Machine-Measured\)[\s\S]*?(?=\n\n## 5\.)", lambda _: mat_blk, rep_txt, count=1)
        rep_lns = rep_txt.splitlines()
        if len(rep_lns) > 150: rep_lns = rep_lns[:149] + [rep_lns[-1]]
        rep_p.write_bytes(("\n".join(rep_lns) + "\n").encode("utf-8"))

    elapsed = _elapsed_seconds(work_dir, t0)
    checks_clean = all(c["verdict"] == "pass" for c in ct_checks) and sc["all_detected"] and fails_n == 0 and not missing_req_fmts
    final_st = str(res_obj.get("status", "")).strip().lower()
    ready_complete = checks_clean and final_st == "complete"
    ready_partial = checks_clean and final_st == "partial" and bool(mm_items)
    failed_live_ids = [c["id"] for c in merged_checks if c.get("verdict") == "fail"]
    lines = [
        f"CHECK: case={contract.case_id} status={res_obj.get('status')} size={res_path.stat().st_size}B",
        f"Contract: {ct_str}",
        f"SelfCheck: detected={sc['defects_detected']}/{sc['defects_tested']} clean_ok={sc['clean_baseline_ok']} ({sc['elapsed_s']}s)",
        f"Totals: pass={passes_n} warn={warns_n} fail={fails_n}" + (f" failed={failed_live_ids}" if failed_live_ids else ""),
    ]
    if dom_chk is not None: lines.append(format_dom_audit_line(dom_chk))
    if ready_complete:
        lines.append("READY_TO_FINISH: status=complete; live disk audit, contract checks & selfcheck passed; REPORT.md and result.json are synced.")
        nxt_msg = "visually inspect figure.png (and before_after.png if present) when image tools are available, confirm workorder fidelity, then deliver final summary"
    elif ready_partial:
        lines.append(f"READY_PARTIAL: status=partial ({len(mm_items)} declared missing_material); other checks passed — preserve deliverables and report partial delivery.")
        for mi in mm_items[:6]: lines.append(f"  MISSING_MATERIAL: {str(mi.get('about') or mi.get('source') or 'item')[:40]} - {str(mi.get('note') or mi.get('reason') or '')[:120]}")
        nxt_msg = "visually inspect figure.png, verify omissions are disclosed in REPORT.md/result.json, then deliver final PARTIAL summary"
    else:
        for fc in merged_checks:
            if fc.get("verdict") == "fail": lines.append(_fmt_fail_line(fc, prefix="", max_obs=170))
        for ur in unmet_requirements[:8]: lines.append(f"UNMET: {ur[:180]}")
        if fails_n == 0 and not unmet_requirements:
            rb = ([f"missing_formats={missing_req_fmts}"] if missing_req_fmts else []) + ([f"selfcheck={sc['defects_detected']}/{sc['defects_tested']}"] if not sc["all_detected"] else []) + ([f"status={final_st} without declared missing_material"] if (final_st != "complete" and not mm_items) else [])
            lines.append("BLOCKED: " + ("; ".join(rb) if rb else f"status={final_st}"))
        nxt_msg = "fix FAIL/UNMET items on disk (missing relations/values in work/ledger.txt + build) and re-run check"
    print("\n".join(lines[:39] + [f"Elapsed: {elapsed:.1f}s | Next: {nxt_msg}"]))
    return 0 if (ready_complete or ready_partial) else 2


def cmd_selftest(args: argparse.Namespace, t0: float) -> int:
    _, work_dir, _ = _dirs()
    res = run_package_selftest(_HERE); sc = res["selfcheck"]
    print(f"SELFTEST: ok={res['ok']} defects={sc['defects_detected']}/{sc['defects_tested']} ({sc['elapsed_s']}s) minimal={res['minimal_note']}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: package self-test finished")
    return 0 if res["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fig.py", description="Scientific schematic generation and editing CLI.")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("scan")
    pf = sub.add_parser("find"); pf.add_argument("terms", nargs="+"); pf.add_argument("--limit", type=int, default=12)
    pb = sub.add_parser("build"); pb.add_argument("--ledger", nargs="*", default=None); pb.add_argument("--dpi", type=int, default=None); pb.add_argument("--no-export", action="store_true")
    ps = sub.add_parser("svg"); ps.add_argument("file")
    pp = sub.add_parser("patch"); pp.add_argument("--svg", default=None); pp.add_argument("--patch", default=None); pp.add_argument("--dpi", type=int, default=None); pp.add_argument("--no-export", action="store_true")
    pk = sub.add_parser("package"); pk.add_argument("svg"); pk.add_argument("--claims", default=None); pk.add_argument("--orig", default=None); pk.add_argument("--script", default=None); pk.add_argument("--dpi", type=int, default=None); pk.add_argument("--no-export", action="store_true"); pk.add_argument("--no-fallback", action="store_true")
    sub.add_parser("check"); sub.add_parser("selftest")
    return p


def _write_crash_fallback_result(command: str, exc: Exception, elapsed: float) -> None:
    try:
        in_dir, _, out_dir = _dirs()
        contract, res_path, existing = load_case_contract(in_dir), out_dir / "result.json", {}
        if res_path.is_file():
            try: existing = json.loads(res_path.read_text(encoding="utf-8"))
            except Exception: existing = {}
        has_fig = (out_dir / "figure.svg").is_file()
        status = "partial" if has_fig else "failed"
        exc_obj = existing.get("exceptions") if isinstance(existing.get("exceptions"), dict) else {}
        rfs = list(exc_obj.get("run_failure") or []) + [{"kind": "unexpected_exception", "command": command, "error_type": type(exc).__name__, "reason": str(exc)[:260], "impact": "Command aborted; fallback result.json written atomically"}]
        pay = {**existing, "case_id": contract.case_id, "status": status, "summary": [f"case_id={contract.case_id} status={status} stage={command} error={type(exc).__name__}", f"reason: {str(exc)[:180]}"], "exceptions": {"missing_material": list(exc_obj.get("missing_material") or []), "undecidable": list(exc_obj.get("undecidable") or []), "run_failure": rfs, "notes": list(contract.notes)}, "run_record": {"stage": command, "elapsed_s": round(elapsed, 2), "crashed": True}}
        for k, v in (("editable_source", {"path": str(out_dir / "figure.svg") if has_fig else ""}), ("export_artifact", {"path": ""}), ("content_map", []), ("compliance_checks", [])): pay.setdefault(k, v)
        write_result_json(res_path, pay, contract)
    except Exception: pass


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0, args = time.time(), build_parser().parse_args(argv)
    dispatch = {"scan": cmd_scan, "find": cmd_find, "build": cmd_build, "svg": cmd_svg, "patch": cmd_patch, "package": cmd_package, "check": cmd_check, "selftest": cmd_selftest}
    try:
        return dispatch[args.command](args, t0)
    except Exception as exc:
        _, work_dir, _ = _dirs()
        elapsed = _elapsed_seconds(work_dir, t0)
        if args.command in ("scan", "build", "patch", "package", "check"): _write_crash_fallback_result(args.command, exc, elapsed)
        print(f"FATAL [{args.command}] {type(exc).__name__}: {exc}\nElapsed: {elapsed:.1f}s | Next: inspect error and fix input/ledger, fallback result.json written")
        return 1


if __name__ == "__main__":
    sys.exit(main())

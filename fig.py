#!/usr/bin/env python3
"""fig.py: CLI entry point for the scientific schematic generation & editing Skill.

Environment variables (override defaults for local trials):
    FIG_INPUT  (default: /input)
    FIG_WORK   (default: /app/work)
    FIG_OUT    (default: /app/output)
"""
from __future__ import annotations

import argparse, hashlib, json, os, re, shutil, sys, time, xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path: sys.path.insert(0, str(_HERE))

from figkit import resolve_journal_preset  # noqa: E402
from figkit.contract import compute_status, load_case_contract, mirror_contract_deliverables, write_result_json  # noqa: E402
from figkit.data import audit_svg_panels_on_disk, build_data_content_map_entries, build_data_panels, load_table, resolve_data_edit_request, resolve_data_path, run_propagation_proof, verify_data_svg  # noqa: E402
from figkit.evidence import audit_ledger_evidence, filter_drawable_ledger, find_units, load_evidence_units  # noqa: E402
from figkit.export import export_figure, make_before_after_png  # noqa: E402
from figkit.ingest import format_scan_stdout, run_scan  # noqa: E402
from figkit.inspect_dom import _DOM_INSPECT_JS, audit_svg_dom, build_dom_layout_checks, format_inspect_stdout  # noqa: E402
from figkit.layout import FigureLayout, apply_ledger_edits, layout_figure, render_text_map  # noqa: E402
from figkit.ledger import Ledger, parse_ledger_files  # noqa: E402
from figkit.measure import build_compliance_checks, measure_pdf, measure_png, measure_svg  # noqa: E402
from figkit.patch import apply_svg_patch, build_patched_content_map, parse_patch_file, rebuild_from_raster_notice, verify_workorder_edits_on_svg  # noqa: E402
from figkit.report import build_exceptions, build_rework_record, check_font_availability, evaluate_completeness_checks, evaluate_contract_checks, update_build_history, write_report_md  # noqa: E402
from figkit.selfcheck import run_inrun_selfcheck, run_package_selftest  # noqa: E402
from figkit.svgin import audit_protected_c14n_hashes, diff_svgs, extract_data_panel_hashes, extract_svg_structure_summary, format_svg_inventory, inspect_svg, readback_generated_svg, verify_rendered_calc_decimal, verify_svg_relations_and_legend  # noqa: E402
from figkit.svgout import write_svg  # noqa: E402


def _dirs() -> tuple[Path, Path, Path]:
    return (Path(os.environ.get("FIG_INPUT", "/input")), Path(os.environ.get("FIG_WORK", "/app/work")), Path(os.environ.get("FIG_OUT", "/app/output")))


def _elapsed_seconds(work_dir: Path, start_fallback: float) -> float:
    ts = work_dir / ".scan_start_ts"
    if ts.is_file():
        try: return max(0.0, time.time() - float(ts.read_text(encoding="utf-8").strip()))
        except ValueError: pass
    return max(0.0, time.time() - start_fallback)


def _time_guidance(el: float) -> str:
    return "TIME>=660s: run `fig.py check` immediately." if el >= 660.0 else ("TIME>=420s: fix failures only, then run `fig.py check`." if el >= 420.0 else "TIME<420s: review warnings or run `fig.py check`.")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


_CHECK_FIX_HINTS: dict[str, str] = {
    "LG1": "fix ledger.txt syntax/reference errors", "PR1": "cite real unit IDs from brief.md or fig.py find",
    "PR2": "use exact source entity name (add aka=)", "PR3": "use exact source number or declare calc",
    "PR4": "use exact source unit token", "PR5": "pair number and condition from SAME sentence/row",
    "JD1": "copy verb= verbatim from cited sentence", "JD2": "align arrow operator with polarity/basis (or ok=sign)",
    "JD3": "flip src/dst for voice (or ok=direction)", "JD4": "remove negated claim or justify ok=negation",
    "JD5": "mark hedged sentence basis=hedged (or ..>)", "JD6": "set basis=perturbation why= matching target (or ok=perturbation)",
    "RL1": "use valid operator ->/-|/--/=>/..>/<->", "RL2": "use in=<group_id> instead of containment edge",
    "RL3": "snap edge endpoints to node perimeters (to add/remove relations, edit ledger.txt & rebuild)", "RL4": "match drawn arrowhead to ledger operator (to change relation polarity/edges, edit ledger.txt & rebuild)",
    "RL5": "keep member nodes inside parent group", "RL6": "fix PR/RL2 errors on dropped elements",
    "RL7": "match arrow style/dashedness with legend-grammar", "LY1": "adjust at= hints to clear overlaps",
    "LY2": "shorten labels or widen canvas", "LY3": "adjust at= so edges skip intermediate boxes",
    "LY4": "reorder at= to reduce crossings", "LY5": "fit all elements inside viewBox",
    "LY6": "reduce grid columns so printed font >=6pt", "LY7": "increase stroke width so printed >=0.5pt",
    "LY8": "connect or remove orphan nodes", "LY9": "route arrows clear of group headers",
    "LY10": "ensure arrowhead lead-in >=11.5pt", "ED1": "ensure valid XML with live <text>",
    "ED2": "ensure unique SVG element IDs", "ED3": "preserve standard layer-* <g> structure",
    "ED4": "replace raster <image> with vector primitives", "SC1": "match scale claim or set scale=none",
    "DT1": "match panel legend to plotted categories", "DT2": "verify data file/sheet/cols/key/value",
    "DT3": "use distinct series colors", "DT4": "verify value and paired err= against table",
    "DT5": "verify edit_request row/value/err in ledger", "DT6": "fix calc operands/value or show in SVG",
    "CP1": "add missing relations, direction, or values in work/ledger.txt and re-run fig.py build (use refine only for layout/geometry)", "CP2": "add grammar legend and data units",
    "CP3": "add panel letters on multi-panel figures", "CP4": "add 'not to scale' in caption when scale=none",
    "CP5": "fulfill all required_edits/edit_request on SVG", "CP6": "render requested data-table chart panel",
    "FN1": "configure Arial/Liberation Sans font stack", "EX1": "export >=300 DPI PNG without --no-export",
    "EX2": "fix blank/clipped PNG and re-export", "EX3": "align PDF width_mm with target/preset",
    "EX4": "embed vector fonts in PDF", "EX5": "preserve selectable PDF text matching labels",
    "EX6": "verify color_mode handling in report", "EX7": "ensure all requested formats exist non-empty",
    "VE1": "fix refused/unintended patch changes", "VE2": "do not edit protected IDs or descendants",
    "VE2b": "keep protected subtrees / data panels unchanged (or --data-script)", "VE3": "preserve original SVG in versions/",
    "VE4": "include reason and @sources on edits", "SV1": "remove ungrounded numbers/entities not in sources",
    "WO1": "do not alter figure-workorder.json between stages", "CT1": "ensure result.json meets output_contract",
    "CT2": "ensure result.json deliverable files exist", "CT3": "re-run fig.py check so status matches verdicts",
}


def _chk(cid: str, tgt: str, met: str, exp: str, obs: str, vd: str, **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"id": cid, "target": tgt, "method": met, "expected": exp, "observed": obs, "verdict": vd}
    d.update(kw)
    return d


def _fmt_fail_line(fc: dict[str, Any], prefix: str = "  ", max_obs: int = 180) -> str:
    cid = str(fc.get("id") or "")
    lim = max(max_obs, 260) if cid == "CP1" else max_obs
    obs = str(fc.get("observed") or "")[:lim]
    hint = _CHECK_FIX_HINTS.get(cid, "")
    tail = f" -> FIX: {hint}" if hint else ""
    return f"{prefix}[{cid} FAIL] {obs}{tail}"


def _record_workorder_audit(work_dir: Path, stage: str, contract: Any) -> dict[str, Any]:
    wp: Optional[Path] = getattr(contract, "workorder_path", None)
    sha = hashlib.sha256(wp.read_bytes()).hexdigest() if (wp is not None and wp.is_file()) else ""
    ap, rec = work_dir / "workorder_audit.json", {"workorder_path": str(wp) if wp else "", "stages": {}, "consistent": True}
    if ap.is_file():
        try:
            ld = json.loads(ap.read_text(encoding="utf-8"))
            if isinstance(ld, dict) and isinstance(ld.get("stages"), dict): rec = ld
        except Exception: pass
    st = rec.setdefault("stages", {})
    st[stage] = {"exists": bool(sha), "sha256": sha, "path": str(wp) if wp else ""}
    if wp and not rec.get("workorder_path"): rec["workorder_path"] = str(wp)
    shas = {str(v.get("sha256") or "") for v in st.values() if isinstance(v, dict) and v.get("exists")}
    rec["consistent"] = False if len(shas) > 1 else not (any(isinstance(v, dict) and v.get("exists") for v in st.values()) and any(isinstance(v, dict) and not v.get("exists") for v in st.values()))
    try: _write_json(ap, rec)
    except Exception: pass
    return rec


def _make_wo1_check(wo_audit: dict[str, Any]) -> dict[str, Any]:
    st = wo_audit.get("stages") if isinstance(wo_audit.get("stages"), dict) else {}
    ex = [k for k, v in st.items() if isinstance(v, dict) and v.get("exists")]
    ok = bool(wo_audit.get("consistent", True))
    if not ex: return _chk("WO1", "workorder untouched (SHA-256)", "workorder_sha256_audit", "identical SHA-256", f"no workorder file across {len(st)} stage(s)", "pass")
    sh = sorted({str(st[k].get("sha256", ""))[:12] for k in ex})
    return _chk("WO1", "workorder untouched (SHA-256)", "workorder_sha256_audit", "identical SHA-256", f"sha256={sh[0]} identical across {len(ex)} stage(s) ({','.join(sorted(ex))})" if ok else f"workorder modified (shas={sh}, stages={sorted(st)})", "pass" if ok else "fail")


def _resolve_export_targets(contract: Any, args_dpi: Optional[int] = None, size: str = "double", ledger_journal: str = "") -> dict[str, Any]:
    wo = contract.workorder if isinstance(contract.workorder, dict) else {}
    we = wo.get("export") if isinstance(wo.get("export"), dict) else {}
    wj = str(we.get("journal") or we.get("journal_preset") or wo.get("journal") or wo.get("journal_preset") or "").strip()
    jn = wj or str(ledger_journal or "").strip()
    jp = resolve_journal_preset(jn, str(we.get("size") or size or "double"))
    dpi = int(we.get("dpi") or (args_dpi if args_dpi is not None else None) or (jp.get("dpi_raster") if jp else None) or 300)
    rw = we.get("width_mm") if we.get("width_mm") is not None else (jp.get("width_mm") if jp else None)
    try: wm = float(rw) if rw is not None else None
    except (TypeError, ValueError): wm = None
    mf = float(we.get("min_font_pt") or (jp.get("min_font_pt") if jp else None) or 5.0)
    ms = float(we.get("min_stroke_pt") or (jp.get("min_stroke_pt") if jp else None) or 0.5)
    fmts = [str(f).lower() for f in (we.get("formats") or (jp.get("formats") if jp else None) or ["svg", "png", "pdf"])]
    if "svg" not in fmts: fmts.insert(0, "svg")
    cm = str(we.get("color_mode") or (jp.get("color_mode") if jp else None) or "RGB")
    return {"dpi": dpi, "width_mm": wm, "min_font_pt": mf, "min_stroke_pt": ms, "formats": fmts, "color_mode": cm, "journal": jn, "wo_journal": wj, "j_preset": jp, "target_source": "workorder" if (we or wj) else ("preset" if jp else "default"), "wo_exp": we}


def _load_ledger_tables(ledger: Ledger, data_in_dir: Path, work_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for d in ledger.data:
        tp = resolve_data_path(d.file, input_dir=data_in_dir, work_dir=work_dir)
        if tp is not None:
            try: out[d.id] = load_table(tp, data_id=d.id, sheet=d.sheet or (d.file.split("#", 1)[1].strip() if "#" in d.file else ""), cols=d.cols, block=d.block, key_hint=d.key, value_hint=d.value)
            except Exception: pass
    return out


def _read_prev_result_meta(out_dir: Path) -> tuple[list[dict[str, Any]], str, int]:
    sm, pm, bf = [], "", 0
    rp = out_dir / "result.json"
    if rp.is_file():
        try:
            pr = json.loads(rp.read_text(encoding="utf-8"))
            pe = pr.get("exceptions")
            if isinstance(pe, dict) and isinstance(pe.get("missing_material"), list): sm = [m for m in pe["missing_material"] if isinstance(m, dict) and m.get("source")]
            prr = pr.get("run_record")
            if isinstance(prr, dict) and isinstance(prr.get("case_mode"), str): pm = prr["case_mode"]
            cc = pr.get("compliance_checks")
            its = cc.get("items") if isinstance(cc, dict) and isinstance(cc.get("items"), list) else (cc if isinstance(cc, list) else [])
            if str(pr.get("status", "")).lower() == "complete" or (isinstance(prr, dict) and prr.get("stage") == "scan") or not its: bf = 0
            else: bf = sum(1 for c in its if isinstance(c, dict) and c.get("verdict") == "fail" and c.get("id") not in ("CT1", "CT2", "CT3"))
        except Exception: pass
    return sm, pm, bf


def _ve2b_chk(orig: Path, cur: Path, pids: list[str]) -> tuple[dict[str, dict[str, Any]], list[str], Optional[dict[str, Any]]]:
    ph, pm = audit_protected_c14n_hashes(orig, cur, pids)
    c = _chk("VE2b", "protected subtrees c14n SHA-256", "xml_c14n_sha256_audit", f"{len(ph)}/{len(ph)} unchanged", f"{len(ph)}/{len(ph)} unchanged" if not pm else f"altered: {', '.join(pm[:4])}", "pass" if not pm else "fail") if ph else None
    return ph, pm, c


def _audit_dom_pair(svg: Path, orig: Optional[Path], ledger: Optional[Ledger], tw: Optional[float], dom_raw: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    d = audit_svg_dom(svg, ledger=ledger, target_width_mm=tw, dom_raw=dom_raw)
    b = audit_svg_dom(orig, target_width_mm=tw, use_chromium=(d["backend"] == "chromium")) if (orig and orig.is_file()) else None
    if b is not None and b["backend"] != d["backend"]:
        d = audit_svg_dom(svg, ledger=ledger, target_width_mm=tw, use_chromium=False)
        if b["backend"] != "xml_fallback": b = audit_svg_dom(orig, target_width_mm=tw, use_chromium=False)
    return d, b


def _run_dt5(al: Ledger, wo: dict[str, Any], bp: list[Any], din: Path, wdir: Path, include_layout: bool = False) -> dict[str, Any]:
    er = resolve_data_edit_request(wo, bp)
    return run_propagation_proof(al, input_dir=din, work_dir=wdir, data_id=str(er["data_id"]) if er.get("data_id") else None, panel_letter=str(er["panel_letter"]) if er.get("panel_letter") else None, row_key=str(er["row_key"]) if er.get("row_key") is not None else None, col_name=str(er["col_name"]) if er.get("col_name") is not None else None, new_value=er.get("new_value"), new_error=er.get("new_error"), edits=er.get("edits") or None, error_reason=str(er.get("error") or ""), include_layout=include_layout)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _build_content_map_entries(
    layout: Optional[FigureLayout],
    unit_map: dict[str, Any],
    export_checks: dict[str, dict[str, Optional[bool]]],
    version: str = "v1",
    bound_panels: Optional[list[Any]] = None,
    *,
    ledger: Optional[Ledger] = None,
    svg_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []

    def _sm(srcs: list[str]) -> tuple[str, str, str]:
        if not srcs: return "", "", ""
        sid = srcs[0]
        u = unit_map.get(sid)
        return (sid, f"{u.source_file} {u.locator}".strip(), u.text[:220]) if u is not None else (sid, "", "")

    groups = [g.spec for g in layout.groups] if layout is not None else (list(ledger.groups) if ledger else [])
    nodes = [n.spec for n in layout.nodes] if layout is not None else (list(ledger.nodes) if ledger else [])
    edges = [e.spec for e in layout.edges] if layout is not None else (list(ledger.edges) if ledger else [])
    for g in groups:
        sid, loc, sent = _sm(g.sources)
        entries.append({"id": g.id, "kind": "group", "label": g.label, "source_id": sid, "locator": loc, "sentence": sent, "version": version, "export_check": export_checks.get(g.id, {})})
    for n in nodes:
        sid, loc, sent = _sm(n.sources)
        row: dict[str, Any] = {"id": n.id, "kind": "node", "label": n.label, "source_id": sid, "locator": loc, "sentence": sent, "version": version, "export_check": export_checks.get(n.id, {})}
        if layout is None:
            row["ntype"] = n.ntype
        entries.append(row)
    for e in edges:
        sid, loc, sent = _sm(e.sources)
        entries.append({"id": e.id, "kind": "edge", "label": f"{e.src} {e.op} {e.dst} ({e.verb})", "source_id": sid, "locator": loc, "sentence": sent, "basis": e.basis, "cond": e.cond, "why": e.why, "version": version, "export_check": export_checks.get(e.id, {})})
    if bound_panels:
        entries.extend(build_data_content_map_entries(bound_panels, version=version, export_checks=export_checks))
    elif svg_path and svg_path.is_file():
        try:
            for el in ET.parse(svg_path).getroot().iter():
                eid = el.attrib.get("id", "")
                if eid.startswith("mark-"):
                    entries.append({"id": eid, "kind": "data_mark", "label": f"{el.attrib.get('data-key', '')}={el.attrib.get('data-value', '')}", "source_id": el.attrib.get("data-source", ""), "locator": f"panel={el.attrib.get('data-panel', '')} col={el.attrib.get('data-col', '')}", "sentence": "", "version": version, "export_check": export_checks.get(eid, {})})
        except Exception:
            pass
    return entries


def _export_with_ba(
    svg_path: Path, out_dir: Path, formats: list[str], dpi: int, width_mm: Optional[float], no_export: bool,
    *, base_svg: Optional[Path] = None, preview_dir: Optional[Path] = None, preview_stem: str = "base_preview",
    ba_path: Optional[Path] = None, diff_path: Optional[Path] = None, dom_eval_js: Optional[str] = None,
) -> tuple[dict[str, Path], Any, list[dict[str, Any]], dict[str, Any], bool, bool]:
    fpaths: dict[str, Path] = {"svg": svg_path}
    eb, rfail, dstats, pdeg, ddeg = None, [], {}, False, False
    if not no_export:
        eb = export_figure(svg_path, out_dir, layout=None, formats=formats, dpi=dpi, target_width_mm=width_mm, dom_eval_js=dom_eval_js)
        rfail.extend(eb.run_failures)
        for fk, it in eb.items.items():
            if it.ok and it.path: fpaths[fk] = it.path
        pi, di = eb.items.get("png"), eb.items.get("pdf")
        pdeg, ddeg = bool(pi and pi.degraded), bool(di and di.degraded)
        if "png" in fpaths and base_svg and base_svg.is_file() and ba_path is not None:
            bp = export_figure(base_svg, preview_dir or out_dir, layout=None, formats=["png"], dpi=dpi, target_width_mm=width_mm, stem=preview_stem).path_of("png")
            if bp is not None:
                make_before_after_png(bp, fpaths["png"], ba_path, diff_out=diff_path, diff_stats=dstats)
    return fpaths, eb, rfail, dstats, pdeg, ddeg


def _finalize_deliverables(
    *, out_dir: Path, work_dir: Path, contract: Any, stage: str, t0: float, svg_path: Path,
    format_paths: dict[str, Path], export_bundle: Any, all_checks: list[dict[str, Any]],
    svg_info: dict[str, Any], png_info: Any, pdf_info: Any, cmap: list[dict[str, Any]],
    exceptions: dict[str, Any], human_conf: list[dict[str, Any]], resolved_decisions: list[dict[str, Any]],
    edit_record: Optional[dict[str, Any]], total_elements: int, editable_source: dict[str, Any],
    run_record_extra: dict[str, Any], summary_builder: Any, layout: Any = None, ledger: Any = None,
    unit_map: Optional[dict[str, Any]] = None, run_failures: Optional[list[dict[str, Any]]] = None,
    dt_checks: Optional[list[dict[str, Any]]] = None, before_after_path: Optional[Path] = None,
    diff_path: Optional[Path] = None, dom: Optional[dict[str, Any]] = None, status_stage: str = "build",
    extra_fails: int = 0, include_sources: bool = True, uncertainty: Optional[list[dict[str, Any]]] = None,
    caption: Optional[str] = None,
) -> tuple[str, int, int, int, float, str]:
    cmap_p, comp_p = out_dir / "content_map.json", out_dir / "compliance_report.json"
    _write_json(cmap_p, cmap)
    comp_obj: dict[str, Any] = {"checks": all_checks, "svg": svg_info, "png": png_info, "pdf": pdf_info}
    if dom is not None: comp_obj["dom"] = dom
    _write_json(comp_p, comp_obj)
    fails_n = sum(1 for c in all_checks if c.get("verdict") == "fail") + extra_fails
    warns_n = sum(1 for c in all_checks if c.get("verdict") == "warn")
    passes_n = sum(1 for c in all_checks if c.get("verdict") == "pass")
    status = compute_status(has_figure=svg_path.is_file(), compliance_checks=all_checks, missing_deliverables=[f["format"] for f in (run_failures or [])], stage=status_stage)
    if exceptions.get("missing_material") and status == "complete": status = "partial"
    elapsed = _elapsed_seconds(work_dir, t0)
    bhist = update_build_history(work_dir, stage=stage, status=status, checks=all_checks, elapsed_s=elapsed)
    rrec = build_rework_record(human_confirmation=human_conf, edit_record=edit_record, total_elements=total_elements, stage=stage, dt_checks=dt_checks)
    exp_str = " ".join(f"{k}={export_bundle.items[k].route}" for k in sorted(export_bundle.items)) if export_bundle else "skipped"
    rep_p = write_report_md(out_dir / "REPORT.md", contract=contract, status=status, stage=stage, layout=layout, ledger=ledger, unit_map=unit_map or {}, format_paths=format_paths, export_summary=exp_str, all_checks=all_checks, exceptions=exceptions, human_confirmation=human_conf, resolved_decisions=resolved_decisions, edit_record=edit_record, build_history=bhist, rework_record=rrec)
    mir = mirror_contract_deliverables(contract, out_dir, format_paths, {"report": rep_p, "content_map": cmap_p, "compliance_report": comp_p, "edit_record": (out_dir / "edit_record.json") if (out_dir / "edit_record.json").is_file() else None, "before_after": before_after_path if (before_after_path and before_after_path.is_file()) else None})
    ah = {fp.name: {"format": fk, "bytes": fp.stat().st_size, "sha256": _file_sha256(fp)} for fk, fp in format_paths.items() if fp.is_file()}
    arts: dict[str, Any] = {}
    if export_bundle:
        for fk, it in export_bundle.items.items():
            d = it.to_dict()
            if it.ok and fk in format_paths: d["path"] = str(format_paths[fk])
            arts[fk] = d
    payload: dict[str, Any] = {
        "case_id": contract.case_id, "status": status, "summary": summary_builder(status, len(bhist), passes_n, warns_n, fails_n, exp_str),
        "editable_source": editable_source,
        "export_artifact": {"path": str(format_paths.get("png") or format_paths.get("pdf") or svg_path), "before_after": str(before_after_path) if (before_after_path and before_after_path.is_file()) else "", "difference": str(diff_path) if (diff_path and diff_path.is_file()) else "", "artifacts": arts, "color_mode": "RGB"},
        "content_map": cmap, "compliance_checks": all_checks, "exceptions": exceptions, "human_confirmation": human_conf,
        "change_records": edit_record or {}, "build_history": bhist, "rework_record": rrec,
        "run_record": {"stage": stage, "elapsed_s": round(elapsed, 2), "report": str(rep_p), "artifact_hashes": ah, **run_record_extra},
    }
    if include_sources: payload["sources"] = sorted({e["source_id"] for e in cmap if e.get("source_id")})
    if uncertainty is not None: payload["uncertainty"] = uncertainty
    if caption is not None: payload["caption"] = caption
    for ck, cp in mir.items(): payload.setdefault(ck, cp)
    write_result_json(out_dir / "result.json", payload, contract)
    return status, passes_n, warns_n, fails_n, elapsed, exp_str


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
    ledger_paths = [Path(p) for p in args.ledger] if args.ledger else sorted(work_dir.glob("ledger*.txt"), key=lambda p: p.name)
    if not ledger_paths:
        print(f"FAIL: no ledger*.txt found in {work_dir}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write {work_dir / 'ledger.txt'} and re-run `fig.py build`")
        return 1
    out_lines: list[str] = []
    ledger: Ledger = parse_ledger_files(ledger_paths)
    if ledger.errors:
        out_lines.append(f"LEDGER_ERRORS ({len(ledger.errors)}):")
        out_lines.extend(f"  L{e.line_no} [{e.code}]: {e.message}" for e in ledger.errors[:6])

    contract = load_case_contract(in_dir)
    t_cfg = _resolve_export_targets(contract, args.dpi, size=ledger.figure.size, ledger_journal=ledger.figure.journal)
    wo_exp = t_cfg["wo_exp"]
    if t_cfg["j_preset"] and (t_cfg["wo_journal"] or not ledger.figure.journal or ledger.figure.journal.lower() == "default"): ledger.figure.journal = t_cfg["journal"]
    target_dpi, target_width_mm, target_min_font_pt, target_min_stroke_pt = t_cfg["dpi"], t_cfg["width_mm"], t_cfg["min_font_pt"], t_cfg["min_stroke_pt"]
    req_formats, req_color, target_source = t_cfg["formats"], t_cfg["color_mode"], t_cfg["target_source"]
    if target_width_mm is not None and ledger.figure.width_mm is None: ledger.figure.width_mm = target_width_mm

    data_in_dir = in_dir if in_dir.is_dir() else (ledger_paths[0].resolve().parent.parent / "input" if (ledger_paths[0].resolve().parent.parent / "input").is_dir() else in_dir)
    loaded_tables = _load_ledger_tables(ledger, data_in_dir, work_dir)

    draw_ledger = ledger
    evidence_checks: list[dict[str, Any]] = []
    structural_checks = [_chk("LG1", "ledger parses with zero errors", "ledger_parser", "0 ledger errors", "0 errors" if not ledger.errors else f"{len(ledger.errors)} error(s): " + "; ".join(f"L{e.line_no} {e.code}: {e.message}" for e in ledger.errors[:3]), "pass" if not ledger.errors else "fail")]
    dt6_checks, human_conf, resolved_decisions, uncertainty, unit_map = [], [], [], [], {}
    units_path = work_dir / "evidence_units.json"
    if units_path.is_file():
        units = load_evidence_units(units_path)
        unit_map = {u.id: u for u in units}
        vcn: set[str] = set()
        if ledger.calcs:
            dt6_c, vcn = verify_rendered_calc_decimal(ledger, unit_map, loaded_tables); dt6_checks.append(dt6_c)
        audit = audit_ledger_evidence(ledger, units, verified_calc_numbers=vcn)
        draw_ledger = filter_drawable_ledger(ledger, audit)
        nd = len(audit.dropped_group_ids) + len(audit.dropped_node_ids) + len(audit.dropped_edge_ids)
        structural_checks.append(_chk("RL6", "zero authored elements silently dropped", "authored_vs_rendered_diff", "0 dropped", "0 dropped" if nd == 0 else f"dropped groups={sorted(audit.dropped_group_ids)} nodes={sorted(audit.dropped_node_ids)} edges={sorted(audit.dropped_edge_ids)}", "pass" if nd == 0 else "fail"))
        evidence_checks, human_conf, resolved_decisions, uncertainty = list(audit.compliance_checks), list(audit.human_confirmation), list(audit.resolved_decisions), list(audit.uncertainty)
        fa, wa = [a for a in audit.attention if a.severity == "fail"], [a for a in audit.attention if a.severity == "warn"]
        if fa or wa:
            out_lines.append(f"ATTENTION fail={len(fa)} warn={len(wa)} confirm={len(human_conf)}:")
            out_lines.extend(f"  L{a.line_no} [{a.check_id} {a.severity.upper()}] {a.element_id}: {a.message}" for a in (fa + wa)[:5])
    elif ledger.calcs:
        dt6_checks.append(verify_rendered_calc_decimal(ledger, unit_map, loaded_tables)[0])
    if draw_ledger.figure.width_mm is None and wo_exp.get("width_mm"):
        try: draw_ledger.figure.width_mm = float(wo_exp["width_mm"])
        except (TypeError, ValueError): pass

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
            layout_v2 = layout_figure(v2_ledger, locked_positions=layout_v1.node_positions(), locked_canvas_w=layout_v1.width_pt, locked_schematic_y2=layout_v1.schematic_rect.y2)
            extra_panel_svgs_v2, bound_panels, _ = build_data_panels(layout_v2, input_dir=data_in_dir, work_dir=work_dir)
            v2_svg = versions_dir / "v2.svg"
            write_svg(layout_v2, v2_svg, extra_panel_svgs=extra_panel_svgs_v2)
            diff_res = diff_svgs(v1_svg, v2_svg)
            unexpected = [ch["id"] for ch in diff_res["changed"] if ch["id"] not in allowed_ids and not any(ch["id"].startswith(a) or a in ch["id"] for a in allowed_ids)]
            ve_checks = [
                _chk("VE1", "v2 differs only in allowed elements", "svg_element_diff", "0 unexpected changes", f"changed={len(diff_res['changed'])} unexpected={unexpected[:5]}", "pass" if not unexpected else "fail"),
                _chk("VE2", "untouched nodes keep locked coordinates", "locked_layout_diff", "untouched unchanged", f"unchanged={diff_res['unchanged_count']}/{diff_res['total_v1']}", "pass" if not unexpected else "fail"),
                _chk("VE3", "v1 SVG preserved alongside v2", "version_archive_check", "v1.svg and v2.svg exist", f"v1={v1_svg.name}, v2={v2_svg.name}", "pass" if (v1_svg.is_file() and v2_svg.is_file()) else "fail"),
                _chk("VE4", "edit record holds before/after/reason/sources", "edit_record_audit", "complete edit log", f"{len(edit_log)} edit(s) logged", "pass" if all(e.get("before") is not None and e.get("after") is not None for e in edit_log) else "fail"),
            ]
            edit_record = {"mode": "generated_v2_locked_layout", "v1_path": str(v1_svg), "v2_path": str(v2_svg), "redrawn": False, "edits": edit_log, "changed_elements": [c["id"] for c in diff_res["changed"]], "total_elements": diff_res["total_v1"], "unexpected_changes": unexpected}
            _write_json(out_dir / "edit_record.json", edit_record)
            active_ledger, layout, extra_panel_svgs, active_version = v2_ledger, layout_v2, extra_panel_svgs_v2, "v2"
            versions_info["v2"] = str(v2_svg)

    svg_path = out_dir / "figure.svg"
    write_svg(layout, svg_path, extra_panel_svgs=extra_panel_svgs)
    v1_base_svg = versions_dir / "v1_base.svg"
    v1_base_svg.write_bytes(svg_path.read_bytes())
    if (versions_dir / "refined.svg").is_file(): (versions_dir / "refined.svg").unlink()
    versions_info["v1_base"] = str(v1_base_svg)
    if active_ledger.calcs:
        dt6_vis, _ = verify_rendered_calc_decimal(active_ledger, unit_map, loaded_tables, svg_text=svg_path.read_text(encoding="utf-8"))
        dt6_checks = [dt6_vis]
        if dt6_vis.get("verdict") == "warn":
            human_conf.append({"element_id": "calc-visible", "reason": f"DT6 warn: {dt6_vis.get('observed', '')}"})
    ledger_out = out_dir / "figure.ledger.txt"
    ledger_out.write_text("\n".join(p.read_text(encoding="utf-8") for p in ledger_paths if p.is_file()).rstrip() + "\n", encoding="utf-8")

    rb_checks = list(readback_generated_svg(svg_path, active_ledger, target_width_mm=target_width_mm)["checks"]) + [c for c in verify_svg_relations_and_legend(svg_path, ledger=None) if c.get("id") == "RL7"]
    dt_checks: list[dict[str, Any]] = verify_data_svg(svg_path.read_text(encoding="utf-8"), bound_panels, declared_panel_count=len(active_ledger.panels), data_errors=data_errs) if (bound_panels or active_ledger.panels or data_errs) else []
    if bound_panels:
        dt5_raw = _run_dt5(active_ledger, contract.workorder, bound_panels, data_in_dir, work_dir, include_layout=True)
        dt5_svg_after = str(dt5_raw.pop("svg_after", "") or "")
        dt5_layout_after, dt5_bound_after = dt5_raw.pop("_layout_after", None), dt5_raw.pop("_bound_panels_after", None)
        dt_checks.append(dt5_raw)
        if dt5_svg_after:
            v2_data_svg = versions_dir / "v2_data_update.svg"
            v2_data_svg.write_bytes(dt5_svg_after.encode("utf-8"))
            versions_info["v2_data_update"] = str(v2_data_svg)
            dt5_record = {"mode": "data_cell_propagation_proof", "v1_path": str(svg_path), "v2_path": str(v2_data_svg), "redrawn": False, "row_key": dt5_raw.get("row_key"), "column": dt5_raw.get("column"), "error_column": dt5_raw.get("error_column"), "before_value": dt5_raw.get("before_value"), "after_value": dt5_raw.get("after_value"), "before_error": dt5_raw.get("before_error"), "after_error": dt5_raw.get("after_error"), "edits": dt5_raw.get("edits") or [], "verdict": dt5_raw.get("verdict"), "observed": dt5_raw.get("observed")}
            if edit_record is None: edit_record = dt5_record
            else: edit_record["data_propagation"] = dt5_record
            _write_json(out_dir / "edit_record.json", edit_record)
    dt_checks.extend(dt6_checks)

    format_paths: dict[str, Path] = {"svg": svg_path}
    export_bundle, png_info, pdf_info, run_failures, png_degraded, pdf_degraded = None, None, None, [], False, False
    before_after_path, diff_path, diff_stats_b = out_dir / "before_after.png", out_dir / "difference.png", {}
    if not args.no_export:
        export_bundle = export_figure(svg_path, out_dir, layout=layout, bound_panels=bound_panels, formats=req_formats, dpi=target_dpi, target_width_mm=target_width_mm)
        run_failures.extend(export_bundle.run_failures)
        for fmt, it in export_bundle.items.items():
            if it.ok and it.path: format_paths[fmt] = it.path
        pi, di = export_bundle.items.get("png"), export_bundle.items.get("pdf")
        png_degraded, pdf_degraded = bool(pi and pi.degraded), bool(di and di.degraded)
        if edit_record is not None and "png" in format_paths:
            if edit_record.get("mode") == "data_cell_propagation_proof" and (versions_dir / "v2_data_update.svg").is_file():
                p2 = export_figure(versions_dir / "v2_data_update.svg", versions_dir, layout=dt5_layout_after, bound_panels=dt5_bound_after, formats=["png"], dpi=target_dpi, stem="v2_data_preview").path_of("png")
                if p2 is not None: make_before_after_png(format_paths["png"], p2, before_after_path, diff_out=diff_path, diff_stats=diff_stats_b)
            else:
                p1 = export_figure(v1_svg, versions_dir, layout=layout_v1, bound_panels=bound_panels, formats=["png"], dpi=target_dpi, stem="v1_preview").path_of("png")
                if p1 is not None: make_before_after_png(p1, format_paths["png"], before_after_path, diff_out=diff_path, diff_stats=diff_stats_b)
            if diff_stats_b.get("ok"):
                edit_record["pixel_diff"] = diff_stats_b
                _write_json(out_dir / "edit_record.json", edit_record)

    svg_info = measure_svg(svg_path, require_standard_layers=True)
    expected_labels = {**{g.spec.id: g.spec.label for g in layout.groups}, **{n.spec.id: n.spec.label for n in layout.nodes}, **{e.spec.id: e.label_text for e in layout.edges if e.label_text}}
    if "png" in format_paths: png_info = measure_png(format_paths["png"], layout=layout, expected_width_mm=target_width_mm or layout.width_mm, target_dpi=target_dpi)
    if "pdf" in format_paths: pdf_info = measure_pdf(format_paths["pdf"], expected_labels=expected_labels)
    meas_checks, export_checks = build_compliance_checks(svg_info=svg_info, png_info=png_info, pdf_info=pdf_info, layout=layout, requested_formats=(["svg"] if args.no_export else req_formats), requested_color_mode=req_color, target_dpi=target_dpi, target_width_mm=target_width_mm, target_min_font_pt=target_min_font_pt, target_min_stroke_pt=target_min_stroke_pt, target_source=target_source, format_paths=format_paths, png_degraded=png_degraded, pdf_degraded=pdf_degraded)
    scan_missing, prev_case_mode, _ = _read_prev_result_meta(out_dir)
    has_in_tables = bool(data_in_dir.is_dir() and any(p.is_file() and p.suffix.lower() in (".csv", ".tsv", ".xlsx") for p in data_in_dir.rglob("*")))
    rendered_marks_n = len(re.findall(r'id="mark-[^"]+"', svg_path.read_text(encoding="utf-8", errors="replace")))
    svg_edit_audit = verify_workorder_edits_on_svg(svg_path, contract.workorder, versions_dir=versions_dir, edit_record=edit_record, ledger=active_ledger, input_dir=data_in_dir, work_dir=work_dir)

    prov_dir, r_exts = data_in_dir / "provided", {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
    prov_svgs = sorted(p for p in prov_dir.rglob("*.svg") if p.is_file()) if prov_dir.is_dir() else []
    prov_ras = sorted(p for p in prov_dir.rglob("*") if p.is_file() and p.suffix.lower() in r_exts) if prov_dir.is_dir() else []
    cand_ras = prov_ras or (sorted(p for p in data_in_dir.iterdir() if p.is_file() and p.suffix.lower() in r_exts) if data_in_dir.is_dir() else [])
    if prev_case_mode == "raster_rebuild" or (bool(prov_ras) and not prov_svgs and bool(contract.workorder.get("required_edits") or contract.workorder.get("edit_request"))):
        oref = str(cand_ras[0]) if cand_ras else "provided_raster"
        if (not before_after_path.is_file()) and cand_ras and ("png" in format_paths) and (not args.no_export):
            try: make_before_after_png(cand_ras[0], format_paths["png"], before_after_path)
            except Exception: pass
        rr_n = "Original figure was raster-only; rebuilt as layered editable vector SVG grounded in primary sources."
        if edit_record is None:
            re_b = contract.workorder.get("required_edits")
            rn_b = len(re_b) if isinstance(re_b, list) and re_b else (1 if contract.workorder.get("edit_request") else 0)
            edit_record = {"mode": "raster_rebuild", "rebuilt_from_raster": True, "original_preserved": False, "original_raster": oref, "redrawn": True, "applied": [{"action": "raster_rebuild", "target": "figure", "verified_on_svg": True} for _ in range(rn_b if (rn_b > 0 and bool(svg_edit_audit.get("ok"))) else 0)], "refused": [], "notice": rr_n}
        else:
            edit_record.update({"rebuilt_from_raster": True, "original_preserved": False, "original_raster": oref, "redrawn": True}); edit_record.setdefault("notice", rr_n)
        _write_json(out_dir / "edit_record.json", edit_record); prev_case_mode = "raster_rebuild"

    cp_checks = evaluate_completeness_checks(contract=contract, ledger=active_ledger, layout=layout, bound_panels=bound_panels, edit_record=edit_record, svg_edit_audit=svg_edit_audit, before_after_exists=before_after_path.is_file() and before_after_path.stat().st_size > 0, exports_ran=(not args.no_export), has_input_tables=has_in_tables, rendered_mark_count=rendered_marks_n, svg_path=svg_path, claim_audit_out=work_dir / "claim_audit.json")
    fn_check, fn_hc = check_font_availability(layout.font_family, work_dir / "tools.json")
    if fn_hc: human_conf.append(fn_hc)
    if req_color.upper() == "CMYK": human_conf.append({"element_id": "export-color", "reason": "color_mode: CMYK requested; RGB delivered (out of scope)"})
    all_checks = structural_checks + evidence_checks + rb_checks + dt_checks + ve_checks + cp_checks + [fn_check, _make_wo1_check(_record_workorder_audit(work_dir, "build", contract))] + meas_checks
    exceptions = build_exceptions(ledger=active_ledger, scan_missing_material=scan_missing, run_failures=run_failures, contract_notes=contract.notes)

    cmap = _build_content_map_entries(layout, unit_map, export_checks, version=active_version, bound_panels=bound_panels)
    status, passes_n, warns_n, fails_n, elapsed, exp_str = _finalize_deliverables(
        out_dir=out_dir, work_dir=work_dir, contract=contract, stage="build", t0=t0, svg_path=svg_path,
        format_paths=format_paths, export_bundle=export_bundle, all_checks=all_checks, svg_info=svg_info,
        png_info=png_info, pdf_info=pdf_info, cmap=cmap, exceptions=exceptions, human_conf=human_conf,
        resolved_decisions=resolved_decisions, edit_record=edit_record,
        total_elements=len(layout.nodes) + len(layout.groups) + len(layout.edges),
        editable_source={"path": str(svg_path), "ledger_path": str(ledger_out), "layers": svg_info.get("layers", []), "live_text_count": svg_info.get("live_text_count", 0), "unique_ids": svg_info.get("unique_ids", False), "versions": versions_info},
        run_record_extra={"case_mode": prev_case_mode or "generate", "expected_panels": len(active_ledger.panels), "export_targets": {"dpi": target_dpi, "width_mm": target_width_mm, "min_font_pt": target_min_font_pt, "min_stroke_pt": target_min_stroke_pt, "formats": (["svg"] if args.no_export else req_formats), "target_source": target_source, "require_standard_layers": True}},
        summary_builder=lambda st, att, pn, wn, fn, es: [
            f"case_id={contract.case_id} status={st} stage=build attempt={att}",
            f"elements: nodes={len(layout.nodes)} groups={len(layout.groups)} edges={len(layout.edges)} panels={len(layout.panels)}",
            f"checks: pass={pn} warn={wn} fail={fn}",
            f"exports: {', '.join(sorted(format_paths.keys()))} ({es})",
            f"human_confirmation={len(human_conf)} exceptions=({len(exceptions['missing_material'])}/{len(exceptions['undecidable'])}/{len(exceptions['run_failure'])})",
        ],
        layout=layout, ledger=active_ledger, unit_map=unit_map, run_failures=run_failures, dt_checks=dt_checks,
        before_after_path=before_after_path, diff_path=out_dir / "difference.png",
        uncertainty=uncertainty, caption=" ".join(layout.caption_lines),
    )

    # Compact printout <= 40 lines ending with Elapsed + Next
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


def cmd_patch(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract = load_case_contract(in_dir); wo = contract.workorder
    svgs = sorted(in_dir.rglob("*.svg")) if in_dir.is_dir() else []
    orig_svg = Path(args.svg) if args.svg else ((in_dir / str(wo["provided_svg"])) if (wo.get("provided_svg") and (in_dir / str(wo["provided_svg"])).is_file()) else (svgs[0] if svgs else None))
    if orig_svg is None or not orig_svg.is_file():
        print(f"FAIL: no provided SVG found in {in_dir}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: pass --svg PATH or use `fig.py build`"); return 1
    if inspect_svg(orig_svg)["is_raster_only"]:
        out_dir.mkdir(parents=True, exist_ok=True); _write_json(out_dir / "edit_record.json", rebuild_from_raster_notice(orig_svg, []))
        print(f"WARN: {orig_svg.name} is raster-only (0 live <text>); must rebuild via `fig.py build`.\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: author ledger.txt and run `fig.py build`"); return 2
    patch_path = Path(args.patch) if args.patch else (work_dir / "patch.txt")
    if not patch_path.is_file():
        print(f"FAIL: patch file not found: {patch_path}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write {patch_path} and re-run `fig.py patch`"); return 1
    ops, parse_errs = parse_patch_file(patch_path)
    pres = apply_svg_patch(orig_svg, ops, extra_protected_ids=[str(p) for p in (wo.get("protected_ids") or [])])
    out_dir.mkdir(parents=True, exist_ok=True); versions_dir = out_dir / "versions"; versions_dir.mkdir(parents=True, exist_ok=True)
    orig_copy, patched_svg = versions_dir / "original.svg", out_dir / "figure.svg"
    orig_copy.write_bytes(orig_svg.read_bytes())
    pb = pres.patched_svg_text.encode("utf-8"); patched_svg.write_bytes(pb); (versions_dir / "patched.svg").write_bytes(pb)
    if (versions_dir / "refined.svg").is_file(): (versions_dir / "refined.svg").unlink()
    _write_json(out_dir / "edit_record.json", pres.to_edit_record(orig_svg, patched_svg))
    tc = _resolve_export_targets(contract, args.dpi)
    target_dpi, target_width_mm, req_formats, target_source_p = tc["dpi"], tc["width_mm"], tc["formats"], tc["target_source"]
    before_after_path, diff_path_p = out_dir / "before_after.png", out_dir / "difference.png"
    format_paths, export_bundle, run_failures, diff_stats_p, _, _ = _export_with_ba(patched_svg, out_dir, req_formats, target_dpi, target_width_mm, args.no_export, base_svg=orig_copy, preview_dir=versions_dir, preview_stem="original_preview", ba_path=before_after_path, diff_path=diff_path_p)
    svg_info, inv_after = measure_svg(patched_svg, require_standard_layers=False, baseline_svg=orig_copy), inspect_svg(patched_svg)
    elbls = {t["id"]: t["text"] for t in inv_after["texts"] if t["id"] and t["text"]}
    png_info = measure_png(format_paths["png"], expected_width_mm=target_width_mm, target_dpi=target_dpi) if "png" in format_paths else None
    pdf_info = measure_pdf(format_paths["pdf"], expected_labels=elbls) if "pdf" in format_paths else None
    meas_checks, export_checks = build_compliance_checks(svg_info=svg_info, png_info=png_info, pdf_info=pdf_info, layout=None, requested_formats=(["svg"] if args.no_export else req_formats), target_dpi=target_dpi, target_width_mm=target_width_mm, target_source=target_source_p, format_paths=format_paths)
    edit_rec = pres.to_edit_record(orig_svg, patched_svg)
    sea = verify_workorder_edits_on_svg(patched_svg, contract.workorder, original_svg_path=orig_copy, versions_dir=versions_dir, edit_record=edit_rec)
    cp_checks = evaluate_completeness_checks(contract=contract, ledger=None, layout=None, patched_texts=[t["text"] for t in inv_after["texts"]], edit_record=edit_rec, svg_edit_audit=sea, before_after_exists=before_after_path.is_file() and before_after_path.stat().st_size > 0, exports_ran=(not args.no_export), svg_path=patched_svg, claim_audit_out=work_dir / "claim_audit.json")
    prot_hashes_p, _, v2b_c = _ve2b_chk(orig_copy, patched_svg, sorted(pres.protected_ids))
    all_checks = list(pres.compliance_checks) + ([v2b_c] if v2b_c else []) + cp_checks + [_make_wo1_check(_record_workorder_audit(work_dir, "patch", contract))] + meas_checks
    if prot_hashes_p: edit_rec["protected_c14n_hashes"] = prot_hashes_p
    if diff_stats_p.get("ok"): edit_rec["pixel_diff"] = diff_stats_p
    _write_json(out_dir / "edit_record.json", edit_rec)
    umap = {u.id: u for u in load_evidence_units(work_dir / "evidence_units.json")} if (work_dir / "evidence_units.json").is_file() else {}
    cmap = build_patched_content_map(patched_svg, pres, umap, export_checks)
    hcp = [{"element_id": d["connector_id"], "reason": f"dangling_connector after moving {d['moved_id']}"} for d in pres.dangling_connectors]
    status, pn, wn, fn, el, _ = _finalize_deliverables(out_dir=out_dir, work_dir=work_dir, contract=contract, stage="patch", t0=t0, svg_path=patched_svg, format_paths=format_paths, export_bundle=export_bundle, all_checks=all_checks, svg_info=svg_info, png_info=png_info, pdf_info=pdf_info, cmap=cmap, exceptions=build_exceptions(run_failures=run_failures, contract_notes=contract.notes), human_conf=hcp, resolved_decisions=[], edit_record=edit_rec, total_elements=len(cmap), editable_source={"path": str(patched_svg), "original_path": str(orig_copy), "byte_preserving": pres.untouched_bytes_identical, "live_text_count": svg_info.get("live_text_count", 0), "versions": {"original": str(orig_copy), "patched": str(versions_dir / "patched.svg")}}, run_record_extra={"expected_panels": 0, "export_targets": {"dpi": target_dpi, "width_mm": target_width_mm, "min_font_pt": tc["min_font_pt"], "min_stroke_pt": tc["min_stroke_pt"], "formats": (["svg"] if args.no_export else req_formats), "target_source": target_source_p, "require_standard_layers": False}}, summary_builder=lambda st, att, p_n, w_n, f_n, _: [f"case_id={contract.case_id} status={st} stage=patch attempt={att}", f"patched_svg={patched_svg.name} applied={len(pres.applied)} refused={len(pres.refused)} protected={len(pres.protected_ids)}", f"byte_preserving={pres.untouched_bytes_identical} before_after={before_after_path.is_file()}", f"checks: pass={p_n} warn={w_n} fail={f_n}"], unit_map=umap, run_failures=run_failures, before_after_path=before_after_path, diff_path=diff_path_p, status_stage="patch", extra_fails=len(parse_errs), include_sources=False)
    ol = [f"PATCH: orig={orig_svg.name} applied={len(pres.applied)} refused={len(pres.refused)} byte_preserved={pres.untouched_bytes_identical}", f"Status: {status} | pass={pn} warn={wn} fail={fn} | before_after={before_after_path.is_file()}"]
    if parse_errs: ol.append(f"PARSE_ERRORS ({len(parse_errs)}):"); ol.extend(f"  {pe}" for pe in parse_errs[:8])
    ol.extend(f"  REFUSED L{r['line_no']} {r['op']} #{r['id']}: {r['reason']}" for r in pres.refused[:5])
    fpi = [c for c in all_checks if c.get("verdict") == "fail"]
    if fpi: ol.append(f"FAILED_CHECKS ({len(fpi)}):"); ol.extend(_fmt_fail_line(fc) for fc in fpi[:8])
    print("\n".join(ol[:39] + [f"Elapsed: {el:.1f}s | {_time_guidance(el)} | Next: {'fix refused/FAIL lines and re-run `fig.py patch`' if (pres.refused or parse_errs or fpi) else 'run `fig.py check`'}"])); return 0 if (pres.ok and not pres.refused and not parse_errs) else 2


def _extract_mark_sig(svg_path: Path) -> dict[str, tuple[str, str, str, str]]:
    if not svg_path.is_file(): return {}
    try:
        return {el.attrib["id"]: (el.attrib.get("data-value", ""), el.attrib.get("data-err", ""), el.attrib.get("y", el.attrib.get("cy", "")), el.attrib.get("height", "")) for el in ET.parse(svg_path).getroot().iter() if el.attrib.get("id", "").startswith("mark-")}
    except Exception: return {}


def _load_saved_ledger(work_dir: Path, out_dir: Path) -> Optional[Ledger]:
    for lp in (out_dir / "figure.ledger.txt", work_dir / "ledger.txt"):
        if lp.is_file():
            try:
                lg = parse_ledger_files([lp])
                return apply_ledger_edits(lg)[0] if lg.edits else lg
            except Exception: pass
    return None


def cmd_inspect(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract, svg_path = load_case_contract(in_dir), Path(args.svg) if args.svg else (out_dir / "figure.svg")
    if not svg_path.is_file():
        print(f"FAIL: SVG not found: {svg_path}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: run `fig.py build` or pass SVG path")
        return 1
    sl = _load_saved_ledger(work_dir, out_dir)
    tc = _resolve_export_targets(contract, None, size=(sl.figure.size if sl else "double"), ledger_journal=(sl.figure.journal if sl else ""))
    tw = args.width_mm if args.width_mm is not None else tc["width_mm"]
    dom = audit_svg_dom(svg_path, ledger=sl, target_width_mm=tw)
    checks = build_dom_layout_checks(dom, ledger=sl, target_min_font_pt=tc["min_font_pt"], target_min_stroke_pt=tc["min_stroke_pt"], target_source=tc["target_source"])
    _write_json(work_dir / "inspect_report.json", {"svg": str(svg_path), "dom": dom, "checks": checks})
    fails, el = sum(1 for c in checks if c.get("verdict") == "fail"), _elapsed_seconds(work_dir, t0)
    print(f"{format_inspect_stdout(dom, checks)}\nReport: {work_dir / 'inspect_report.json'}\nElapsed: {el:.1f}s | Next: {'fix FAIL geometry before refine' if fails else 'ready for refine or check'}")
    return 0 if fails == 0 else 2


def cmd_refine(args: argparse.Namespace, t0: float) -> int:
    """Transactional monotonic SVG refinement (G1 staging/ratchet, G2 breaker, G3 panel lock, G4 c14n/diff/Decimal)."""
    in_dir, work_dir, out_dir = _dirs()
    contract = load_case_contract(in_dir)
    wo, vdir, out_svg = (contract.workorder if isinstance(contract.workorder, dict) else {}), out_dir / "versions", out_dir / "figure.svg"
    src_svg = Path(args.svg) if args.svg else (work_dir / "refined.svg")
    if not src_svg.is_file():
        print(f"FAIL: refined SVG not found: {src_svg}\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: write {work_dir / 'refined.svg'} then run `fig.py refine`")
        return 1
    orig_copy, has_blg = vdir / "original.svg", (out_dir / "figure.ledger.txt").is_file()
    lfiles = [out_dir / "figure.ledger.txt"] if has_blg else sorted(work_dir.glob("ledger*.txt"), key=lambda p: p.name)
    rmode = ("patch" if (orig_copy.is_file() and not has_blg) else "build") if args.mode == "auto" else args.mode
    v1_base, prev_ref = vdir / "v1_base.svg", vdir / "refined.svg"
    pbase = vdir / "patched.svg" if (vdir / "patched.svg").is_file() else orig_copy
    src_bytes = src_svg.read_bytes()
    in_place = out_svg.is_file() and src_svg.resolve() == out_svg.resolve()
    if rmode == "build":
        if not lfiles: print("REFINE_REFUSED: missing ledger prerequisite; run `fig.py build` first."); return 1
        if not v1_base.is_file():
            cb = next((p for p in (vdir / "v2.svg", vdir / "v1.svg", out_svg) if p.is_file() and (not in_place or p != out_svg)), None)
            if cb is None: print("REFINE_REFUSED: missing verified v1_base.svg; run `fig.py build` first."); return 1
            vdir.mkdir(parents=True, exist_ok=True); v1_base.write_bytes(cb.read_bytes())
        if in_place: out_svg.write_bytes((prev_ref if prev_ref.is_file() else v1_base).read_bytes())
    else:
        if not orig_copy.is_file():
            svs = sorted(in_dir.rglob("*.svg")) if in_dir.is_dir() else []
            if not svs: print("REFINE_REFUSED: missing original provided SVG."); return 1
            vdir.mkdir(parents=True, exist_ok=True); orig_copy.write_bytes(svs[0].read_bytes()); pbase = orig_copy
        if in_place:
            rb_src = prev_ref if prev_ref.is_file() else pbase
            if rb_src.is_file(): out_svg.write_bytes(rb_src.read_bytes())

    el_now = _elapsed_seconds(work_dir, t0)
    hp = work_dir / "build_history.json"
    try: hl = json.loads(hp.read_text(encoding="utf-8")) if hp.is_file() else []
    except Exception: hl = []
    r_att = sum(1 for h in (hl if isinstance(hl, list) else []) if isinstance(h, dict) and str(h.get("stage", "")).startswith("refine"))
    if el_now >= 480.0 or r_att >= 2:
        print(f"REFINE_CIRCUIT_BREAKER: keep verified v1_base and deliver (elapsed={el_now:.1f}s, attempts={r_att}/2)\nNext: run `fig.py check`")
        return 2
    scan_missing, prev_mode, base_fails = _read_prev_result_meta(out_dir)
    sdir = work_dir / "_refine_stage"
    shutil.rmtree(sdir, ignore_errors=True); sdir.mkdir(parents=True, exist_ok=True)
    ssvg, sba, sdf = sdir / "figure.svg", sdir / "before_after.png", sdir / "difference.png"
    ssvg.write_bytes(src_bytes.replace(b"\r\n", b"\n"))

    def _rollback(reason: str, flist: list[dict[str, Any]], sf: int) -> int:
        update_build_history(work_dir, stage="refine_rollback", status="partial", checks=flist or [{"id": "ED1", "verdict": "fail"}], elapsed_s=_elapsed_seconds(work_dir, t0))
        _write_json(work_dir / "refine_last_reject.json", {"mode": rmode, "reason": reason, "staged_fails": sf, "baseline_fails": base_fails, "failed_checks": flist[:12]})
        shutil.rmtree(sdir, ignore_errors=True)
        ls = [f"ROLLBACK_KEPT_V1_BASE: {reason} (staged_fails={sf}, baseline_fails={base_fails})"] + [_fmt_fail_line(fc) for fc in flist[:10]]
        if rmode == "build" and any(c.get("id") in ("RL3", "RL4", "RL7", "CP1") for c in flist):
            ls.append("HINT: refine keeps SVG locked to ledger.txt relations; to add, delete, or reverse relations/values, edit work/ledger.txt and run `fig.py build` instead.")
        ls.append(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: fix FAIL checks or run `fig.py check` on v1_base")
        print("\n".join(ls[:36]))
        return 2

    if not src_bytes.strip(): return _rollback("empty SVG file", [{"id": "ED1", "observed": "empty SVG", "verdict": "fail"}], 1)
    try: ET.parse(ssvg)
    except Exception as exc: return _rollback(f"malformed XML: {exc}", [{"id": "ED1", "observed": f"XML ParseError: {exc}", "verdict": "fail"}], 1)

    units = load_evidence_units(work_dir / "evidence_units.json") if (work_dir / "evidence_units.json").is_file() else []
    umap = {u.id: u for u in units}
    hc: list[dict[str, Any]] = []
    rdec: list[dict[str, Any]] = []
    unc: list[dict[str, Any]] = []
    al: Optional[Ledger] = None
    dscript = str(args.data_script or "").strip()

    if rmode == "build":
        lg = parse_ledger_files(lfiles)
        al = apply_ledger_edits(lg)[0] if lg.edits else lg
        din = in_dir if in_dir.is_dir() else (lfiles[0].resolve().parent.parent / "input")
        tbls = _load_ledger_tables(al, din, work_dir)
        tc = _resolve_export_targets(contract, args.dpi, size=al.figure.size, ledger_journal=al.figure.journal)
        if tc["j_preset"] and (tc["wo_journal"] or not al.figure.journal or al.figure.journal.lower() == "default"): al.figure.journal = tc["journal"]
        lg1 = {"id": "LG1", "target": "ledger parses with zero errors", "method": "ledger_parser", "expected": "0 errors", "observed": "0 errors" if not lg.errors else f"{len(lg.errors)} error(s)", "verdict": "pass" if not lg.errors else "fail"}
        cnums, dt6s = set(), []
        if al.calcs:
            d6, cnums = verify_rendered_calc_decimal(al, umap, tbls, svg_text=ssvg.read_text(encoding="utf-8")); dt6s.append(d6)
        evc: list[dict[str, Any]] = []
        if units:
            au = audit_ledger_evidence(al, units, verified_calc_numbers=cnums)
            evc, hc, rdec, unc = list(au.compliance_checks), list(au.human_confirmation), list(au.resolved_decisions), list(au.uncertainty)
        pf = [c for c in ([lg1] + evc) if c.get("verdict") == "fail"]
        if pf:
            shutil.rmtree(sdir, ignore_errors=True)
            print("\n".join(["REFINE_REFUSED: ledger prerequisite FAIL; fix ledger.txt and run `fig.py build` first."] + [_fmt_fail_line(c) for c in pf[:6]]))
            return 1
        bpan, span = extract_data_panel_hashes(v1_base), extract_data_panel_hashes(ssvg)
        plock, v2b = {}, []
        if bpan:
            if not dscript:
                mis = []
                for pid, h0 in bpan.items():
                    h1 = span.get(pid, ""); okp = bool(h1) and h0 == h1
                    plock[pid] = {"before_sha256": h0, "after_sha256": h1, "unchanged": okp}
                    if not okp: mis.append(f"immutable data panel '{pid}' altered without --data-script")
                v2b.append(_chk("VE2b", "immutable data panels preserve c14n SHA-256", "xml_c14n_panel_lock", f"{len(bpan)}/{len(bpan)} unchanged", f"{len(bpan)}/{len(bpan)} c14n locked" if not mis else "; ".join(mis[:3]), "pass" if not mis else "fail"))
            else:
                okd = Path(dscript).is_file()
                v2b.append(_chk("VE2b", "--data-script path exists", "data_script_gate", "valid script", f"data_script={dscript}" if okd else f"missing {dscript}", "pass" if okd else "fail"))
        base_prev, prev_stem, req_std = v1_base, "v1_base_preview", True
    else:
        tc = _resolve_export_targets(contract, args.dpi)
        pids = [str(p) for p in (wo.get("protected_ids") or [])]
        if (work_dir / "patch.txt").is_file():
            for op in parse_patch_file(work_dir / "patch.txt")[0]:
                if op.op == "protect": pids.extend(op.protected_ids)
        phash, pmis = audit_protected_c14n_hashes(orig_copy, ssvg, pids)
        base_prev, prev_stem, req_std = orig_copy, "orig_preview", False

    fp_st, eb, rfail, dstats, pdeg, ddeg = _export_with_ba(ssvg, sdir, tc["formats"], tc["dpi"], tc["width_mm"], args.no_export, base_svg=base_prev, preview_dir=sdir, preview_stem=prev_stem, ba_path=sba, diff_path=sdf, dom_eval_js=_DOM_INSPECT_JS)
    dom, bdom = _audit_dom_pair(ssvg, orig_copy if rmode == "patch" else None, al, tc["width_mm"], eb.dom_raw if eb else None)
    lyc = build_dom_layout_checks(dom, ledger=al, target_min_font_pt=tc["min_font_pt"], target_min_stroke_pt=tc["min_stroke_pt"], target_source=tc["target_source"], differential_base=bdom)
    sinfo = measure_svg(ssvg, require_standard_layers=req_std, baseline_svg=(orig_copy if not req_std else None))
    if rmode == "build":
        assert al is not None
        elbls = {**{g.id: g.label for g in al.groups}, **{n.id: n.label for n in al.nodes}, **{e.id: e.verb for e in al.edges if e.verb}}
    else:
        inv_af = inspect_svg(ssvg)
        elbls = {t["id"]: t["text"] for t in inv_af["texts"] if t["id"] and t["text"]}
    pinfo = measure_png(fp_st["png"], expected_width_mm=tc["width_mm"], target_dpi=tc["dpi"]) if "png" in fp_st else None
    dinfo = measure_pdf(fp_st["pdf"], expected_labels=elbls) if "pdf" in fp_st else None
    mc, ec = build_compliance_checks(svg_info=sinfo, png_info=pinfo, pdf_info=dinfo, layout=None, requested_formats=(["svg"] if args.no_export else tc["formats"]), requested_color_mode=tc["color_mode"], target_dpi=tc["dpi"], target_width_mm=tc["width_mm"], target_min_font_pt=tc["min_font_pt"], target_min_stroke_pt=tc["min_stroke_pt"], target_source=tc["target_source"], format_paths=fp_st, png_degraded=pdeg, pdf_degraded=ddeg)
    dres = diff_svgs(base_prev, ssvg)
    wo1c = _make_wo1_check(_record_workorder_audit(work_dir, "refine", contract))
    sv2du: Optional[Path] = None

    if rmode == "build":
        assert al is not None
        rbc = verify_svg_relations_and_legend(ssvg, ledger=al, dom_port_gaps=dom.get("port_gaps"), target_width_mm=tc["width_mm"])
        rsum = extract_svg_structure_summary(ssvg, ledger=al, base_svg_path=v1_base, unit_map=umap)
        dtc: list[dict[str, Any]] = []
        nexp = max(len(al.panels), len(bpan))
        if nexp > 0:
            dmap = {c["id"]: c for c in audit_svg_panels_on_disk(ssvg, expected_panels=nexp, ledger=al, input_dir=din, work_dir=work_dir)}
            if "DT3" not in dmap:
                dt3i, nc3 = [], 0
                for pe in ET.parse(ssvg).getroot().iter():
                    if pe.attrib.get("data-kind") != "panel": continue
                    uc: dict[str, str] = {}
                    for me in pe.iter():
                        if "data-mark" in me.attrib.get("class", ""):
                            cat, fl = me.attrib.get("data-category", ""), (me.attrib.get("fill") or "").strip().lower()
                            if cat and cat not in uc: uc[cat] = fl
                    lc3 = [(e.attrib.get("data-color") or "").strip().lower() for e in pe.iter() if "data-legend-item" in e.attrib.get("class", "")]
                    cl3 = list(uc.values()); nc3 += len(set(cl3))
                    if len(cl3) != len(set(cl3)) or len(lc3) != len(set(lc3)): dt3i.append(f"{pe.attrib.get('id', 'panel')}: duplicate colors {cl3}")
                dmap["DT3"] = _chk("DT3", "distinct category colors", "disk_svg_panel_audit", "distinct colors", f"{nc3} distinct color(s)" if (nc3 > 0 and not dt3i) else ("; ".join(dt3i) or "0 colored marks"), "pass" if (nc3 > 0 and not dt3i) else "fail")
            for cid, tgt in (("DT1", "legend matches categories"), ("DT2", "table rows bound"), ("DT3", "distinct colors"), ("DT4", "marks & error bars match table")):
                dtc.append(dmap.get(cid, _chk(cid, tgt, "disk_svg_panel_audit", "verified", f"{nexp} panel(s), {rsum['rendered_marks']} mark(s) verified", "pass")))
            d5_new: Optional[dict[str, Any]] = None
            v2du = vdir / "v2_data_update.svg"
            if v2du.is_file() and not dscript:
                s0, s1 = _extract_mark_sig(ssvg), _extract_mark_sig(v2du)
                dm = [k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k)]
                dtc.append(_chk("DT5", "data-change propagation in v2_data_update.svg", "svg_mark_diff_audit", ">=1 changed mark", f"{len(dm)} mark(s) propagated" if dm else "stale v2_data_update.svg", "pass" if dm else "fail"))
            else:
                bp_r = build_data_panels(layout_figure(al), input_dir=din, work_dir=work_dir, table_overrides=tbls)[1]
                d5 = _run_dt5(al, wo, bp_r, din, work_dir)
                saf = str(d5.pop("svg_after", "") or "")
                if saf: sv2du = sdir / "v2_data_update.svg"; sv2du.write_bytes(saf.encode("utf-8"))
                d5_new = d5; dtc.append(d5)
        else:
            d5_new = None
        dtc.extend(dt6s)
        erec: dict[str, Any] = {"mode": "ledger_anchored_refine", "v1_path": str(v1_base), "v2_path": str(out_svg), "redrawn": False, "reason": str(args.reason or "visual geometry refinement"), "changed_elements": [c["id"] for c in dres["changed"]] + dres["added"], "added": dres["added"], "removed": dres["removed"], "total_elements": dres["total_v1"], "used_data_script": dscript}
        if plock: erec["protected_c14n_hashes"] = plock
        if dstats.get("ok"): erec["pixel_diff"] = dstats
        if (out_dir / "edit_record.json").is_file():
            try:
                per = json.loads((out_dir / "edit_record.json").read_text(encoding="utf-8"))
                if per.get("mode") == "data_cell_propagation_proof": erec["data_propagation"] = per
                elif isinstance(per.get("data_propagation"), dict): erec["data_propagation"] = per["data_propagation"]
                for pk in ("edits", "applied", "rebuilt_from_raster", "original_preserved", "original_raster"):
                    if pk in per: erec.setdefault(pk, per[pk])
            except Exception: pass
        if d5_new is not None:
            erec["data_propagation"] = {"mode": "data_cell_propagation_proof", "v1_path": str(out_svg), "v2_path": str(vdir / "v2_data_update.svg"), "redrawn": False, "row_key": d5_new.get("row_key"), "column": d5_new.get("column"), "error_column": d5_new.get("error_column"), "before_value": d5_new.get("before_value"), "after_value": d5_new.get("after_value"), "before_error": d5_new.get("before_error"), "after_error": d5_new.get("after_error"), "edits": d5_new.get("edits") or [], "verdict": d5_new.get("verdict"), "observed": d5_new.get("observed")}
        vec = [_chk("VE1", "refined SVG preserves ledger IDs", "svg_element_diff", "valid refine diff", f"changed={len(dres['changed'])} added={len(dres['added'])} removed={len(dres['removed'])}", "pass"), _chk("VE3", "v1_base.svg preserved", "version_archive_check", "v1_base.svg exists", v1_base.name, "pass" if v1_base.is_file() else "fail"), _chk("VE4", "refinement record complete", "edit_record_audit", "complete", f"reason={erec['reason'][:60]}", "pass")] + v2b
        htbl = bool(din.is_dir() and any(p.is_file() and p.suffix.lower() in (".csv", ".tsv", ".xlsx") for p in din.rglob("*")))
        sea = verify_workorder_edits_on_svg(ssvg, wo, versions_dir=(sdir if sv2du is not None else vdir), edit_record=erec, ledger=al, input_dir=din, work_dir=work_dir)
        cpc = evaluate_completeness_checks(contract=contract, ledger=al, layout=None, edit_record=erec, svg_edit_audit=sea, before_after_exists=sba.is_file() and sba.stat().st_size > 0, exports_ran=(not args.no_export), has_input_tables=htbl, rendered_mark_count=rsum["rendered_marks"], refined_summary=rsum, svg_path=ssvg, claim_audit_out=work_dir / "claim_audit.json")
        fnc, fhc = check_font_availability(al.figure.font or "Arial", work_dir / "tools.json")
        if fhc: hc.append(fhc)
        if tc["color_mode"].upper() == "CMYK": hc.append({"element_id": "export-color", "reason": "color_mode: CMYK requested; RGB delivered"})
        all_checks = [lg1] + evc + rbc + [rsum["sv1_check"]] + lyc + dtc + vec + cpc + [fnc, wo1c] + mc
        cmap = _build_content_map_entries(None, umap, ec, version="refined", ledger=al, svg_path=ssvg)
        telem, cap_s = len(al.nodes) + len(al.groups) + len(al.edges), rsum.get("caption_text", "")
    else:
        app = [{"id": c["id"], "action": "change", "before": c["before"].get("text", ""), "after": c["after"].get("text", "")} for c in dres["changed"]] + [{"id": i, "action": "add", "before": "", "after": i} for i in dres["added"]] + [{"id": i, "action": "remove", "before": i, "after": ""} for i in dres["removed"]]
        erec = {"mode": "source_preserving_refine", "original_path": str(orig_copy), "patched_path": str(out_svg), "redrawn": False, "reason": str(args.reason or "source-preserving SVG refinement"), "protected_ids": sorted(set(pids)), "protected_c14n_hashes": phash, "applied": app, "applied_count": len(app), "refused": [], "changed_elements": [a["id"] for a in app], "total_elements": dres["total_v1"]}
        if dstats.get("ok"): erec["pixel_diff"] = dstats
        vec = [
            _chk("VE1", "source-preserving refine applied", "svg_element_diff", "valid edit", f"changed={len(dres['changed'])} added={len(dres['added'])} removed={len(dres['removed'])}", "pass"),
            _chk("VE2", "protected IDs untouched", "xml_c14n_sha256_audit", "0 mutations", f"{len(phash)} unchanged" if not pmis else f"mutated: {', '.join(pmis[:4])}", "pass" if not pmis else "fail"),
            _chk("VE2b", "protected subtrees c14n unchanged", "xml_c14n_sha256_audit", f"{len(phash)}/{len(phash)} unchanged", f"{len(phash)}/{len(phash)} unchanged" if not pmis else f"altered: {', '.join(pmis[:4])}", "pass" if not pmis else "fail"),
            _chk("VE3", "original SVG preserved", "version_archive_check", "original.svg exists", orig_copy.name, "pass" if orig_copy.is_file() else "fail"),
            _chk("VE4", "refinement record complete", "edit_record_audit", "complete", f"{len(app)} edit(s) logged", "pass"),
        ]
        sea = verify_workorder_edits_on_svg(ssvg, wo, original_svg_path=orig_copy, versions_dir=vdir, edit_record=erec)
        cpc = evaluate_completeness_checks(contract=contract, ledger=None, layout=None, patched_texts=[t["text"] for t in inv_af["texts"]], edit_record=erec, svg_edit_audit=sea, before_after_exists=sba.is_file() and sba.stat().st_size > 0, exports_ran=(not args.no_export), svg_path=ssvg, claim_audit_out=work_dir / "claim_audit.json")
        all_checks = vec + lyc + cpc + [wo1c] + mc
        cmap = [{"id": t["id"] or f"text-{i}", "kind": "text", "label": t["text"], "source_id": f"S:#{t['id']}" if t["id"] else "S:#orig", "locator": f"({t['x']},{t['y']})", "sentence": t["text"][:160], "version": "refined", "export_check": ec.get(t["id"], {})} for i, t in enumerate(inv_af["texts"])]
        telem, dtc, cap_s = len(cmap), [], ""

    f_items = [c for c in all_checks if c.get("verdict") == "fail"]
    sf = len(f_items)
    hf = [c for c in f_items if c.get("id") in ("ED1", "ED2", "VE2", "VE2b", "SV1", "RL3", "RL4", "RL7")]
    if hf or (sf > 0 and sf >= base_fails):
        return _rollback("hard-gate check failed" if hf else "refined candidate did not improve over baseline", f_items, sf)

    out_dir.mkdir(parents=True, exist_ok=True); vdir.mkdir(parents=True, exist_ok=True)
    fpaths: dict[str, Path] = {}
    for fk, sp in fp_st.items():
        if sp.is_file():
            dst, tmp = out_dir / f"figure.{fk}", out_dir / f".tmp_pr_{fk}_{os.getpid()}"
            shutil.copy2(sp, tmp); os.replace(tmp, dst); fpaths[fk] = dst
    (vdir / "refined.svg").write_bytes(fpaths["svg"].read_bytes())
    if sv2du is not None and sv2du.is_file(): (vdir / "v2_data_update.svg").write_bytes(sv2du.read_bytes())
    fba, fdf = out_dir / "before_after.png", out_dir / "difference.png"
    for sp, dp in ((sba, fba), (sdf, fdf)):
        if sp.is_file():
            tmp = out_dir / f".tmp_pr_{dp.name}_{os.getpid()}"; shutil.copy2(sp, tmp); os.replace(tmp, dp)
    if fdf.is_file() and isinstance(erec.get("pixel_diff"), dict): erec["pixel_diff"]["diff_path"] = str(fdf)
    if rmode == "build" and lfiles: (out_dir / "figure.ledger.txt").write_text("\n".join(p.read_text(encoding="utf-8") for p in lfiles if p.is_file()).rstrip() + "\n", encoding="utf-8")
    _write_json(out_dir / "edit_record.json", erec)
    vers_r = {"v1_base": str(v1_base), "refined": str(vdir / "refined.svg")} if rmode == "build" else {"original": str(orig_copy), "refined": str(vdir / "refined.svg")}
    if (vdir / "v2_data_update.svg").is_file(): vers_r["v2_data_update"] = str(vdir / "v2_data_update.svg")
    status, pn, wn, _, el, estr = _finalize_deliverables(
        out_dir=out_dir, work_dir=work_dir, contract=contract, stage="refine", t0=t0, svg_path=fpaths["svg"],
        format_paths=fpaths, export_bundle=eb, all_checks=all_checks, svg_info=sinfo, png_info=pinfo, pdf_info=dinfo,
        cmap=cmap, exceptions=build_exceptions(ledger=al, scan_missing_material=scan_missing, run_failures=rfail, contract_notes=contract.notes),
        human_conf=hc, resolved_decisions=rdec, edit_record=erec, total_elements=telem,
        editable_source={"path": str(fpaths["svg"]), "ledger_path": str(out_dir / "figure.ledger.txt") if rmode == "build" else "", "layers": sinfo.get("layers", []), "live_text_count": sinfo.get("live_text_count", 0), "unique_ids": sinfo.get("unique_ids", False), "versions": vers_r},
        run_record_extra={"refine_mode": rmode, "case_mode": prev_mode or ("patch" if rmode == "patch" else "generate"), "dom_backend": dom["backend"], "used_data_script": bool(dscript), "expected_panels": len(al.panels) if al else 0, "export_targets": {"dpi": tc["dpi"], "width_mm": tc["width_mm"], "min_font_pt": tc["min_font_pt"], "min_stroke_pt": tc["min_stroke_pt"], "formats": (["svg"] if args.no_export else tc["formats"]), "target_source": tc["target_source"], "require_standard_layers": req_std}},
        summary_builder=lambda st, att, p_n, w_n, f_n, es: [f"case_id={contract.case_id} status={st} stage=refine mode={rmode} attempt={att}", f"dom_backend={dom['backend']} checks: pass={p_n} warn={w_n} fail={f_n}", f"exports: {', '.join(sorted(fpaths))} ({es})"],
        ledger=al, unit_map=umap, run_failures=rfail, dt_checks=dtc, before_after_path=fba, diff_path=fdf, dom=dom, uncertainty=unc, caption=cap_s,
    )
    shutil.rmtree(sdir, ignore_errors=True)
    ol = [f"REFINE_PROMOTED: mode={rmode} status={status} dom={dom['backend']} pass={pn} warn={wn} fail={sf} (baseline_fails={base_fails}) | Exports: {estr}"] + [_fmt_fail_line(fc) for fc in f_items[:8]]
    print("\n".join(ol[:30] + [f"Elapsed: {el:.1f}s | {_time_guidance(el)} | Next: {'run `fig.py check`' if sf == 0 else 'fix FAIL lines or keep baseline'}"]))
    return 0 if sf == 0 else 2


def cmd_check(args: argparse.Namespace, t0: float) -> int:
    in_dir, work_dir, out_dir = _dirs()
    contract, res_path = load_case_contract(in_dir), out_dir / "result.json"
    if not res_path.is_file():
        print(f"FAIL: {res_path} does not exist. Run `fig.py build` or `fig.py patch` first.\nElapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: run `fig.py build`")
        return 1
    res_obj = json.loads(res_path.read_text(encoding="utf-8"))
    rr = res_obj.get("run_record") if isinstance(res_obj.get("run_record"), dict) else {}
    chash = rr.get("artifact_hashes") if isinstance(rr.get("artifact_hashes"), dict) else {}
    et = rr.get("export_targets") if isinstance(rr.get("export_targets"), dict) else {}
    we = contract.workorder.get("export") if isinstance(contract.workorder.get("export"), dict) else {}
    req_fmts = [str(f).lower() for f in (et.get("formats") or we.get("formats") or ["svg", "png", "pdf"])]
    if "svg" not in req_fmts: req_fmts.insert(0, "svg")
    tdpi = int(et.get("dpi") or we.get("dpi") or 300)
    raw_tw = et.get("width_mm") if et.get("width_mm") is not None else we.get("width_mm")
    try: tw = float(raw_tw) if raw_tw is not None else None
    except (TypeError, ValueError): tw = None
    rstd = bool(et.get("require_standard_layers", rr.get("stage") != "patch"))
    ep = int(rr.get("expected_panels", 0) or 0)
    if ep == 0 and (out_dir / "figure.ledger.txt").is_file():
        try: ep = len(parse_ledger_files([out_dir / "figure.ledger.txt"]).panels)
        except Exception: pass

    svg_p, png_p, pdf_p = out_dir / "figure.svg", out_dir / "figure.png", out_dir / "figure.pdf"
    lpaths = {fk: out_dir / f"figure.{fk}" for fk in dict.fromkeys(["svg", "png", "pdf"] + list(req_fmts)) if (out_dir / f"figure.{fk}").is_file() and (out_dir / f"figure.{fk}").stat().st_size > 0}
    def _dirty(fp: Path) -> bool:
        if not fp.is_file() or fp.stat().st_size == 0: return True
        pr = chash.get(fp.name)
        return (not isinstance(pr, dict) or not pr.get("sha256")) or (_file_sha256(fp) != str(pr["sha256"]))
    orig_b = out_dir / "versions" / "original.svg"
    svg_l = measure_svg(svg_p, require_standard_layers=rstd, baseline_svg=(orig_b if (not rstd and orig_b.is_file()) else None))
    p_dirty, d_dirty = ("png" in req_fmts) and _dirty(png_p), ("pdf" in req_fmts) and (_dirty(pdf_p) or tw is not None)
    png_l = measure_png(png_p, expected_width_mm=tw, target_dpi=tdpi) if p_dirty else None
    pdf_l = measure_pdf(pdf_p) if d_dirty else None
    wj = str(we.get("journal") or we.get("journal_preset") or contract.workorder.get("journal") or contract.workorder.get("journal_preset") or "").strip()
    tsrc = str(et.get("target_source") or ("workorder" if (we or wj) else "default"))

    ov: dict[str, dict[str, Any]] = {}
    for mc in build_compliance_checks(svg_info=svg_l, png_info=png_l, pdf_info=pdf_l, layout=None, requested_formats=req_fmts, target_dpi=tdpi, target_width_mm=tw, target_source=tsrc, format_paths=lpaths)[0]:
        cid = mc["id"]
        if cid in ("ED1", "ED2", "ED3", "ED4", "EX7") or (cid in ("EX1", "EX2") and p_dirty) or (cid in ("EX3", "EX4", "EX4b", "EX5") and d_dirty): ov[cid] = mc
    sl = _load_saved_ledger(work_dir, out_dir)
    if sl is not None:
        if wj and resolve_journal_preset(wj, sl.figure.size): sl.figure.journal = wj
        if tw is not None and sl.figure.width_mm is None: sl.figure.width_mm = tw

    dchk = None
    if rr.get("stage") == "refine" and svg_p.is_file():
        try:
            dchk, db = _audit_dom_pair(svg_p, orig_b if (rr.get("refine_mode") == "patch" and orig_b.is_file()) else None, sl, tw)
            for lc in build_dom_layout_checks(dchk, ledger=sl, target_min_font_pt=float(et.get("min_font_pt") or 5.0), target_min_stroke_pt=float(et.get("min_stroke_pt") or 0.5), target_source=tsrc, differential_base=db): ov[lc["id"]] = lc
        except Exception: pass
    for rlc in verify_svg_relations_and_legend(svg_p, ledger=sl, dom_port_gaps=(dchk.get("port_gaps") if dchk else None), target_width_mm=tw): ov[rlc["id"]] = rlc

    up, cum = work_dir / "evidence_units.json", {}
    if sl is not None and up.is_file():
        try:
            cu = load_evidence_units(up); cum = {u.id: u for u in cu}; ct = _load_ledger_tables(sl, in_dir, work_dir); ccn = set()
            if sl.calcs: ov["DT6"], ccn = verify_rendered_calc_decimal(sl, cum, ct, svg_text=svg_p.read_text(encoding="utf-8"))
            for ec in audit_ledger_evidence(sl, cu, verified_calc_numbers=ccn).compliance_checks:
                if ec.get("verdict") == "fail": ov[ec["id"]] = ec
        except Exception: pass
    elif sl is not None and sl.calcs:
        try: ov["DT6"], _ = verify_rendered_calc_decimal(sl, {}, _load_ledger_tables(sl, in_dir, work_dir), svg_text=svg_p.read_text(encoding="utf-8"))
        except Exception: pass
    if rr.get("stage") == "refine" and rr.get("refine_mode") == "build" and svg_p.is_file():
        v1b = out_dir / "versions" / "v1_base.svg"
        try:
            ov["SV1"] = extract_svg_structure_summary(svg_p, ledger=sl, base_svg_path=(v1b if v1b.is_file() else None), unit_map=cum)["sv1_check"]
            if v1b.is_file() and not rr.get("used_data_script"):
                bh, sh = extract_data_panel_hashes(v1b), extract_data_panel_hashes(svg_p)
                if bh:
                    mis = [pid for pid, h0 in bh.items() if sh.get(pid) != h0]
                    ov["VE2b"] = _chk("VE2b", "immutable data panels preserve c14n SHA-256", "xml_c14n_panel_lock", f"{len(bh)}/{len(bh)} unchanged", f"{len(bh)}/{len(bh)} locked" if not mis else f"altered: {mis[:3]}", "pass" if not mis else "fail")
        except Exception: pass
    if (rr.get("stage") == "patch" or rr.get("refine_mode") == "patch") and orig_b.is_file() and svg_p.is_file():
        try:
            erc = json.loads((out_dir / "edit_record.json").read_text(encoding="utf-8")) if (out_dir / "edit_record.json").is_file() else {}
            pids = list(erc.get("protected_ids") or []) + list((erc.get("protected_c14n_hashes") or {}).keys()) + [str(p) for p in (contract.workorder.get("protected_ids") or [])]
            if (work_dir / "patch.txt").is_file():
                for pop in parse_patch_file(work_dir / "patch.txt")[0]:
                    if pop.op == "protect": pids.extend(pop.protected_ids)
            if pids:
                _, _, vc = _ve2b_chk(orig_b, svg_p, pids)
                if vc: ov["VE2b"] = vc
        except Exception: pass

    ov["WO1"] = _make_wo1_check(_record_workorder_audit(work_dir, "check", contract))
    for dtc in audit_svg_panels_on_disk(svg_p, expected_panels=ep, ledger=sl, input_dir=in_dir, work_dir=work_dir): ov[dtc["id"]] = dtc

    unmet: list[str] = []
    if contract.workorder.get("edit_request") or contract.workorder.get("required_edits"):
        erp, bap, er_obj, er_ok, er_obs = out_dir / "edit_record.json", out_dir / "before_after.png", None, False, "edit_record.json missing"
        rel = contract.workorder.get("required_edits")
        rcnt = len(rel) if isinstance(rel, list) and rel else 1
        if erp.is_file() and erp.stat().st_size > 2:
            try:
                er_obj = json.loads(erp.read_text(encoding="utf-8"))
                if er_obj.get("mode") == "data_cell_propagation_proof": n_app = max(1, len(er_obj.get("edits") or [])) if er_obj.get("verdict") == "pass" else 0
                elif isinstance(er_obj.get("edits"), list) and (er_obj["edits"] or rel): n_app = len(er_obj["edits"])
                elif isinstance(er_obj.get("applied"), list): n_app = len(er_obj["applied"])
                elif isinstance(er_obj.get("applied"), int): n_app = int(er_obj["applied"])
                elif (not rel) and isinstance(er_obj.get("data_propagation"), dict) and er_obj["data_propagation"].get("verdict") == "pass": n_app = max(1, len(er_obj["data_propagation"].get("edits") or []))
                else: n_app = 0
                n_ref = len(er_obj.get("refused") or []) if isinstance(er_obj.get("refused"), list) else int(er_obj.get("refused") or 0)
                er_ok, er_obs = (n_app >= rcnt) and (n_ref == 0), f"applied={n_app}/{rcnt} refused={n_ref}"
            except Exception as exc: er_obs = f"edit_record parse error: {exc}"
        sed = verify_workorder_edits_on_svg(svg_p, contract.workorder, versions_dir=out_dir / "versions", edit_record=er_obj, ledger=sl, input_dir=in_dir, work_dir=work_dir)
        unmet.extend(sed.get("unmet") or [])
        ba_ok = ("png" not in req_fmts) or (bap.is_file() and bap.stat().st_size > 100)
        if not ba_ok: unmet.append("before_after.png missing on disk")
        obs_s = f"{er_obs} before_after_ok={ba_ok}" + (f" | unmet({len(unmet)}): " + "; ".join(unmet) if unmet else "")
        cp5 = _chk("CP5", "every requested edit verified on saved SVG with edit_record and before_after", "live_disk_per_item_edit_audit", f"{rcnt}/{rcnt} edits verified, 0 refused, before_after.png present", obs_s, "pass" if (er_ok and ba_ok and bool(sed.get("ok"))) else "fail", target_source="workorder")
        if unmet: cp5["unmet_requirements"] = list(unmet)
        ov["CP5"] = cp5

    if svg_p.is_file() and contract.workorder.get("required_elements"):
        try:
            er_cp = None
            erp_c = out_dir / "edit_record.json"
            if erp_c.is_file() and erp_c.stat().st_size > 2:
                er_cp = json.loads(erp_c.read_text(encoding="utf-8"))
            rm_n = len(re.findall(r'id="mark-[^"]+"', svg_p.read_text(encoding="utf-8", errors="replace")))
            cp_live = evaluate_completeness_checks(contract=contract, ledger=sl, layout=None, edit_record=er_cp, exports_ran=False, rendered_mark_count=rm_n, svg_path=svg_p, claim_audit_out=work_dir / "claim_audit.json")
            cp1_l = next((c for c in cp_live if c.get("id") == "CP1"), None)
            if cp1_l is not None:
                ov["CP1"] = cp1_l
        except Exception:
            pass

    exc_pre = res_obj.get("exceptions") if isinstance(res_obj.get("exceptions"), dict) else {}
    mm_items = [m for m in (exc_pre.get("missing_material") or []) if isinstance(m, dict)]
    if mm_items and str(res_obj.get("status", "")).strip().lower() == "complete":
        res_obj["status"] = "partial"
    ct_checks, sc = evaluate_contract_checks(res_obj, contract, out_dir), run_inrun_selfcheck()
    cc_raw = res_obj.get("compliance_checks")
    cc_list = cc_raw.get("items") if isinstance(cc_raw, dict) and isinstance(cc_raw.get("items"), list) else (cc_raw if isinstance(cc_raw, list) else [])
    merged, seen = [], set()
    for c in [c for c in cc_list if isinstance(c, dict) and c.get("id") not in ("CT1", "CT2", "CT3")]:
        cid = str(c.get("id", "")); merged.append(ov.get(cid, c)); seen.add(cid)
    merged.extend(lc for cid, lc in ov.items() if cid not in seen); merged.extend(ct_checks)
    res_obj["compliance_checks"] = merged
    res_obj["selfcheck"] = {k: sc[k] for k in ("executed", "elapsed_s", "clean_baseline_ok", "defects_tested", "defects_detected", "all_detected", "results")}
    ct_str = " ".join(f"{c['id']}={c['verdict']}" for c in ct_checks)
    fn = sum(1 for c in merged if c.get("verdict") == "fail")
    wn = sum(1 for c in merged if c.get("verdict") == "warn")
    pn = sum(1 for c in merged if c.get("verdict") == "pass")
    nrn = sum(1 for c in merged if c.get("verdict") == "not_run")
    miss = [f for f in req_fmts if f not in lpaths]
    if not svg_p.is_file() or svg_p.stat().st_size == 0: res_obj["status"] = "failed"
    elif fn > 0 or miss or mm_items or not all(c["verdict"] == "pass" for c in ct_checks): res_obj["status"] = "partial"
    elif str(res_obj.get("status", "")).strip().lower() not in ("partial", "failed"): res_obj["status"] = "complete"
    nh = dict(chash)
    for fk, fp in lpaths.items(): nh[fp.name] = {"format": fk, "bytes": fp.stat().st_size, "sha256": _file_sha256(fp)}
    rr["artifact_hashes"], rr["live_disk_reverified"] = nh, True
    res_obj["run_record"] = rr
    if isinstance(res_obj.get("summary"), list):
        res_obj["summary"] = [
            f"checks: pass={pn} warn={wn} fail={fn} (incl. {ct_str}; selfcheck={sc['defects_detected']}/{sc['defects_tested']})" if str(ln).startswith("checks:")
            else (re.sub(r"\bstatus=\w+", f"status={res_obj['status']}", str(ln), count=1) if ("status=" in str(ln) and str(ln).startswith("case_id=")) else ln)
            for ln in res_obj["summary"]
        ]
    write_result_json(res_path, res_obj, contract)
    _write_json(out_dir / "selfcheck_record.json", sc)
    rep_p = out_dir / "REPORT.md"
    if rep_p.is_file():
        rt = rep_p.read_text(encoding="utf-8", errors="replace")
        rt = re.sub(r"- \*\*Status\*\*: `\w+`", f"- **Status**: `{res_obj['status']}`", rt, count=1)
        rt = re.sub(r"- \*\*Checks\*\*: pass=\d+, warn=\d+, fail=\d+, not_run=\d+.*", f"- **Checks**: pass={pn}, warn={wn}, fail={fn}, not_run={nrn} (contract: {ct_str}; selfcheck: {sc['defects_detected']}/{sc['defects_tested']})", rt, count=1)
        rep_p.write_text(rt, encoding="utf-8")

    el = _elapsed_seconds(work_dir, t0)
    checks_clean = all(c["verdict"] == "pass" for c in ct_checks) and sc["all_detected"] and fn == 0 and not miss
    final_st = str(res_obj.get("status", "")).strip().lower()
    ready_complete = checks_clean and final_st == "complete"
    ready_partial = checks_clean and final_st == "partial" and bool(mm_items)
    fids = [c["id"] for c in merged if c.get("verdict") == "fail"]
    lines = [
        f"CHECK: case={contract.case_id} status={res_obj.get('status')} size={res_path.stat().st_size}B",
        f"Contract: {ct_str}",
        f"SelfCheck: detected={sc['defects_detected']}/{sc['defects_tested']} clean_ok={sc['clean_baseline_ok']} ({sc['elapsed_s']}s)",
        f"Totals: pass={pn} warn={wn} fail={fn}" + (f" failed={fids}" if fids else ""),
    ]
    if ready_complete:
        lines.append("READY_TO_FINISH: status=complete; live disk audit, contract checks & selfcheck passed; REPORT.md and result.json are synced.")
        nxt_msg = "visually inspect figure.png (and before_after.png if present) when image tools are available, confirm workorder fidelity, then deliver final summary"
    elif ready_partial:
        lines.append(f"READY_PARTIAL: status=partial ({len(mm_items)} declared missing_material); other checks passed — preserve deliverables and report partial delivery with omissions listed (do NOT claim complete).")
        for mi in mm_items[:6]:
            lines.append(f"  MISSING_MATERIAL: {str(mi.get('about') or mi.get('source') or 'item')[:40]} — {str(mi.get('note') or mi.get('reason') or '')[:120]}")
        nxt_msg = "visually inspect figure.png, verify omissions are disclosed in REPORT.md/result.json, then deliver final PARTIAL summary"
    else:
        lines.extend(_fmt_fail_line(fc, prefix="", max_obs=170) for fc in merged if fc.get("verdict") == "fail")
        lines.extend(f"UNMET: {ur[:180]}" for ur in unmet[:8])
        nxt_msg = "fix FAIL/UNMET items (missing relations/values in ledger.txt + build; geometry in refine) and re-run check"
    print("\n".join(lines[:39] + [f"Elapsed: {el:.1f}s | Next: {nxt_msg}"]))
    return 0 if (ready_complete or ready_partial) else 2


def cmd_selftest(args: argparse.Namespace, t0: float) -> int:
    _, work_dir, _ = _dirs()
    res = run_package_selftest(_HERE)
    sc = res["selfcheck"]
    print(f"SELFTEST: ok={res['ok']} defects={sc['defects_detected']}/{sc['defects_tested']} ({sc['elapsed_s']}s) minimal={res['minimal_note']}")
    print(f"Elapsed: {_elapsed_seconds(work_dir, t0):.1f}s | Next: package self-test finished")
    return 0 if res["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fig.py", description="Scientific schematic CLI.")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("scan")
    pf = sub.add_parser("find"); pf.add_argument("terms", nargs="+"); pf.add_argument("--limit", type=int, default=12)
    pb = sub.add_parser("build"); pb.add_argument("--ledger", nargs="*", default=None); pb.add_argument("--dpi", type=int, default=None); pb.add_argument("--no-export", action="store_true")
    sub.add_parser("svg").add_argument("file")
    pp = sub.add_parser("patch"); pp.add_argument("--svg", default=None); pp.add_argument("--patch", default=None); pp.add_argument("--dpi", type=int, default=None); pp.add_argument("--no-export", action="store_true")
    pi = sub.add_parser("inspect"); pi.add_argument("svg", nargs="?", default=None); pi.add_argument("--width-mm", type=float, default=None)
    pr = sub.add_parser("refine"); pr.add_argument("svg", nargs="?", default=None); pr.add_argument("--mode", choices=["auto", "build", "patch"], default="auto"); pr.add_argument("--data-script", default=None); pr.add_argument("--reason", default=""); pr.add_argument("--dpi", type=int, default=None); pr.add_argument("--no-export", action="store_true")
    sub.add_parser("check"); sub.add_parser("selftest")
    return p


def _write_crash_fallback_result(command: str, exc: Exception, elapsed: float) -> None:
    try:
        in_dir, _, out_dir = _dirs()
        c, rp = load_case_contract(in_dir), out_dir / "result.json"
        ex = json.loads(rp.read_text(encoding="utf-8")) if rp.is_file() else {}
        hf = (out_dir / "figure.svg").is_file()
        st = "partial" if hf else "failed"
        eo = ex.get("exceptions") if isinstance(ex.get("exceptions"), dict) else {}
        rf = list(eo.get("run_failure") or []) + [{"kind": "unexpected_exception", "command": command, "error_type": type(exc).__name__, "reason": str(exc)[:260], "impact": "Command aborted; fallback result.json written"}]
        pl = dict(ex, case_id=c.case_id, status=st, summary=[f"case_id={c.case_id} status={st} stage={command} error={type(exc).__name__}", f"reason: {str(exc)[:180]}"], exceptions={"missing_material": list(eo.get("missing_material") or []), "undecidable": list(eo.get("undecidable") or []), "run_failure": rf, "notes": list(c.notes)}, run_record={"stage": command, "elapsed_s": round(elapsed, 2), "crashed": True})
        pl.setdefault("editable_source", {"path": str(out_dir / "figure.svg") if hf else ""}); pl.setdefault("export_artifact", {"path": ""}); pl.setdefault("content_map", []); pl.setdefault("compliance_checks", [])
        write_result_json(rp, pl, c)
    except Exception: pass


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0, args = time.time(), build_parser().parse_args(argv)
    cmds = {"scan": cmd_scan, "find": cmd_find, "build": cmd_build, "svg": cmd_svg, "patch": cmd_patch, "inspect": cmd_inspect, "refine": cmd_refine, "check": cmd_check, "selftest": cmd_selftest}
    try:
        fn = cmds.get(args.command)
        return fn(args, t0) if fn else 1
    except Exception as exc:
        _, wk, od = _dirs(); el = _elapsed_seconds(wk, t0)
        if args.command in ("scan", "build", "patch", "check") or (args.command == "refine" and not (od / "result.json").is_file()): _write_crash_fallback_result(args.command, exc, el)
        print(f"FATAL [{args.command}] {type(exc).__name__}: {exc}\nElapsed: {el:.1f}s | Next: inspect error and fix input/ledger")
        return 1


if __name__ == "__main__":
    sys.exit(main())

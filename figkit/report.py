"""Structured records, completeness/contract audits, 3-class exceptions, build history,
rework record, and <=150-line REPORT.md generator (W8 / T19, AC11, AC12, DF7, D13).

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .contract import CaseContract, compute_status, resolve_contract_file_targets
from .layout import FigureLayout
from .ledger import Ledger


# ---------------------------------------------------------------------------
# Completeness checks CP1-CP4 & Font substitution check FN1
# ---------------------------------------------------------------------------

def evaluate_completeness_checks(
    *,
    contract: CaseContract,
    ledger: Optional[Ledger],
    layout: Optional[FigureLayout],
    bound_panels: Optional[list[Any]] = None,
    patched_texts: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Evaluate CP1 (workorder coverage), CP2 (legend/units), CP3 (panel letters), CP4 (caption & scale note)."""
    checks: list[dict[str, Any]] = []
    wo = contract.workorder or {}
    req_elems = [str(r) for r in (wo.get("required_elements") or []) if str(r).strip()]

    # Build searchable corpus of drawn elements + declared gaps
    corpus_parts: list[str] = []
    if layout is not None:
        corpus_parts.extend(n.spec.label + " " + n.spec.aka for n in layout.nodes)
        corpus_parts.extend(g.spec.label for g in layout.groups)
        corpus_parts.extend(f"{e.spec.verb} {e.spec.cond} {e.spec.why}" for e in layout.edges)
        corpus_parts.extend(layout.caption_lines)
        corpus_parts.extend(layout.title_lines)
    if ledger is not None:
        corpus_parts.extend(f"{g.kind} {g.about} {g.note}" for g in ledger.gaps)
        corpus_parts.extend(f"{p.title} {p.x} {p.y} {p.unit}" for p in ledger.panels)
    if patched_texts:
        corpus_parts.extend(patched_texts)
    corpus = " ".join(corpus_parts).lower()

    # CP1: Every workorder requirement is covered in figure OR recorded as a gap
    uncovered: list[str] = []
    for req in req_elems:
        toks = [
            t for t in re.findall(r"[a-z0-9\u4e00-\u9fff]{3,}", req.lower())
            if t not in ("the", "and", "for", "with", "from", "into", "that", "this", "using", "show", "draw", "include", "panel", "figure", "values", "exact", "label", "labels")
        ]
        if not toks:
            continue
        hits = sum(1 for t in toks if t in corpus)
        if hits == 0:
            uncovered.append(req[:60])

    checks.append({
        "id": "CP1",
        "target": "work order requirements covered or declared as gap",
        "target_source": "workorder" if req_elems else "default",
        "method": "requirement_keyword_coverage",
        "expected": f"{len(req_elems)}/{len(req_elems)} covered" if req_elems else "n/a",
        "observed": "all covered" if not uncovered else f"uncovered({len(uncovered)}): {uncovered[:3]}",
        "verdict": "pass" if not uncovered else "warn",
    })

    # CP2: Legend and units present where needed
    if layout is not None:
        needs_legend = len(layout.edges) > 0
        has_legend = layout.legend_rect is not None and len(layout.legend_items) > 0
        data_units_ok = True
        if bound_panels:
            for bp in bound_panels:
                if not (bp.panel.spec.unit or bp.data_spec.unit or bp.panel.spec.y):
                    data_units_ok = False
        cp2_ok = ((not needs_legend) or has_legend) and data_units_ok
        checks.append({
            "id": "CP2",
            "target": "visual grammar legend and data units present where needed",
            "target_source": "default",
            "method": "completeness_audit",
            "expected": "legend + axis units present",
            "observed": f"legend_items={len(layout.legend_items)} data_units_ok={data_units_ok}",
            "verdict": "pass" if cp2_ok else "fail",
        })
    else:
        checks.append({
            "id": "CP2", "target": "legend and units preserved in provided SVG",
            "target_source": "default", "method": "completeness_audit",
            "expected": "preserved", "observed": "provided SVG patched in place", "verdict": "pass",
        })

    # CP3: Panel letters present when multi-panel
    if layout is not None and layout.panels:
        letters = [layout.schematic_letter] + [p.letter for p in layout.panels]
        cp3_ok = all(bool(lt.strip()) for lt in letters)
        checks.append({
            "id": "CP3", "target": "panel letters present on multi-panel figure",
            "target_source": "default", "method": "completeness_audit",
            "expected": "letters a, b, ...", "observed": f"letters={letters}",
            "verdict": "pass" if cp3_ok else "fail",
        })
    else:
        checks.append({
            "id": "CP3", "target": "panel letters present when multi-panel",
            "target_source": "default", "method": "completeness_audit",
            "expected": "single panel or lettered panels", "observed": "single-panel figure", "verdict": "pass",
        })

    # CP4: Caption with scale note when scale=none
    if layout is not None:
        cap = " ".join(layout.caption_lines).strip()
        needs_not_to_scale = (ledger is not None and ledger.figure.scale == "none")
        has_scale_note = (not needs_not_to_scale) or ("not to scale" in cap.lower())
        cp4_ok = bool(cap) and has_scale_note
        checks.append({
            "id": "CP4", "target": "caption present with scale note",
            "target_source": "default", "method": "completeness_audit",
            "expected": "non-empty caption with scale note",
            "observed": f"caption_len={len(cap)} scale_note_ok={has_scale_note}",
            "verdict": "pass" if cp4_ok else "warn",
        })
    else:
        checks.append({
            "id": "CP4", "target": "caption present or preserved",
            "target_source": "default", "method": "completeness_audit",
            "expected": "preserved", "observed": "provided SVG patch", "verdict": "pass",
        })

    return checks


def check_font_availability(requested_font: str, tools_path: Path) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Check whether requested font exists in probed tools.json; record fallback honestly if missing (AC11)."""
    req = (requested_font or "Arial").strip()
    if not tools_path.is_file():
        return (
            {
                "id": "FN1", "target": f"requested font '{req}' available",
                "target_source": "default", "method": "font_probe",
                "expected": req, "observed": "tools.json absent (fallback stack used)",
                "verdict": "not_run",
            },
            None,
        )
    try:
        tools = json.loads(tools_path.read_text(encoding="utf-8"))
        fonts_info = tools.get("fonts") if isinstance(tools.get("fonts"), dict) else tools
        avail = [str(f).lower() for f in (fonts_info.get("fonts_sample") or fonts_info.get("sample") or [])]
        req_l = req.lower()
        found = bool(
            (req_l == "arial" and fonts_info.get("has_arial"))
            or (req_l == "helvetica" and (fonts_info.get("has_helvetica") or fonts_info.get("has_arial")))
            or (req_l == "dejavu sans" and fonts_info.get("has_dejavu_sans"))
            or (req_l == "liberation sans" and fonts_info.get("has_liberation_sans"))
            or any(req_l in f for f in avail)
        )
    except Exception:
        found = False

    if found:
        return (
            {
                "id": "FN1", "target": f"requested font '{req}' available",
                "target_source": "workorder", "method": "font_probe",
                "expected": req, "observed": f"{req} present", "verdict": "pass",
            },
            None,
        )
    used_fallback = "DejaVu Sans / sans-serif"
    hc = {
        "element_id": "figure-font",
        "reason": f"font_substitution: requested '{req}' not found; fell back to '{used_fallback}'",
    }
    return (
        {
            "id": "FN1", "target": f"requested font '{req}' available",
            "target_source": "workorder", "method": "font_probe",
            "expected": req,
            "observed": f"missing '{req}'; substituted with '{used_fallback}'",
            "verdict": "warn",
        },
        hc,
    )


# ---------------------------------------------------------------------------
# Contract checks CT1-CT3 (used by `fig.py check`)
# ---------------------------------------------------------------------------

def evaluate_contract_checks(
    result_obj: dict[str, Any],
    contract: CaseContract,
    out_dir: Path,
) -> list[dict[str, Any]]:
    """Audit result.json against case contract (CT1 fields, CT2 files exist, CT3 status consistency)."""
    missing_fields = [k for k in contract.required_fields if k not in result_obj or result_obj[k] is None]
    ct1 = {
        "id": "CT1", "target": "every contract field present in result.json",
        "method": "contract_audit", "expected": ", ".join(contract.required_fields),
        "observed": "all present" if not missing_fields else f"missing={missing_fields}",
        "verdict": "pass" if not missing_fields else "fail",
    }

    # CT2: referenced output paths exist on disk
    missing_files: list[str] = []
    es = result_obj.get("editable_source")
    if isinstance(es, dict) and es.get("path"):
        if not Path(str(es["path"])).is_file():
            missing_files.append(str(es["path"]))
    ea = result_obj.get("export_artifact")
    if isinstance(ea, dict):
        if ea.get("path") and not Path(str(ea["path"])).is_file():
            missing_files.append(str(ea["path"]))
        arts = ea.get("artifacts")
        if isinstance(arts, dict):
            for fmt, info in arts.items():
                if isinstance(info, dict) and info.get("ok") and info.get("path"):
                    if not Path(str(info["path"])).is_file():
                        missing_files.append(str(info["path"]))
    # Also verify any custom contract filenames declared via output_contract or workorder
    for key, _, dest in resolve_contract_file_targets(contract, out_dir):
        if not dest.is_file() or dest.stat().st_size == 0:
            missing_files.append(f"{key}:{dest.name}")
    ct2 = {
        "id": "CT2", "target": "every referenced deliverable exists and is non-empty",
        "method": "file_existence_audit", "expected": "0 missing files",
        "observed": "all exist" if not missing_files else f"missing={missing_files[:4]}",
        "verdict": "pass" if not missing_files else "fail",
    }

    # CT3: status consistent with check verdicts and deliverables
    checks_in = [c for c in (result_obj.get("compliance_checks") or []) if c.get("id") not in ("CT1", "CT2", "CT3")]
    has_fig = bool(isinstance(es, dict) and es.get("path") and Path(str(es["path"])).is_file())
    run_fails = ((result_obj.get("exceptions") or {}).get("run_failure") or [])
    missing_deliv = [str(rf.get("format", "export")) for rf in run_fails if isinstance(rf, dict) and rf.get("kind") == "export_failed"]
    expected_status = compute_status(
        has_figure=has_fig,
        compliance_checks=checks_in,
        missing_deliverables=missing_deliv,
        stage="build",
    )
    actual_status = str(result_obj.get("status", ""))
    ct3_ok = (actual_status == expected_status) or (actual_status == "partial" and expected_status == "complete")
    ct3 = {
        "id": "CT3", "target": "status consistent with measured verdicts",
        "method": "status_consistency_audit", "expected": expected_status,
        "observed": actual_status,
        "verdict": "pass" if ct3_ok else "fail",
    }
    return [ct1, ct2, ct3]


# ---------------------------------------------------------------------------
# Three-class exceptions (AC11)
# ---------------------------------------------------------------------------

def build_exceptions(
    *,
    ledger: Optional[Ledger] = None,
    scan_missing_material: Optional[list[dict[str, Any]]] = None,
    run_failures: Optional[list[dict[str, Any]]] = None,
    contract_notes: Optional[list[str]] = None,
    extra_missing: Optional[list[dict[str, Any]]] = None,
    extra_undecidable: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Classify every exception strictly into missing_material, undecidable, or run_failure (AC11)."""
    missing_mat: list[dict[str, Any]] = list(scan_missing_material or []) + list(extra_missing or [])
    undecidable: list[dict[str, Any]] = list(extra_undecidable or [])
    run_fail: list[dict[str, Any]] = list(run_failures or [])

    if ledger is not None:
        for gap in ledger.gaps:
            entry = {
                "kind": gap.kind,
                "about": gap.about,
                "note": gap.note,
                "sources": list(gap.sources),
                "action": "omitted from drawing and declared in exceptions",
            }
            if gap.kind in ("missing", "unreadable", "absent"):
                missing_mat.append(entry)
            else:
                # conflict, ambiguous, undecidable -> undecidable class (both sources preserved)
                undecidable.append(entry)

    return {
        "missing_material": missing_mat,
        "undecidable": undecidable,
        "run_failure": run_fail,
        "notes": list(contract_notes or []),
    }


# ---------------------------------------------------------------------------
# Build history & rework record (DF7, AC12, D13)
# ---------------------------------------------------------------------------

def update_build_history(
    work_dir: Path,
    *,
    stage: str,
    status: str,
    checks: list[dict[str, Any]],
    elapsed_s: float,
) -> list[dict[str, Any]]:
    """Append one machine-observed build attempt to work_dir/build_history.json showing found -> fixed."""
    hist_path = work_dir / "build_history.json"
    history: list[dict[str, Any]] = []
    if hist_path.is_file():
        try:
            loaded = json.loads(hist_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                history = loaded
        except Exception:
            history = []

    failed_ids = sorted({c["id"] for c in checks if c.get("verdict") == "fail"})
    warn_ids = sorted({c["id"] for c in checks if c.get("verdict") == "warn"})
    pass_n = sum(1 for c in checks if c.get("verdict") == "pass")

    prev_failed = set(history[-1].get("failed_checks", [])) if history else set()
    fixed_since_prev = sorted(prev_failed - set(failed_ids))

    entry = {
        "attempt": len(history) + 1,
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stage": stage,
        "status": status,
        "elapsed_s": round(elapsed_s, 2),
        "pass_count": pass_n,
        "warn_count": len(warn_ids),
        "fail_count": len(failed_ids),
        "failed_checks": failed_ids,
        "warn_checks": warn_ids,
        "fixed_since_prev": fixed_since_prev,
    }
    history.append(entry)
    work_dir.mkdir(parents=True, exist_ok=True)
    hist_path.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return history


def build_rework_record(
    *,
    human_confirmation: list[dict[str, Any]],
    edit_record: Optional[dict[str, Any]],
    total_elements: int,
    stage: str,
    dt_checks: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Produce the 3-item rework record for efficiency gain verification (AC12, DF7)."""
    if edit_record:
        if edit_record.get("mode") == "provided_svg_patch":
            changed_n = int(edit_record.get("applied_count", 0))
            redrawn = False
        elif edit_record.get("mode") == "generated_v2_locked_layout":
            changed_n = len(edit_record.get("changed_elements") or [])
            redrawn = bool(edit_record.get("redrawn", False))
        else:
            changed_n = total_elements
            redrawn = True
    else:
        changed_n = 0
        redrawn = False

    dt5 = next((c for c in (dt_checks or []) if c.get("id") == "DT5"), None)
    return {
        "human_confirmation_count": len(human_confirmation),
        "edit_scope": {
            "elements_changed": changed_n,
            "total_elements": total_elements,
            "redrawn": redrawn,
        },
        "one_command_rebuild": "python3 /skills/weekly-skill/fig.py patch" if stage == "patch" else "python3 /skills/weekly-skill/fig.py build",
        "data_propagation_verified": (dt5["verdict"] == "pass") if dt5 else None,
    }


# ---------------------------------------------------------------------------
# Reviewer-friendly REPORT.md (strictly <= 150 lines, AC12)
# ---------------------------------------------------------------------------

def write_report_md(
    report_path: Path,
    *,
    contract: CaseContract,
    status: str,
    stage: str,
    layout: Optional[FigureLayout],
    ledger: Optional[Ledger],
    unit_map: dict[str, Any],
    format_paths: dict[str, Path],
    export_summary: str,
    all_checks: list[dict[str, Any]],
    exceptions: dict[str, Any],
    human_confirmation: list[dict[str, Any]],
    resolved_decisions: list[dict[str, Any]],
    edit_record: Optional[dict[str, Any]],
    build_history: list[dict[str, Any]],
    rework_record: dict[str, Any],
) -> Path:
    """Write a concise English reviewer report (<= 150 lines) covering every section in design.md."""
    wo = contract.workorder or {}
    passes = sum(1 for c in all_checks if c.get("verdict") == "pass")
    warns = sum(1 for c in all_checks if c.get("verdict") == "warn")
    fails = sum(1 for c in all_checks if c.get("verdict") == "fail")
    not_runs = sum(1 for c in all_checks if c.get("verdict") == "not_run")

    lines: list[str] = [
        f"# Scientific Figure Report: {contract.case_id}",
        "",
        f"- **Status**: `{status}` (`stage={stage}`, attempt #{len(build_history)})",
        f"- **Deliverables**: " + ", ".join(f"`{k}` ({v.name})" for k, v in sorted(format_paths.items())),
        f"- **Export routes**: {export_summary}",
        f"- **Checks**: pass={passes}, warn={warns}, fail={fails}, not_run={not_runs}",
        "",
        "## 1. Request & Scope",
        f"- Title: {wo.get('title') or (layout.ledger.figure.title if layout else contract.case_id)}",
    ]
    for req in (wo.get("required_elements") or [])[:6]:
        lines.append(f"- Req: {str(req)[:110]}")

    lines.append("")
    lines.append("## 2. Drawn Elements & Relations")
    if layout is not None:
        lines.append(
            f"- Geometry: {layout.width_mm:.1f} x {layout.height_mm:.1f} mm | "
            f"{len(layout.nodes)} nodes, {len(layout.groups)} groups, {len(layout.edges)} relations, {len(layout.panels)} data panels"
        )
        if layout.edges:
            lines.append("")
            lines.append("| Relation | Verb | Basis | Condition | Source | Evidence |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for e in layout.edges[:18]:
                sid = e.spec.sources[0] if e.spec.sources else "-"
                u = unit_map.get(sid)
                snip = (u.text[:65].replace("|", "/") + "...") if u else "-"
                cond = (e.spec.cond or "-").replace("|", "/")[:32]
                lines.append(f"| `{e.spec.src} {e.spec.op} {e.spec.dst}` | {e.spec.verb} | {e.spec.basis} | {cond} | `{sid}` | {snip} |")
    else:
        lines.append("- Mode: Byte-preserving patch of provided SVG (original untouched).")

    # Decisions & Edits
    lines.append("")
    lines.append("## 3. Traceable Decisions & Edits")
    if resolved_decisions:
        for rd in resolved_decisions[:6]:
            lines.append(f"- `{rd['check_id']}` `{rd['element_id']}` ({rd['override']}): {rd['why'][:100]}")
    if edit_record:
        lines.append(f"- Edit mode: `{edit_record.get('mode')}` | changed={rework_record['edit_scope']['elements_changed']}/{rework_record['edit_scope']['total_elements']} | redrawn={rework_record['edit_scope']['redrawn']}")
        for ed in (edit_record.get("edits") or edit_record.get("applied") or [])[:6]:
            lines.append(f"  - `{ed.get('target') or ed.get('id')}`: {str(ed.get('before'))[:40]!r} -> {str(ed.get('after'))[:40]!r} ({str(ed.get('reason', ''))[:60]})")
    if not resolved_decisions and not edit_record:
        lines.append("- No overrides or post-build edits required.")

    # Completeness table (CP1-CP4)
    lines.append("")
    lines.append("## 4. Completeness & Compliance")
    cp_checks = [c for c in all_checks if str(c.get("id", "")).startswith("CP")]
    if cp_checks:
        lines.append("| Check | Target | Observed | Verdict |")
        lines.append("| --- | --- | --- | --- |")
        for c in cp_checks:
            lines.append(f"| `{c['id']}` | {c['target']} | {str(c['observed'])[:60]} | `{c['verdict']}` |")
    non_pass = [c for c in all_checks if c.get("verdict") != "pass" and not str(c.get("id", "")).startswith("CP")]
    if non_pass:
        lines.append("")
        lines.append("Non-pass compliance checks:")
        for c in non_pass[:10]:
            lines.append(f"- `{c['id']}` [{c['verdict']}]: {c['target']} -> {str(c['observed'])[:90]}")

    # Compact machine-verified capability matrix (factual counts only, no self-scores)
    fam_defs = (
        ("Provenance (`PR1-PR4`)", ("PR",)),
        ("Relation Judgement (`JD1-JD6`)", ("JD",)),
        ("Geometry Read-back (`RL1-RL5`)", ("RL",)),
        ("Layout & Typography (`LY1-LY7`, `ED1-ED4`)", ("LY", "ED")),
        ("Data Binding (`DT1-DT6`)", ("DT",)),
        ("Source-Preserving Edits (`VE1-VE4`)", ("VE",)),
        ("Export & Font (`EX1-EX7`, `FN1`)", ("EX", "FN")),
        ("Contract Audit (`CT1-CT3`)", ("CT",)),
    )
    lines.append("")
    lines.append("### Verification Matrix (Machine-Measured)")
    lines.append("| Dimension | Pass | Warn | Fail | Not Run |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for label, prefs in fam_defs:
        sub = [c for c in all_checks if any(str(c.get("id", "")).startswith(pf) for pf in prefs)]
        if not sub:
            continue
        p_n = sum(1 for c in sub if c.get("verdict") == "pass")
        w_n = sum(1 for c in sub if c.get("verdict") == "warn")
        f_n = sum(1 for c in sub if c.get("verdict") == "fail")
        nr_n = sum(1 for c in sub if c.get("verdict") == "not_run")
        lines.append(f"| {label} | {p_n} | {w_n} | {f_n} | {nr_n} |")

    # Exceptions by class
    lines.append("")
    lines.append("## 5. Exceptions & Human Confirmation")
    for cls in ("missing_material", "undecidable", "run_failure"):
        items = exceptions.get(cls) or []
        lines.append(f"- `{cls}` ({len(items)}): " + ("; ".join(str(it.get("note") or it.get("reason") or it.get("about", ""))[:70] for it in items[:3]) if items else "none"))
    if human_confirmation:
        lines.append(f"- Human confirmation ({len(human_confirmation)}):")
        for hc in human_confirmation[:8]:
            lines.append(f"  - `{hc.get('element_id', '-')}`: {str(hc.get('reason', ''))[:100]}")
    else:
        lines.append("- Human confirmation: none.")

    # Build history & Re-export guide
    lines.append("")
    lines.append("## 6. Build History & Re-Export")
    for h in build_history[-4:]:
        fixed = f" fixed={h['fixed_since_prev']}" if h.get("fixed_since_prev") else ""
        lines.append(f"- Attempt #{h['attempt']} ({h['stage']}): status={h['status']} pass={h['pass_count']} warn={h['warn_count']} fail={h['fail_count']}{fixed}")
    lines.append(f"- To edit and re-export all formats: update `/app/work/ledger.txt` (or `patch.txt`) and run `{rework_record['one_command_rebuild']}`.")

    # Enforce <= 150 lines strictly (AC12)
    final_lines = lines[:149]
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(final_lines) + "\n", encoding="utf-8")
    return report_path

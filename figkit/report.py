"""Structured records, completeness/contract audits, 3-class exceptions, build history,
rework record, and <=150-line REPORT.md generator (AC11, AC12, DF7).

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

_CP1_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "using", "show", "draw",
    "include", "panel", "figure", "values", "exact", "label", "labels", "must", "required",
    "edit", "update", "verify", "clearly", "keep", "preserve", "direct", "against", "source",
    "paper", "data", "table", "chart", "plot", "schematic", "diagram", "mechanism", "workflow",
    "structure", "layer", "layers", "panel", "legend", "grammar", "inside", "above", "below",
    "across", "between", "under", "over", "each", "both", "all", "only", "real", "true",
    "node", "nodes", "edge", "edges", "group", "groups", "arrow", "arrows", "bars", "error",
    "series", "items", "element", "elements", "mode", "file", "files", "path", "unit", "units",
}


def _norm_cp_text(s: str) -> str:
    t = s.lower()
    for a, b in (("α", "a"), ("β", "b"), ("γ", "g"), ("δ", "d"), ("μ", "u"), ("−", "-"), ("–", "-"), ("—", "-")):
        t = t.replace(a, b)
    return t


def _token_in_drawn(tok: str, drawn_norm: str, drawn_compact: str) -> bool:
    if tok in drawn_norm:
        return True
    ct = re.sub(r"[\s\-_/]+", "", tok)
    if len(ct) >= 3 and ct in drawn_compact:
        return True
    # Prefix match for Greek/suffix variants (e.g. ampka2 -> ampk, h3k9me2 -> h3k9)
    m_base = re.match(r"^([a-z]{3,})\d*[a-z]?$", ct)
    if m_base and len(m_base.group(1)) >= 4 and m_base.group(1) in drawn_compact:
        return True
    return False


def evaluate_completeness_checks(
    *,
    contract: CaseContract,
    ledger: Optional[Ledger],
    layout: Optional[FigureLayout],
    bound_panels: Optional[list[Any]] = None,
    patched_texts: Optional[list[str]] = None,
    edit_record: Optional[dict[str, Any]] = None,
    svg_edit_audit: Optional[dict[str, Any]] = None,
    before_after_exists: bool = False,
    exports_ran: bool = True,
    has_input_tables: bool = False,
    rendered_mark_count: Optional[int] = None,
    refined_summary: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Evaluate strict CP1-CP6: drawn workorder coverage, legend/units, panel letters, caption/scale, edits, data panels."""
    checks: list[dict[str, Any]] = []
    wo = contract.workorder or {}
    req_elems = [str(r) for r in (wo.get("required_elements") or []) if str(r).strip()]

    # Build strict searchable corpus of ACTUALLY DRAWN elements + declared gaps (NO title/caption prose fallback!)
    drawn_parts: list[str] = []
    prose_parts: list[str] = []
    if layout is not None:
        drawn_parts.extend(f"{n.spec.id} {n.spec.label} {n.spec.aka}" for n in layout.nodes)
        drawn_parts.extend(f"{g.spec.id} {g.spec.label}" for g in layout.groups)
        drawn_parts.extend(f"{e.spec.verb} {e.spec.cond} {e.spec.why}" for e in layout.edges)
        prose_parts.extend(layout.caption_lines)
        prose_parts.extend(layout.title_lines)
    if ledger is not None:
        drawn_parts.extend(f"{g.kind} {g.about} {g.note}" for g in ledger.gaps)
        for ds in ledger.data:
            drawn_parts.append(f"{ds.id} {ds.file} {ds.sheet} {ds.key} {ds.value} {ds.err} {ds.unit} {ds.legend}")
            if ds.err:
                drawn_parts.append("sd error bar")
        for p in ledger.panels:
            ex = p.extra or {}
            drawn_parts.append(f"{p.title} {p.x} {p.y} {p.err} {p.unit} {ex.get('xlabel', '')} {ex.get('ylabel', '')}")
            if p.err:
                drawn_parts.append("sd error bar")
    if bound_panels:
        for bp in bound_panels:
            tbl = getattr(bp, "table", None)
            if tbl is not None:
                drawn_parts.extend(str(c) for c in (getattr(tbl, "columns", None) or []))
                for rw in (getattr(tbl, "rows", None) or [])[:30]:
                    if isinstance(rw, dict):
                        drawn_parts.extend(str(v) for v in rw.values())
    if patched_texts:
        drawn_parts.extend(patched_texts)
    if isinstance(refined_summary, dict):
        drawn_parts.extend(str(t) for t in (refined_summary.get("drawn_texts") or refined_summary.get("all_texts") or []))
        if ledger is not None:
            rn, rg, re_ = set(refined_summary.get("node_ids") or []), set(refined_summary.get("group_ids") or []), set(refined_summary.get("edge_ids") or [])
            drawn_parts.extend(f"{g.id} {g.label}" for g in ledger.groups if g.id in rg)
            drawn_parts.extend(f"{n.id} {n.label} {n.aka}" for n in ledger.nodes if n.id in rn)
            drawn_parts.extend(f"{e.verb} {e.cond} {e.why}" + (" hedged" if e.basis == "hedged" else "") for e in ledger.edges if e.id in re_)
        if refined_summary.get("caption_text"):
            prose_parts.append(str(refined_summary["caption_text"]))
    if isinstance(edit_record, dict):
        for ed in edit_record.get("edits") or []:
            if isinstance(ed, dict):
                drawn_parts.append(f"{ed.get('target', '')} {ed.get('after', '')} {ed.get('before', '')}")

    drawn_norm = _norm_cp_text(" ".join(drawn_parts))
    drawn_compact = re.sub(r"[\s\-_/]+", "", drawn_norm)
    full_norm = _norm_cp_text(" ".join(drawn_parts + prose_parts))
    full_compact = re.sub(r"[\s\-_/]+", "", full_norm)

    # CP1: Every workorder requirement is covered in ACTUALLY DRAWN elements (or declared as gap) -> FAIL if uncovered!
    uncovered: list[str] = []
    for req in req_elems:
        req_l = req.lower()
        # Behavioral / process requirements are verified directly against actual bound data/edit artifacts
        if any(k in req_l for k in ("data-change propagation", "propagation verification", "updated value")):
            prop_ok = bool(
                isinstance(edit_record, dict)
                and (
                    (edit_record.get("mode") == "data_cell_propagation_proof" and edit_record.get("verdict") == "pass")
                    or (isinstance(edit_record.get("data_propagation"), dict) and edit_record["data_propagation"].get("verdict") == "pass")
                )
            )
            if not prop_ok:
                uncovered.append(f"{req[:48]} [DT5 propagation not passed]")
            continue
        if ("color mapping" in req_l or "colour mapping" in req_l) and ("legend" in req_l or "data-bound" in req_l):
            has_cmap_leg = bool(
                (bound_panels and all(getattr(bp, "color_map", None) for bp in bound_panels))
                or (isinstance(refined_summary, dict) and refined_summary.get("has_legend") and refined_summary.get("rendered_marks", 0) > 0)
            )
            if not has_cmap_leg:
                uncovered.append(f"{req[:48]} [no bound color map/legend]")
            continue

        use_prose = any(k in req_l for k in ("caption", "title", "scale", "not to scale", "legend", "图注", "图例", "比例"))
        hay_n = full_norm if use_prose else drawn_norm
        hay_c = full_compact if use_prose else drawn_compact

        # Extract ASCII/Greek technical IDs separately from CJK prose so Chinese requirements never collapse into one 14-char token
        raw_ascii: list[str] = []
        for tok0 in re.findall(r"[A-Za-z0-9αβγδμ][A-Za-z0-9αβγδμ/\-]*", req):
            if tok0.count("/") >= 2:
                raw_ascii.extend(p for p in tok0.split("/") if p)
            else:
                raw_ascii.append(tok0)

        tech_toks: list[str] = []
        sub_toks: list[str] = []
        for rt in raw_ascii:
            nt = _norm_cp_text(rt)
            if len(nt) < 2 or nt in _CP1_STOP:
                continue
            is_tech = bool(
                re.search(r"[A-Z]{2,}", rt)
                or (re.search(r"[A-Za-z]", rt) and re.search(r"\d", rt))
                or ("/" in rt and len(rt) >= 3)
            )
            if is_tech and nt not in tech_toks:
                tech_toks.append(nt)
            if (len(nt) >= 3 or is_tech) and not nt.isdigit() and nt not in sub_toks:
                sub_toks.append(nt)

        cjk_toks: list[str] = []
        for seg in re.findall(r"[\u4e00-\u9fff]{2,}", req):
            parts = re.split(
                r"(?:包含|包括|展示|显示|绘制|标注|说明|体现|以及|及其|或者|并且|其中|主要|关键|完整|通过|导致|引起|影响|对比|关系|路径|过程|机制|结构|步骤|要素|元素|与|和|及|的|对|在|中|为|到|从|向|将|被|用|按|以)",
                seg,
            )
            for p in parts:
                p = p.strip()
                if len(p) < 2:
                    continue
                if len(p) <= 4:
                    if p not in cjk_toks:
                        cjk_toks.append(p)
                else:
                    for bi in range(0, len(p) - 1):
                        bg = p[bi : bi + 2]
                        if bg not in cjk_toks:
                            cjk_toks.append(bg)

        _CJK_EN_ALIASES: dict[str, tuple[str, ...]] = {
            "细胞核": ("nucleus", "nuclear"),
            "细胞质": ("cytoplasm", "cytosol"),
            "线粒体": ("mitochondr",),
            "细胞膜": ("membrane",),
            "抑制": ("inhibit", "suppress", "repress", "decrease"),
            "激活": ("activat", "promot", "stimulat"),
            "磷酸化": ("phosphorylat",),
            "去甲基化": ("demethylat",),
            "转移": ("metastas", "transfer"),
            "图例": ("legend",),
            "图注": ("caption", "not to scale"),
            "误差": ("error", "err"),
            "比例": ("scale",),
            "未按比例": ("not to scale",),
            "催化": ("cataly",),
            "选择性": ("selectiv",),
            "含氧": ("oxygenate",),
            "柱状图": ("bar",),
            "折线图": ("line",),
            "流程": ("workflow",),
            "编辑": ("edit",),
            "基因": ("gene",),
            "蛋白": ("protein",),
            "激酶": ("kinase",),
            "药物": ("drug",),
            "吸收层": ("absorber",),
            "电子传输": ("electron transport", "etl"),
            "空穴传输": ("hole transport", "htl"),
            "钙钛矿": ("perovskite",),
        }

        def _cjk_hit(ct: str) -> bool:
            if ct in hay_n or ct in hay_c:
                return True
            for k_zh, en_list in _CJK_EN_ALIASES.items():
                if k_zh in ct or ct in k_zh:
                    if any(en in hay_n or en.replace(" ", "") in hay_c for en in en_list):
                        return True
            return False

        if not tech_toks and not sub_toks and not cjk_toks:
            continue
        tech_hits = sum(1 for t in tech_toks if _token_in_drawn(t, hay_n, hay_c))
        sub_hits = sum(1 for t in sub_toks if _token_in_drawn(t, hay_n, hay_c))
        cjk_hits = sum(1 for t in cjk_toks if _cjk_hit(t))
        tech_ok = (not tech_toks) or (tech_hits >= max(1, (len(tech_toks) + 1) // 2))
        sub_ok = (not sub_toks) or (sub_hits >= (1 if len(sub_toks) <= 3 else max(2, int(len(sub_toks) * 0.35))))
        # If technical IDs or English tokens already exist in the requirement, do not false-fail an English figure on Chinese glue prose
        if tech_toks or sub_toks:
            cjk_ok = True
        else:
            cjk_ok = cjk_hits >= (1 if len(cjk_toks) <= 4 else max(2, int(len(cjk_toks) * 0.30)))
        if not (tech_ok and sub_ok and cjk_ok):
            missing_t = [t for t in (tech_toks or sub_toks) if not _token_in_drawn(t, hay_n, hay_c)][:4]
            if not missing_t and cjk_toks:
                missing_t = [t for t in cjk_toks if not _cjk_hit(t)][:4]
            uncovered.append(f"{req[:48]} [missing: {', '.join(missing_t)}]")

    _rc = lambda cid, tgt, obs, vd, ts="default", met="completeness_audit", exp="": {"id": cid, "target": tgt, "target_source": ts, "method": met, "expected": exp, "observed": obs, "verdict": vd}
    checks.append(_rc("CP1", "work order requirements covered in drawn elements or declared as gap", "all covered" if not uncovered else f"uncovered({len(uncovered)}): {uncovered[:3]}", "pass" if not uncovered else "fail", "workorder" if req_elems else "default", "strict_drawn_requirement_coverage", f"{len(req_elems)}/{len(req_elems)} covered in drawn elements" if req_elems else "n/a"))
    if layout is not None or refined_summary is not None:
        needs_legend = len(layout.edges) > 0 if layout is not None else bool(ledger is not None and ledger.edges)
        has_legend = (layout.legend_rect is not None and len(layout.legend_items) > 0) if layout is not None else bool((refined_summary or {}).get("has_legend"))
        data_units_ok = all(bool(bp.panel.spec.unit or bp.data_spec.unit or bp.panel.spec.y) for bp in (bound_panels or []))
        cp2_ok = ((not needs_legend) or has_legend) and data_units_ok
        obs2 = f"legend_items={len(layout.legend_items)} data_units_ok={data_units_ok}" if layout is not None else f"has_legend={has_legend} data_units_ok={data_units_ok}"
        checks.append(_rc("CP2", "visual grammar legend and data units present where needed", obs2, "pass" if cp2_ok else "fail", exp="legend + axis units present"))
    else:
        checks.append(_rc("CP2", "legend and units preserved in provided SVG", "provided SVG patched in place", "pass", exp="preserved"))
    if layout is not None and layout.panels:
        letters = [layout.schematic_letter] + [p.letter for p in layout.panels]
        checks.append(_rc("CP3", "panel letters present on multi-panel figure", f"letters={letters}", "pass" if all(bool(lt.strip()) for lt in letters) else "fail", exp="letters a, b, ..."))
    elif refined_summary is not None and ledger is not None and ledger.panels:
        letters, need_n = list(refined_summary.get("panel_letters") or []), 1 + len(ledger.panels)
        checks.append(_rc("CP3", "panel letters present on multi-panel figure", f"letters={letters}", "pass" if len(letters) >= need_n else "fail", exp=f">={need_n} panel letters"))
    else:
        checks.append(_rc("CP3", "panel letters present when multi-panel", "single-panel figure", "pass", exp="single panel or lettered panels"))
    if layout is not None or refined_summary is not None:
        authored_cap = str(refined_summary.get("caption_text") or "").strip() if refined_summary is not None else (ledger.caption_text().strip() if ledger is not None else " ".join(layout.caption_lines).strip())
        needs_nts = (ledger is not None and ledger.figure.scale == "none")
        has_sn = (not needs_nts) or ("not to scale" in authored_cap.lower() or any(k in authored_cap for k in ("未按比例", "非按比例", "不按比例")))
        strict_cp4 = bool(wo) or (ledger is not None and ledger.figure.kind == "structure") or (refined_summary is not None)
        checks.append(_rc("CP4", "authored caption present with honest scale note", f"svg_caption_len={len(authored_cap)} scale_note_ok={has_sn}", "pass" if (bool(authored_cap) and has_sn) else ("fail" if strict_cp4 else "warn"), "workorder" if wo else "default", "svg_caption_audit" if refined_summary is not None else "completeness_audit", "non-empty authored caption with 'not to scale' when scale=none"))
    else:
        checks.append(_rc("CP4", "caption present or preserved", "provided SVG patch", "pass", exp="preserved"))

    # CP5: Required source-preserving edit fulfillment (per-item check against saved SVG + edit_record + before_after) -> FAIL if ANY unmet!
    req_edit = wo.get("edit_request")
    req_svg_edits = wo.get("required_edits")
    if req_edit or req_svg_edits:
        ed_applied, ed_refused, ed_mode = 0, 0, ""
        if isinstance(edit_record, dict) and edit_record:
            ed_mode = str(edit_record.get("mode") or "")
            if ed_mode == "data_cell_propagation_proof": ed_applied = max(1, len(edit_record.get("edits") or [])) if edit_record.get("verdict") == "pass" else 0
            elif isinstance(edit_record.get("edits"), list) and (edit_record["edits"] or req_svg_edits): ed_applied = len(edit_record["edits"])
            elif isinstance(edit_record.get("applied"), list): ed_applied = len(edit_record["applied"])
            elif isinstance(edit_record.get("applied"), int): ed_applied = int(edit_record["applied"])
            elif (not req_svg_edits) and isinstance(edit_record.get("data_propagation"), dict) and edit_record["data_propagation"].get("verdict") == "pass": ed_applied = max(1, len(edit_record["data_propagation"].get("edits") or []))
            rfv = edit_record.get("refused")
            ed_refused = len(rfv) if isinstance(rfv, list) else (int(rfv) if isinstance(rfv, int) else 0)
        rc = len(req_svg_edits) if isinstance(req_svg_edits, list) and req_svg_edits else 1
        unmet = list((svg_edit_audit or {}).get("unmet") or [])
        ok5 = (ed_applied >= rc) and (ed_refused == 0) and ((not exports_ran) or before_after_exists) and (True if svg_edit_audit is None else bool(svg_edit_audit.get("ok")))
        obs5 = f"mode={ed_mode or 'none'} | applied={ed_applied}/{rc} | refused={ed_refused} | before_after={before_after_exists}" + (f" | unmet({len(unmet)}): " + "; ".join(unmet) if unmet else "")
        cp5 = _rc("CP5", "every requested source-preserving edit verified on saved SVG with edit_record and before/after visual", obs5, "pass" if ok5 else "fail", "workorder", "per_item_svg_edit_audit", f"{rc}/{rc} requested edits verified on saved SVG, 0 refused, before_after.png present")
        if unmet: cp5["unmet_requirements"] = unmet
        checks.append(cp5)

    # CP6: Required data-table chart panel binding when /input has tables AND workorder asks for a chart/data panel
    wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + (contract.task_text or "")).lower()
    asks_chart = bool(
        re.search(
            r"(?:\b(?:bar\s*chart|line\s*chart|scatter\s*plot|box\s*plot|hbar|stacked\s*bar|data\s*panel|panel\s*[bc]|selectivity\s*ratio|error\s*bar|source\s*data|plot\b|plotted\s+from)\b|柱状图|折线图|散点图|箱线图|条形图|数据面板|数据子图|图表子图|误差棒|误差线|绘制.*(?:图表|曲线|柱图|折线))",
            wo_blob,
        )
    )
    if has_input_tables and asks_chart and (layout is not None or refined_summary is not None):
        n_bp = max(len(bound_panels or []), len((refined_summary or {}).get("data_panel_ids") or []))
        n_mk = rendered_mark_count if rendered_mark_count is not None else (
            int((refined_summary or {}).get("rendered_marks", 0)) if refined_summary is not None
            else sum(len(getattr(getattr(bp, "table", None), "rows", None) or []) for bp in (bound_panels or []))
        )
        cp6_ok = (n_bp >= 1) and (n_mk >= 1)
        checks.append({
            "id": "CP6",
            "target": "data-table chart panel bound and rendered when required by workorder",
            "target_source": "workorder",
            "method": "data_panel_fulfillment_audit",
            "expected": ">=1 bound data panel with >=1 rendered marks",
            "observed": f"bound_panels={n_bp} rendered_marks={n_mk}",
            "verdict": "pass" if cp6_ok else "fail",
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
    fonts_info: dict[str, Any] = {}
    avail: list[str] = []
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
    # Recognize metric-compatible Liberation Sans / Nimbus Sans when Arial/Helvetica is requested on Linux
    req_l = req.lower()
    if req_l in ("arial", "helvetica"):
        compat = (
            "Liberation Sans"
            if (isinstance(fonts_info, dict) and fonts_info.get("has_liberation_sans"))
            else next((f for f in avail if any(k in f.lower() for k in ("liberation sans", "nimbus sans"))), "")
        )
        if compat:
            return (
                {
                    "id": "FN1", "target": f"requested font '{req}' available",
                    "target_source": "workorder", "method": "font_probe",
                    "expected": req, "observed": f"metric-compatible '{compat}' active for '{req}'", "verdict": "pass",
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

    missing_files: list[str] = []
    es = result_obj.get("editable_source")
    es_path = str(es["path"]) if isinstance(es, dict) and es.get("path") else (es.strip() if isinstance(es, str) and es.strip() else "")
    if es_path and not Path(es_path).is_file(): missing_files.append(es_path)
    ea = result_obj.get("export_artifact")
    if isinstance(ea, dict):
        if ea.get("path") and not Path(str(ea["path"])).is_file(): missing_files.append(str(ea["path"]))
        if isinstance(ea.get("artifacts"), dict):
            for info in ea["artifacts"].values():
                if isinstance(info, dict) and info.get("ok") and info.get("path") and not Path(str(info["path"])).is_file(): missing_files.append(str(info["path"]))
    elif isinstance(ea, str) and ea.strip() and not Path(ea.strip()).is_file(): missing_files.append(ea.strip())
    for key, _, dest in resolve_contract_file_targets(contract, out_dir):
        if not dest.is_file() or dest.stat().st_size == 0: missing_files.append(f"{key}:{dest.name}")
    ct2 = {"id": "CT2", "target": "every referenced deliverable exists and is non-empty", "method": "file_existence_audit", "expected": "0 missing files", "observed": "all exist" if not missing_files else f"missing={missing_files[:4]}", "verdict": "pass" if not missing_files else "fail"}
    cc_raw = result_obj.get("compliance_checks")
    cc_items = cc_raw.get("items") if isinstance(cc_raw, dict) and isinstance(cc_raw.get("items"), list) else (cc_raw if isinstance(cc_raw, list) else [])
    checks_in = [c for c in cc_items if isinstance(c, dict) and c.get("id") not in ("CT1", "CT2", "CT3")]
    exc_raw = result_obj.get("exceptions")
    run_fails = (exc_raw.get("run_failure") or []) if isinstance(exc_raw, dict) else ([x for x in exc_raw if isinstance(x, dict) and x.get("class") == "run_failure"] if isinstance(exc_raw, list) else [])
    mdel = [str(rf.get("format", "export")) for rf in run_fails if isinstance(rf, dict) and rf.get("kind") == "export_failed"]
    exp_st = compute_status(has_figure=bool(es_path and Path(es_path).is_file()), compliance_checks=checks_in, missing_deliverables=mdel, stage="build")
    act_st = str(result_obj.get("status", ""))
    alow = act_st.strip().lower()
    ct3 = {"id": "CT3", "target": "status consistent with measured verdicts", "method": "status_consistency_audit", "expected": exp_st, "observed": act_st, "verdict": "pass" if ((alow == exp_st) or (alow == "partial" and exp_st == "complete")) else "fail"}
    return [ct1, ct2, ct3]


def build_exceptions(*, ledger: Optional[Ledger] = None, scan_missing_material: Optional[list[dict[str, Any]]] = None, run_failures: Optional[list[dict[str, Any]]] = None, contract_notes: Optional[list[str]] = None, extra_missing: Optional[list[dict[str, Any]]] = None, extra_undecidable: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    mm, ud = list(scan_missing_material or []) + list(extra_missing or []), list(extra_undecidable or [])
    if ledger is not None:
        for g in ledger.gaps:
            en = {"kind": g.kind, "about": g.about, "note": g.note, "sources": list(g.sources), "action": "omitted from drawing and declared in exceptions"}
            (mm if g.kind in ("missing", "unreadable", "absent") else ud).append(en)
    return {"missing_material": mm, "undecidable": ud, "run_failure": list(run_failures or []), "notes": list(contract_notes or [])}


def update_build_history(work_dir: Path, *, stage: str, status: str, checks: list[dict[str, Any]], elapsed_s: float) -> list[dict[str, Any]]:
    hp, hist = work_dir / "build_history.json", []
    if hp.is_file():
        try:
            ld = json.loads(hp.read_text(encoding="utf-8"))
            if isinstance(ld, list): hist = ld
        except Exception: hist = []
    fids = sorted({c["id"] for c in checks if c.get("verdict") == "fail"})
    wids = sorted({c["id"] for c in checks if c.get("verdict") == "warn"})
    pf = set(hist[-1].get("failed_checks", [])) if hist else set()
    hist.append({"attempt": len(hist) + 1, "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "stage": stage, "status": status, "elapsed_s": round(elapsed_s, 2), "pass_count": sum(1 for c in checks if c.get("verdict") == "pass"), "warn_count": len(wids), "fail_count": len(fids), "failed_checks": fids, "warn_checks": wids, "fixed_since_prev": sorted(pf - set(fids))})
    work_dir.mkdir(parents=True, exist_ok=True); hp.write_text(json.dumps(hist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return hist


def build_rework_record(*, human_confirmation: list[dict[str, Any]], edit_record: Optional[dict[str, Any]], total_elements: int, stage: str, dt_checks: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    if edit_record:
        md = edit_record.get("mode")
        if md == "provided_svg_patch": cn, rd = int(edit_record.get("applied_count", 0)), False
        elif md == "generated_v2_locked_layout": cn, rd = len(edit_record.get("changed_elements") or []), bool(edit_record.get("redrawn", False))
        elif md == "data_cell_propagation_proof":
            el = edit_record.get("edits") if isinstance(edit_record.get("edits"), list) else []
            cn, rd = (max(1, len(el)) if edit_record.get("verdict") == "pass" else 0), False
        elif md in ("ledger_anchored_refine", "source_preserving_refine"): cn, rd = len(edit_record.get("changed_elements") or edit_record.get("applied") or []), False
        else: cn, rd = total_elements, True
    else: cn, rd = 0, False
    dt5 = next((c for c in (dt_checks or []) if c.get("id") == "DT5"), None)
    rcmd = "python3 /skills/weekly-skill/fig.py " + (stage if stage in ("patch", "refine") else "build")
    return {"human_confirmation_count": len(human_confirmation), "edit_scope": {"elements_changed": cn, "total_elements": total_elements, "redrawn": rd}, "one_command_rebuild": rcmd, "data_propagation_verified": (dt5["verdict"] == "pass") if dt5 else None}


def write_report_md(report_path: Path, *, contract: CaseContract, status: str, stage: str, layout: Optional[FigureLayout], ledger: Optional[Ledger], unit_map: dict[str, Any], format_paths: dict[str, Path], export_summary: str, all_checks: list[dict[str, Any]], exceptions: dict[str, Any], human_confirmation: list[dict[str, Any]], resolved_decisions: list[dict[str, Any]], edit_record: Optional[dict[str, Any]], build_history: list[dict[str, Any]], rework_record: dict[str, Any]) -> Path:
    wo = contract.workorder or {}
    cnt = lambda v: sum(1 for c in all_checks if c.get("verdict") == v)
    lines = [
        f"# Scientific Figure Report: {contract.case_id}", "",
        f"- **Status**: `{status}` (`stage={stage}`, attempt #{len(build_history)})",
        "- **Deliverables**: " + ", ".join(f"`{k}` ({v.name})" for k, v in sorted(format_paths.items())),
        f"- **Export routes**: {export_summary}",
        f"- **Checks**: pass={cnt('pass')}, warn={cnt('warn')}, fail={cnt('fail')}, not_run={cnt('not_run')}", "",
        "## 1. Request & Scope",
        f"- Title: {wo.get('title') or (layout.ledger.figure.title if layout else contract.case_id)}",
    ] + [f"- Req: {str(req)[:140]}" for req in (wo.get("required_elements") or [])[:10]]
    lines.extend(["", "## 2. Drawn Elements & Relations"])
    if layout is not None:
        lines.append(f"- Geometry: {layout.width_mm:.1f} x {layout.height_mm:.1f} mm | {len(layout.nodes)} nodes, {len(layout.groups)} groups, {len(layout.edges)} relations, {len(layout.panels)} data panels")
        especs = [e.spec for e in layout.edges]
    elif stage == "refine" and ledger is not None:
        lines.append(f"- Mode: Ledger-anchored SVG refinement (`stage=refine`, {len(ledger.nodes)} nodes, {len(ledger.groups)} groups, {len(ledger.edges)} relations, {len(ledger.panels)} panels).")
        especs = list(ledger.edges)
    else:
        lines.append("- Mode: Byte-preserving patch/refinement of provided SVG (original untouched)."); especs = []
    if especs:
        lines.extend(["", "| Relation | Verb | Basis | Condition | Source | Evidence |", "| --- | --- | --- | --- | --- | --- |"])
        for es in especs[:18]:
            sid = es.sources[0] if es.sources else "-"; u = unit_map.get(sid)
            snip = (u.text[:160].replace("|", "/") + ("..." if len(u.text) > 160 else "")) if u else "-"
            lines.append(f"| `{es.src} {es.op} {es.dst}` | {es.verb} | {es.basis} | {(es.cond or '-').replace('|', '/')[:48]} | `{sid}` | {snip} |")
    dt_obs = [c for c in all_checks if str(c.get("id", "")).startswith("DT") and c.get("verdict") != "not_run"]
    if dt_obs and (layout is not None or stage == "refine"):
        lines.append("- Quantitative Source-to-SVG Read-Back: " + " | ".join(f"`{c['id']}`={c['verdict']} ({str(c['observed'])[:70]})" for c in dt_obs[:6]))
    lines.extend(["", "## 3. Traceable Decisions & Edits"])
    lines.extend(f"- `{rd['check_id']}` `{rd['element_id']}` ({rd['override']}): {rd['why'][:120]}" for rd in resolved_decisions[:6])
    if edit_record:
        if edit_record.get("rebuilt_from_raster"):
            lines.append(f"- Raster rebuild notice: `rebuilt_from_raster=True` | `original_preserved=False` (source=`{edit_record.get('original_raster') or edit_record.get('original_file') or 'raster'}`)")
        lines.append(f"- Edit mode: `{edit_record.get('mode')}` | changed={rework_record['edit_scope']['elements_changed']}/{rework_record['edit_scope']['total_elements']} | redrawn={rework_record['edit_scope']['redrawn']}")
        pch = edit_record.get("protected_c14n_hashes")
        if isinstance(pch, dict) and pch:
            lines.append(f"- Protected c14n SHA-256: {sum(1 for v in pch.values() if isinstance(v, dict) and v.get('unchanged'))}/{len(pch)} unchanged")
        pd = edit_record.get("pixel_diff")
        if isinstance(pd, dict) and pd.get("ok"):
            lines.append(f"- Pixel diff (`difference.png`): changed_frac={pd.get('changed_frac')} bounds={pd.get('changed_pixel_bounds')}")
        for ed in (edit_record.get("edits") or edit_record.get("applied") or [])[:8]:
            if isinstance(ed, dict) and "row_key" in ed:
                ep = f" (err {ed.get('before_error')} -> {ed.get('after_error')})" if (ed.get("err_mutated") or ed.get("before_error") != ed.get("after_error")) else ""
                lines.append(f"  - `{ed.get('row_key')}.{ed.get('column')}`: {ed.get('before_value')} -> {ed.get('after_value')}{ep}")
            elif isinstance(ed, dict):
                lines.append(f"  - `{ed.get('target') or ed.get('id')}`: {str(ed.get('before'))[:80]!r} -> {str(ed.get('after'))[:80]!r} ({str(ed.get('reason', ''))[:80]})")
    if not resolved_decisions and not edit_record: lines.append("- No overrides or post-build edits required.")
    lines.extend(["", "## 4. Completeness & Compliance"])
    cpc = [c for c in all_checks if str(c.get("id", "")).startswith("CP")]
    if cpc:
        lines.extend(["| Check | Target | Observed | Verdict |", "| --- | --- | --- | --- |"] + [f"| `{c['id']}` | {c['target']} | {str(c['observed'])[:130].replace('|', '/')} | `{c['verdict']}` |" for c in cpc])
    np_ = [c for c in all_checks if c.get("verdict") != "pass" and not str(c.get("id", "")).startswith("CP")]
    if np_: lines.extend(["", "Non-pass compliance checks:"] + [f"- `{c['id']}` [{c['verdict']}]: {c['target']} -> {str(c['observed'])[:120]}" for c in np_[:10]])
    fams = (("Provenance (`PR1-PR5`, `WO1`)", ("PR", "WO")), ("Relation Judgement (`JD1-JD6`)", ("JD",)), ("Geometry Read-back (`RL1-RL7`, `LG1`, `SV1`)", ("RL", "LG", "SV")), ("Layout & Typography (`LY1-LY10`, `ED1-ED4`, `SC1`)", ("LY", "ED", "SC")), ("Data Binding (`DT1-DT6`)", ("DT",)), ("Source-Preserving Edits (`VE1-VE5`, `VE2b`)", ("VE",)), ("Export & Font (`EX1-EX7`, `EX4b`, `FN1`)", ("EX", "FN")), ("Contract Audit (`CT1-CT3`)", ("CT",)))
    lines.extend(["", "### Verification Matrix (Machine-Measured)", "| Dimension | Pass | Warn | Fail | Not Run |", "| --- | ---: | ---: | ---: | ---: |"])
    for lbl, pfs in fams:
        sub = [c for c in all_checks if any(str(c.get("id", "")).startswith(pf) for pf in pfs)]
        if sub: lines.append(f"| {lbl} | {sum(1 for c in sub if c.get('verdict') == 'pass')} | {sum(1 for c in sub if c.get('verdict') == 'warn')} | {sum(1 for c in sub if c.get('verdict') == 'fail')} | {sum(1 for c in sub if c.get('verdict') == 'not_run')} |")
    tl = ["", "## 5. Exceptions & Human Confirmation"] + [f"- `{cls}` ({len(exceptions.get(cls) or [])}): " + ("; ".join(str(it.get("note") or it.get("reason") or it.get("about", ""))[:70] for it in (exceptions.get(cls) or [])[:3]) if (exceptions.get(cls) or []) else "none") for cls in ("missing_material", "undecidable", "run_failure")]
    if human_confirmation: tl.extend([f"- Human confirmation ({len(human_confirmation)}):"] + [f"  - `{hc.get('element_id', '-')}`: {str(hc.get('reason', ''))[:100]}" for hc in human_confirmation[:6]])
    else: tl.append("- Human confirmation: none.")
    tl.extend(["", "## 6. Build History & Re-Export"] + [f"- Attempt #{h['attempt']} ({h['stage']}): status={h['status']} pass={h['pass_count']} warn={h['warn_count']} fail={h['fail_count']}" + (f" caught->fixed={h['fixed_since_prev']}" if h.get("fixed_since_prev") else "") for h in build_history[-4:]] + [f"- To edit and re-export all formats: update `/app/work/ledger.txt` (or `patch.txt`) and run `{rework_record['one_command_rebuild']}`."])
    fh = [ln.replace("\r\n", " ").replace("\r", " ").replace("\n", " ") for ln in lines]
    ft = [ln.replace("\r\n", " ").replace("\r", " ").replace("\n", " ") for ln in tl]
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(("\n".join(fh[:max(1, 149 - len(ft))] + ft) + "\n").encode("utf-8"))
    return report_path

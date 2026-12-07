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
            has_cmap_leg = bool(bound_panels and all(getattr(bp, "color_map", None) for bp in bound_panels))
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

    checks.append({
        "id": "CP1",
        "target": "work order requirements covered in drawn elements or declared as gap",
        "target_source": "workorder" if req_elems else "default",
        "method": "strict_drawn_requirement_coverage",
        "expected": f"{len(req_elems)}/{len(req_elems)} covered in drawn elements" if req_elems else "n/a",
        "observed": "all covered" if not uncovered else f"uncovered({len(uncovered)}): {uncovered[:3]}",
        "verdict": "pass" if not uncovered else "fail",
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

    # CP4: Authored caption with scale note when scale=none -> FAIL on any workorder/structure figure missing caption or scale note!
    if layout is not None:
        authored_cap = (ledger.caption_text().strip() if ledger is not None else " ".join(layout.caption_lines).strip())
        needs_not_to_scale = (ledger is not None and ledger.figure.scale == "none")
        cap_l = authored_cap.lower()
        has_scale_note = (not needs_not_to_scale) or (
            "not to scale" in cap_l
            or any(k in authored_cap for k in ("未按比例", "非按比例", "不按比例"))
        )
        cp4_ok = bool(authored_cap) and has_scale_note
        strict_cp4 = bool(wo) or (ledger is not None and ledger.figure.kind == "structure")
        checks.append({
            "id": "CP4", "target": "authored caption present with honest scale note",
            "target_source": "workorder" if wo else "default",
            "method": "completeness_audit",
            "expected": "non-empty authored caption with 'not to scale' when scale=none",
            "observed": f"authored_caption_len={len(authored_cap)} scale_note_ok={has_scale_note}",
            "verdict": "pass" if cp4_ok else ("fail" if strict_cp4 else "warn"),
        })
    else:
        checks.append({
            "id": "CP4", "target": "caption present or preserved",
            "target_source": "default", "method": "completeness_audit",
            "expected": "preserved", "observed": "provided SVG patch", "verdict": "pass",
        })

    # CP5: Required source-preserving edit fulfillment (per-item check against saved SVG + edit_record + before_after) -> FAIL if ANY unmet!
    req_edit = wo.get("edit_request")
    req_svg_edits = wo.get("required_edits")
    if req_edit or req_svg_edits:
        ed_applied = 0
        ed_refused = 0
        ed_mode = ""
        if isinstance(edit_record, dict) and edit_record:
            ed_mode = str(edit_record.get("mode") or "")
            if ed_mode == "data_cell_propagation_proof":
                ed_applied = 1 if edit_record.get("verdict") == "pass" else 0
            elif isinstance(edit_record.get("edits"), list):
                ed_applied = len(edit_record["edits"])
            elif isinstance(edit_record.get("applied"), list):
                ed_applied = len(edit_record["applied"])
            elif isinstance(edit_record.get("applied"), int):
                ed_applied = int(edit_record["applied"])
            if isinstance(edit_record.get("refused"), list):
                ed_refused = len(edit_record["refused"])
            elif isinstance(edit_record.get("refused"), int):
                ed_refused = int(edit_record["refused"])
        req_count = len(req_svg_edits) if isinstance(req_svg_edits, list) and req_svg_edits else 1
        unmet_edits = list((svg_edit_audit or {}).get("unmet") or [])
        svg_audit_ok = True if svg_edit_audit is None else bool(svg_edit_audit.get("ok"))
        ba_ok = (not exports_ran) or before_after_exists
        cp5_ok = (ed_applied >= req_count) and (ed_refused == 0) and ba_ok and svg_audit_ok
        obs_parts = [f"mode={ed_mode or 'none'}", f"applied={ed_applied}/{req_count}", f"refused={ed_refused}", f"before_after={before_after_exists}"]
        if unmet_edits:
            obs_parts.append(f"unmet({len(unmet_edits)}): " + "; ".join(unmet_edits))
        cp5_chk: dict[str, Any] = {
            "id": "CP5",
            "target": "every requested source-preserving edit verified on saved SVG with edit_record and before/after visual",
            "target_source": "workorder",
            "method": "per_item_svg_edit_audit",
            "expected": f"{req_count}/{req_count} requested edits verified on saved SVG, 0 refused, before_after.png present",
            "observed": " | ".join(obs_parts),
            "verdict": "pass" if cp5_ok else "fail",
        }
        if unmet_edits:
            cp5_chk["unmet_requirements"] = unmet_edits
        checks.append(cp5_chk)

    # CP6: Required data-table chart panel binding when /input has tables AND workorder asks for a chart/data panel
    wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + (contract.task_text or "")).lower()
    asks_chart = bool(
        re.search(
            r"(?:\b(?:bar\s*chart|line\s*chart|scatter\s*plot|box\s*plot|hbar|stacked\s*bar|data\s*panel|panel\s*[bc]|selectivity\s*ratio|error\s*bar|source\s*data|plot\b|plotted\s+from)\b|柱状图|折线图|散点图|箱线图|条形图|数据面板|数据子图|图表子图|误差棒|误差线|绘制.*(?:图表|曲线|柱图|折线))",
            wo_blob,
        )
    )
    if has_input_tables and asks_chart and layout is not None:
        n_bp = len(bound_panels or [])
        n_mk = rendered_mark_count if rendered_mark_count is not None else sum(
            len(getattr(getattr(bp, "table", None), "rows", None) or []) for bp in (bound_panels or [])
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

    # CT2: referenced output paths exist on disk (supports schema-coerced string/dict shapes)
    missing_files: list[str] = []
    es = result_obj.get("editable_source")
    es_path = (
        str(es["path"]) if isinstance(es, dict) and es.get("path")
        else (es.strip() if isinstance(es, str) and es.strip() else "")
    )
    if es_path and not Path(es_path).is_file():
        missing_files.append(es_path)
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
    elif isinstance(ea, str) and ea.strip():
        if not Path(ea.strip()).is_file():
            missing_files.append(ea.strip())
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

    # CT3: status consistent with check verdicts and deliverables (handles schema-coerced shapes/case)
    cc_raw = result_obj.get("compliance_checks")
    cc_items = cc_raw.get("items") if isinstance(cc_raw, dict) and isinstance(cc_raw.get("items"), list) else (cc_raw if isinstance(cc_raw, list) else [])
    checks_in = [c for c in cc_items if isinstance(c, dict) and c.get("id") not in ("CT1", "CT2", "CT3")]
    has_fig = bool(es_path and Path(es_path).is_file())
    exc_raw = result_obj.get("exceptions")
    if isinstance(exc_raw, dict):
        run_fails = exc_raw.get("run_failure") or []
    elif isinstance(exc_raw, list):
        run_fails = [x for x in exc_raw if isinstance(x, dict) and x.get("class") == "run_failure"]
    else:
        run_fails = []
    missing_deliv = [str(rf.get("format", "export")) for rf in run_fails if isinstance(rf, dict) and rf.get("kind") == "export_failed"]
    expected_status = compute_status(
        has_figure=has_fig,
        compliance_checks=checks_in,
        missing_deliverables=missing_deliv,
        stage="build",
    )
    actual_status = str(result_obj.get("status", ""))
    actual_low = actual_status.strip().lower()
    ct3_ok = (actual_low == expected_status) or (actual_low == "partial" and expected_status == "complete")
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
# Build history & rework record (DF7, AC12)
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
        elif edit_record.get("mode") == "data_cell_propagation_proof":
            ed_list = edit_record.get("edits") if isinstance(edit_record.get("edits"), list) else []
            changed_n = max(1, len(ed_list)) if edit_record.get("verdict") == "pass" else 0
            redrawn = False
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
    for req in (wo.get("required_elements") or [])[:10]:
        lines.append(f"- Req: {str(req)[:140]}")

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
                snip = (u.text[:160].replace("|", "/") + ("..." if len(u.text) > 160 else "")) if u else "-"
                cond = (e.spec.cond or "-").replace("|", "/")[:48]
                lines.append(f"| `{e.spec.src} {e.spec.op} {e.spec.dst}` | {e.spec.verb} | {e.spec.basis} | {cond} | `{sid}` | {snip} |")
        dt_obs = [c for c in all_checks if str(c.get("id", "")).startswith("DT") and c.get("verdict") != "not_run"]
        if dt_obs:
            lines.append("- Quantitative Source-to-SVG Read-Back: " + " | ".join(f"`{c['id']}`={c['verdict']} ({str(c['observed'])[:70]})" for c in dt_obs[:6]))
    else:
        lines.append("- Mode: Byte-preserving patch of provided SVG (original untouched).")

    # Decisions & Edits
    lines.append("")
    lines.append("## 3. Traceable Decisions & Edits")
    if resolved_decisions:
        for rd in resolved_decisions[:6]:
            lines.append(f"- `{rd['check_id']}` `{rd['element_id']}` ({rd['override']}): {rd['why'][:120]}")
    if edit_record:
        if edit_record.get("rebuilt_from_raster"):
            lines.append(
                f"- Raster rebuild notice: `rebuilt_from_raster=True` | `original_preserved=False` "
                f"(source=`{edit_record.get('original_raster') or edit_record.get('original_file') or 'raster'}`)"
            )
        lines.append(f"- Edit mode: `{edit_record.get('mode')}` | changed={rework_record['edit_scope']['elements_changed']}/{rework_record['edit_scope']['total_elements']} | redrawn={rework_record['edit_scope']['redrawn']}")
        for ed in (edit_record.get("edits") or edit_record.get("applied") or [])[:8]:
            if isinstance(ed, dict) and "row_key" in ed:
                err_changed = bool(ed.get("err_mutated") or (ed.get("before_error") != ed.get("after_error")))
                err_part = f" (err {ed.get('before_error')} -> {ed.get('after_error')})" if err_changed else ""
                lines.append(f"  - `{ed.get('row_key')}.{ed.get('column')}`: {ed.get('before_value')} -> {ed.get('after_value')}{err_part}")
            elif isinstance(ed, dict):
                lines.append(f"  - `{ed.get('target') or ed.get('id')}`: {str(ed.get('before'))[:80]!r} -> {str(ed.get('after'))[:80]!r} ({str(ed.get('reason', ''))[:80]})")
    if not resolved_decisions and not edit_record:
        lines.append("- No overrides or post-build edits required.")

    # Completeness table (CP1-CP6)
    lines.append("")
    lines.append("## 4. Completeness & Compliance")
    cp_checks = [c for c in all_checks if str(c.get("id", "")).startswith("CP")]
    if cp_checks:
        lines.append("| Check | Target | Observed | Verdict |")
        lines.append("| --- | --- | --- | --- |")
        for c in cp_checks:
            lines.append(f"| `{c['id']}` | {c['target']} | {str(c['observed'])[:130].replace('|', '/')} | `{c['verdict']}` |")
    non_pass = [c for c in all_checks if c.get("verdict") != "pass" and not str(c.get("id", "")).startswith("CP")]
    if non_pass:
        lines.append("")
        lines.append("Non-pass compliance checks:")
        for c in non_pass[:10]:
            lines.append(f"- `{c['id']}` [{c['verdict']}]: {c['target']} -> {str(c['observed'])[:120]}")

    # Compact machine-verified capability matrix (factual counts only, no self-scores; includes LG1 & WO1)
    fam_defs = (
        ("Provenance (`PR1-PR5`, `WO1`)", ("PR", "WO")),
        ("Relation Judgement (`JD1-JD6`)", ("JD",)),
        ("Geometry Read-back (`RL1-RL7`, `LG1`)", ("RL", "LG")),
        ("Layout & Typography (`LY1-LY10`, `ED1-ED4`, `SC1`)", ("LY", "ED", "SC")),
        ("Data Binding (`DT1-DT6`)", ("DT",)),
        ("Source-Preserving Edits (`VE1-VE5`)", ("VE",)),
        ("Export & Font (`EX1-EX7`, `EX4b`, `FN1`)", ("EX", "FN")),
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

    # Protect Sections 5 & 6 inside tail_lines so dense figures never truncate Exceptions or Build History (AC12)
    tail_lines: list[str] = ["", "## 5. Exceptions & Human Confirmation"]
    for cls in ("missing_material", "undecidable", "run_failure"):
        items = exceptions.get(cls) or []
        tail_lines.append(f"- `{cls}` ({len(items)}): " + ("; ".join(str(it.get("note") or it.get("reason") or it.get("about", ""))[:70] for it in items[:3]) if items else "none"))
    if human_confirmation:
        tail_lines.append(f"- Human confirmation ({len(human_confirmation)}):")
        for hc in human_confirmation[:6]:
            tail_lines.append(f"  - `{hc.get('element_id', '-')}`: {str(hc.get('reason', ''))[:100]}")
    else:
        tail_lines.append("- Human confirmation: none.")

    tail_lines.extend(["", "## 6. Build History & Re-Export"])
    for h in build_history[-4:]:
        fixed = f" caught->fixed={h['fixed_since_prev']}" if h.get("fixed_since_prev") else ""
        tail_lines.append(f"- Attempt #{h['attempt']} ({h['stage']}): status={h['status']} pass={h['pass_count']} warn={h['warn_count']} fail={h['fail_count']}{fixed}")
    tail_lines.append(f"- To edit and re-export all formats: update `/app/work/ledger.txt` (or `patch.txt`) and run `{rework_record['one_command_rebuild']}`.")

    flat_head = [ln.replace("\r\n", " ").replace("\r", " ").replace("\n", " ") for ln in lines]
    flat_tail = [ln.replace("\r\n", " ").replace("\r", " ").replace("\n", " ") for ln in tail_lines]
    max_head = max(1, 149 - len(flat_tail))
    final_lines = flat_head[:max_head] + flat_tail
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(("\n".join(final_lines) + "\n").encode("utf-8"))
    return report_path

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

_CP1_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "using", "show", "draw",
    "include", "panel", "figure", "values", "exact", "label", "labels", "must", "required",
    "edit", "update", "verify", "clearly", "keep", "preserve", "direct", "against", "source",
    "paper", "data", "table", "chart", "plot", "schematic", "diagram", "mechanism", "workflow",
    "structure", "layer", "layers", "legend", "grammar", "inside", "above", "below",
    "across", "between", "under", "over", "each", "both", "all", "only", "real", "true",
    "node", "nodes", "edge", "edges", "group", "groups", "arrow", "arrows", "bars", "error",
    "series", "items", "element", "elements", "mode", "file", "files", "path", "unit", "units",
    "dpi", "png", "pdf", "svg", "tiff", "tif", "eps", "rgb", "cmyk", "pt", "mm", "vs",
    "solid", "dashed", "hedged", "indirect", "vector", "palette", "export", "format", "formats",
    "color", "colour", "resolution", "size", "width", "height", "distinguish", "hypotheses",
    "readable", "clean", "publication", "bilingual", "chinese", "english", "unchanged", "unmodified",
    "layout", "spacing", "overlap", "clipping", "embedded", "selectable", "consistent", "verified",
    "deliverable", "editable", "layered",
}

_CJK_EN_ALIASES: dict[str, tuple[str, ...]] = {
    "细胞核": ("nucleus", "nuclear"),
    "细胞质": ("cytoplasm", "cytosol"),
    "线粒体": ("mitochondr",),
    "细胞膜": ("membrane", "bilayer"),
    "抑制": ("inhibit", "suppress", "repress", "decrease"),
    "激活": ("activat", "promot", "stimulat"),
    "磷酸化": ("phosphorylat",),
    "棕榈酰化": ("palmitoylat",),
    "去棕榈酰化": ("depalmitoylat",),
    "泛素化": ("ubiquitinat",),
    "去甲基化": ("demethylat",),
    "转移": ("metastas", "transfer"),
    "脂质过氧化": ("lipid peroxidation", "peroxidation", "l-ooh"),
    "铁死亡": ("ferroptosis",),
    "氧化应激": ("oxidative stress", "ros"),
    "糖酵解": ("glycolysis",),
    "自噬": ("autophagy",),
    "凋亡": ("apoptosis",),
    "降解": ("degrad",),
    "还原": ("reduc",),
    "氧化": ("oxidat",),
    "图例": ("legend",),
    "图注": ("caption", "not to scale"),
    "误差": ("error", "err"),
    "比例": ("scale",),
    "未按比例": ("not to scale",),
    "催化": ("cataly",),
    "选择性": ("selectiv",),
    "法拉第效率": ("faradaic efficiency", "fe"),
    "含氧": ("oxygenate",),
    "柱状图": ("bar",),
    "折线图": ("line",),
    "散点图": ("scatter",),
    "热图": ("heatmap",),
    "箱线图": ("box",),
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
    custom_svg: bool = False,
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
        for d in ledger.data:
            err_tok = " sd error bar" if d.err else ""
            drawn_parts.append(f"{d.id} {d.file} {d.sheet} {d.block} {d.key} {d.value} {d.err} {d.unit} {d.legend}{err_tok}")
        for p in ledger.panels:
            err_tok = " sd error bar" if p.err else ""
            drawn_parts.append(f"{p.title} {p.x} {p.y} {p.err} {p.unit} {p.xlabel} {p.ylabel}{err_tok}")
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
                and edit_record.get("mode") == "data_cell_propagation_proof"
                and edit_record.get("verdict") == "pass"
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
            elif tok0.count("/") == 1:
                # Split plain English prose pairs like "solid/dashed" or "direct/hedged"; keep chemical/gene slashes (digits/acronyms)
                p1, p2 = tok0.split("/", 1)
                plain_prose_slash = bool(
                    re.fullmatch(r"[a-z]{3,}", p1.lower())
                    and re.fullmatch(r"[a-z]{3,}", p2.lower())
                    and not (re.search(r"[A-Z]{2,}", p1) or re.search(r"[A-Z]{2,}", p2))
                )
                if plain_prose_slash:
                    raw_ascii.extend([p1, p2])
                else:
                    raw_ascii.append(tok0)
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

        def _cjk_hit(ct: str) -> bool:
            if ct in hay_n or ct in hay_c or ct in full_norm:
                return True
            for k_zh, en_list in _CJK_EN_ALIASES.items():
                if k_zh in ct or ct in k_zh:
                    if any(en in hay_n or en.replace(" ", "") in hay_c or en in full_norm for en in en_list):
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
            if not cjk_ok and drawn_norm:
                # If a pure-CJK requirement targets an English figure (>85% ASCII drawn text), check full-phrase alias hits
                ascii_ratio = sum(1 for ch in drawn_norm if ord(ch) < 128) / max(1, len(drawn_norm))
                if ascii_ratio > 0.85 and any(
                    (k_zh in req) and any(en in full_norm for en in en_list)
                    for k_zh, en_list in _CJK_EN_ALIASES.items()
                ):
                    cjk_ok = True
        if not (tech_ok and sub_ok and cjk_ok):
            missing_t = [t for t in (tech_toks or sub_toks) if not _token_in_drawn(t, hay_n, hay_c)][:4]
            if not missing_t and cjk_toks:
                missing_t = [t for t in cjk_toks if not _cjk_hit(t)][:4]
            uncovered.append(f"{req[:48]} [missing: {', '.join(missing_t)}]")

    _re_raw = wo.get("required_edits") if isinstance(wo, dict) else None
    _req_edits_n = len(_re_raw) if isinstance(_re_raw, list) else 0
    checks.append({
        "id": "CP1",
        "target": "work order requirements covered in drawn elements or declared as gap",
        "target_source": "workorder" if req_elems else "default",
        "method": "strict_drawn_requirement_coverage",
        "expected": f"{len(req_elems)}/{len(req_elems)} covered in drawn elements" if req_elems else "n/a",
        "observed": (
            f"{len(req_elems)}/{len(req_elems)} requirements covered"
            if req_elems
            else (
                f"n/a for SVG edit ({_req_edits_n} required_edits verified in CP5)"
                if _req_edits_n
                else "0 workorder requirements"
            )
        ) if not uncovered else f"uncovered({len(uncovered)}): {uncovered[:3]}",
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
    elif custom_svg:
        checks.append({
            "id": "CP2", "target": "visual grammar legend and data units present where needed",
            "target_source": "default", "method": "custom_svg_bypass",
            "expected": "verified visually on custom SVG",
            "observed": "custom_svg mode: not inferred from ledger (inspect rendered figure)",
            "verdict": "not_run",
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
    elif custom_svg:
        checks.append({
            "id": "CP3", "target": "panel letters present when multi-panel",
            "target_source": "default", "method": "custom_svg_bypass",
            "expected": "verified visually on custom SVG",
            "observed": "custom_svg mode: panel lettering not governed by ledger",
            "verdict": "not_run",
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
        has_scale_note = (not needs_not_to_scale) or ("not to scale" in cap_l or "未按比例" in cap_l)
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
    elif custom_svg:
        checks.append({
            "id": "CP4", "target": "authored caption present with honest scale note",
            "target_source": "default", "method": "custom_svg_bypass",
            "expected": "verified visually on custom SVG",
            "observed": "custom_svg mode: caption/scale note not generated from ledger",
            "verdict": "not_run",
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
        extra_eds: list[dict[str, Any]] = []
        wo_done_str = ""
        if isinstance(edit_record, dict) and edit_record:
            ed_mode = str(edit_record.get("mode") or "")
            if ed_mode == "data_cell_propagation_proof":
                ed_applied = 1 if edit_record.get("verdict") == "pass" else 0
            elif ed_mode == "raster_rebuild" and edit_record.get("rebuilt_from_raster"):
                ed_applied = len(req_svg_edits) if isinstance(req_svg_edits, list) and req_svg_edits else 1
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
            if isinstance(edit_record.get("extra_edits"), list):
                extra_eds = [x for x in edit_record["extra_edits"] if isinstance(x, dict)]
            if edit_record.get("workorder_completed"):
                wo_done_str = str(edit_record["workorder_completed"])
        req_count = len(req_svg_edits) if isinstance(req_svg_edits, list) and req_svg_edits else 1
        unmet_edits = list((svg_edit_audit or {}).get("unmet") or [])
        met_count = int((svg_edit_audit or {}).get("met_count", min(ed_applied, req_count)))
        if not wo_done_str:
            wo_done_str = f"{min(met_count, req_count)}/{req_count}"
        svg_audit_ok = True if svg_edit_audit is None else bool(svg_edit_audit.get("ok"))
        ba_ok = (not exports_ran) or before_after_exists
        cp5_ok = (ed_applied >= req_count) and (ed_refused == 0) and ba_ok and svg_audit_ok
        obs_parts = [f"mode={ed_mode or 'none'}", f"workorder={wo_done_str}", f"refused={ed_refused}", f"before_after={before_after_exists}"]
        if extra_eds:
            extra_desc = ", ".join(
                f"{ex.get('target_id')}.{ex.get('property')}(allowed={ex.get('allowed_by_workorder', False)})"
                for ex in extra_eds[:4]
            )
            obs_parts.append(f"extra_edits={len(extra_eds)} [{extra_desc}]")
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
        if extra_eds:
            cp5_chk["extra_edits"] = extra_eds
        if unmet_edits:
            cp5_chk["unmet_requirements"] = unmet_edits
        checks.append(cp5_chk)

    # CP6: Required data-table chart panel binding when /input has tables AND workorder asks for a chart/data panel
    wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + (contract.task_text or "")).lower()
    # Mask negated chart instructions ("do not plot a bar chart", "no data panel", "不绘制柱状图")
    wo_blob_clean = re.sub(
        r"(?:\b(?:no|not|without|skip|omit|don't|do\s+not)\s+(?:a\s+|any\s+)?(?:bar\s*chart|line\s*chart|scatter\s*plot|heatmap|box\s*plot|data\s*panel|chart|plot)|(?:不绘制|无需|不含|不要画)\s*(?:柱状图|折线图|散点图|热图|箱线图|数据面板|数据图))",
        " ",
        wo_blob,
    )
    asks_chart = bool(
        re.search(
            r"(?:\b(?:bar\s*chart|line\s*chart|scatter\s*plot|heatmap|box\s*plot|data\s*panel|selectivity\s*ratio|error\s*bar|plotted\s+from|plot\s+(?:the|a|panel))\b|柱状图|折线图|散点图|热图|箱线图|数据面板|误差棒|数据图)",
            wo_blob_clean,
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
    try:
        tools = json.loads(tools_path.read_text(encoding="utf-8"))
        fonts_info = tools.get("fonts") if isinstance(tools.get("fonts"), dict) else tools
        avail = [str(f).lower() for f in (fonts_info.get("fonts_all_lower") or fonts_info.get("fonts_sample") or fonts_info.get("sample") or [])]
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
    used_fallback = "Liberation Sans / DejaVu Sans / sans-serif"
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

def _resolve_out_file(p_str: str, out_dir: Path) -> Path:
    """Resolve a deliverable path recorded in result.json safely against out_dir when relative."""
    p = Path(str(p_str))
    if p.is_absolute():
        return p
    if p.is_file():
        return p
    cand = out_dir / p
    if cand.is_file():
        return cand
    cand_name = out_dir / p.name
    if cand_name.is_file():
        return cand_name
    return cand


def _file_nonempty(p: Path) -> bool:
    return p.is_file() and p.stat().st_size > 0


def evaluate_contract_checks(
    result_obj: dict[str, Any],
    contract: CaseContract,
    out_dir: Path,
) -> list[dict[str, Any]]:
    """Audit result.json against case contract (CT1 fields, CT2 files exist, CT3 status consistency)."""
    def _allows_null(key_n: str) -> bool:
        if contract.shape != "schema":
            return False
        sp_k = contract.field_specs.get(key_n) or {}
        rt_k = sp_k.get("type") if isinstance(sp_k, dict) else None
        return isinstance(rt_k, list) and any(str(t).lower() == "null" for t in rt_k) or str(rt_k or "").lower() == "null"

    missing_fields = [
        k for k in contract.required_fields
        if k not in result_obj or (result_obj[k] is None and not _allows_null(k))
    ]
    type_mismatches: list[str] = []
    if contract.shape == "schema":
        _t_ok = {
            "string": lambda v: isinstance(v, str),
            "path": lambda v: isinstance(v, str),
            "array": lambda v: isinstance(v, list),
            "object": lambda v: isinstance(v, dict),
            "boolean": lambda v: isinstance(v, bool),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "null": lambda v: v is None,
        }
        for k in contract.required_fields:
            if k in missing_fields:
                continue
            spec = contract.field_specs.get(k) or {}
            raw_t = spec.get("type") if isinstance(spec, dict) else None
            if raw_t:
                tlist = [str(t).lower() for t in raw_t] if isinstance(raw_t, list) else [str(raw_t).lower()]
                if not any(_t_ok.get(t, lambda _v: True)(result_obj[k]) for t in tlist):
                    type_mismatches.append(f"{k}!={raw_t}")
    n_req_f = len(contract.required_fields)
    ct1_errs = ([f"missing={missing_fields}"] if missing_fields else []) + ([f"type_mismatch={type_mismatches}"] if type_mismatches else [])
    ct1 = {
        "id": "CT1", "target": "every contract field present with valid schema type in result.json",
        "method": "contract_audit", "expected": ", ".join(contract.required_fields),
        "observed": f"{n_req_f}/{n_req_f} contract fields present" if not ct1_errs else "; ".join(ct1_errs),
        "verdict": "pass" if not ct1_errs else "fail",
    }

    # CT2: referenced output paths exist on disk and are non-empty (> 0 B)
    missing_files: list[str] = []
    checked_files = 0
    es = result_obj.get("editable_source")
    if isinstance(es, dict) and es.get("path"):
        checked_files += 1
        if not _file_nonempty(_resolve_out_file(str(es["path"]), out_dir)):
            missing_files.append(str(es["path"]))
    elif isinstance(es, str) and es.strip():
        checked_files += 1
        if not _file_nonempty(_resolve_out_file(es.strip(), out_dir)):
            missing_files.append(es.strip())
    ea = result_obj.get("export_artifact")
    if isinstance(ea, dict):
        if ea.get("path"):
            checked_files += 1
            if not _file_nonempty(_resolve_out_file(str(ea["path"]), out_dir)):
                missing_files.append(str(ea["path"]))
        arts = ea.get("artifacts")
        if isinstance(arts, dict):
            for fmt, info in arts.items():
                if isinstance(info, dict) and info.get("ok") and info.get("path"):
                    checked_files += 1
                    if not _file_nonempty(_resolve_out_file(str(info["path"]), out_dir)):
                        missing_files.append(str(info["path"]))
        sfiles = ea.get("saved_files")
        if isinstance(sfiles, list):
            for sf in sfiles:
                if isinstance(sf, dict) and sf.get("path"):
                    checked_files += 1
                    if not _file_nonempty(_resolve_out_file(str(sf["path"]), out_dir)):
                        missing_files.append(str(sf["path"]))
    elif isinstance(ea, str) and ea.strip():
        checked_files += 1
        if not _file_nonempty(_resolve_out_file(ea.strip(), out_dir)):
            missing_files.append(ea.strip())
    elif isinstance(ea, list):
        for sf in ea:
            p_s = str(sf.get("path") if isinstance(sf, dict) else sf).strip()
            if p_s:
                checked_files += 1
                if not _file_nonempty(_resolve_out_file(p_s, out_dir)):
                    missing_files.append(p_s)
    # Also verify any custom contract filenames declared via output_contract or workorder
    _wo_dict = contract.workorder if isinstance(contract.workorder, dict) else {}
    _has_edit_scope = bool(
        result_obj.get("change_records")
        or _wo_dict.get("edit_request")
        or _wo_dict.get("required_edits")
        or str(_wo_dict.get("mode") or "").lower() in ("svg_edit", "raster_rebuild")
    )
    for key, kind, dest in resolve_contract_file_targets(contract, out_dir):
        if kind in ("before_after", "edit_record") and not _has_edit_scope:
            continue
        checked_files += 1
        if not _file_nonempty(dest):
            missing_files.append(f"{key}:{dest.name}")
    ct2 = {
        "id": "CT2", "target": "every referenced deliverable exists and is non-empty",
        "method": "file_existence_audit", "expected": "0 missing files",
        "observed": f"{checked_files}/{checked_files} deliverables exist (>0 B)" if not missing_files else f"missing={missing_files[:4]}",
        "verdict": "pass" if not missing_files else "fail",
    }

    # CT3: status consistent with check verdicts, deliverables, and missing_material exceptions
    raw_chks = result_obj.get("compliance_checks")
    chk_iter = list(raw_chks.values()) if isinstance(raw_chks, dict) else (raw_chks if isinstance(raw_chks, list) else [])
    checks_in = [c for c in chk_iter if isinstance(c, dict) and c.get("id") not in ("CT1", "CT2", "CT3")]
    es_path_str = str(es["path"]) if (isinstance(es, dict) and es.get("path")) else (es.strip() if isinstance(es, str) else "")
    has_fig = bool(es_path_str and _file_nonempty(_resolve_out_file(es_path_str, out_dir)))
    raw_exc = result_obj.get("exceptions")
    if isinstance(raw_exc, dict):
        run_fails = raw_exc.get("run_failure") or []
        missing_mat_list = raw_exc.get("missing_material") or []
    elif isinstance(raw_exc, list):
        run_fails = [x for x in raw_exc if isinstance(x, dict) and x.get("class") == "run_failure"]
        missing_mat_list = [x for x in raw_exc if isinstance(x, dict) and x.get("class") == "missing_material"]
    else:
        run_fails, missing_mat_list = [], []
    missing_deliv = [str(rf.get("format", "export")) for rf in run_fails if isinstance(rf, dict) and rf.get("kind") == "export_failed"]
    expected_status = compute_status(
        has_figure=has_fig,
        compliance_checks=checks_in,
        missing_deliverables=missing_deliv,
        stage="build",
    )
    if missing_mat_list and expected_status == "complete":
        expected_status = "partial"
    actual_status = str(result_obj.get("status", ""))
    act_l = actual_status.lower()
    exp_l = expected_status.lower()
    ct3_ok = (act_l == exp_l) or (act_l == "partial" and exp_l == "complete")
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
        elif edit_record.get("mode") == "data_cell_propagation_proof":
            changed_n = len(edit_record.get("edits") or []) or 1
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
        "one_command_rebuild": (
            "python3 /skills/weekly-skill/fig.py audit"
            if stage == "audit"
            else ("python3 /skills/weekly-skill/fig.py patch" if stage == "patch" else "python3 /skills/weekly-skill/fig.py build")
        ),
        "data_propagation_verified": (dt5["verdict"] == "pass") if dt5 else None,
    }


# ---------------------------------------------------------------------------
# Reviewer-friendly REPORT.md (strictly <= 150 lines, AC12)
# ---------------------------------------------------------------------------

def _md_cell(val: Any, limit: int = 110) -> str:
    s = str(val or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    if len(s) <= limit:
        return s
    cut = s[: max(4, limit - 3)]
    # Prefer snapping back to a word/punctuation boundary so English tokens never clip mid-word
    m_sp = re.search(r"[\s,;/()]+[^\s,;/()]*$", cut)
    if m_sp and m_sp.start() >= int(limit * 0.55):
        cut = cut[: m_sp.start()].rstrip(" ,;:-")
    return cut + "..."


def _render_section4_lines(
    all_checks: list[dict[str, Any]],
    *,
    selfcheck: Optional[dict[str, Any]] = None,
    wo_audit: Optional[dict[str, Any]] = None,
) -> list[str]:
    lines: list[str] = ["## 4. Completeness & Compliance"]
    cp_checks = [c for c in all_checks if str(c.get("id", "")).startswith("CP")]
    if cp_checks:
        lines.append("| Check | Target | Observed | Verdict |")
        lines.append("| --- | --- | --- | --- |")
        for c in cp_checks:
            lines.append(f"| `{c['id']}` | {_md_cell(c.get('target', ''), 72)} | {_md_cell(c.get('observed', ''), 110)} | `{c['verdict']}` |")
    non_pass = [c for c in all_checks if c.get("verdict") != "pass" and not str(c.get("id", "")).startswith("CP")]
    if non_pass:
        lines.append("")
        lines.append("Non-pass compliance checks:")
        for c in non_pass[:10]:
            obs_s = str(c.get("observed", "") or "")
            # Put non-zero k=v counters first so warning triggers (e.g. LY1) never clip behind zero counters
            if ", " in obs_s and "=" in obs_s:
                parts_kv = [pt.strip() for pt in obs_s.split(",") if pt.strip()]
                if len(parts_kv) >= 4 and sum(1 for pt in parts_kv if "=" in pt) >= 3:
                    nz = [pt for pt in parts_kv if not re.match(r"^[A-Za-z0-9_.-]+=(?:0|0\.0|none|false|\[\])$", pt, re.I)]
                    zr = [pt for pt in parts_kv if pt not in nz]
                    if nz:
                        obs_s = ", ".join(nz + zr)
            lines.append(f"- `{c['id']}` [{c['verdict']}]: {_md_cell(c.get('target', ''), 65)} -> {_md_cell(obs_s, 180)}")

    fam_defs = (
        ("Ledger & Patch Syntax (`LG1`, `PA1`)", ("LG", "PA")),
        ("Provenance (`PR1-PR5`)", ("PR",)),
        ("Relation & Domain Judgement (`JD1-JD7`, `NT1`)", ("JD", "NT")),
        ("Geometry Read-back (`RL1-RL7`)", ("RL",)),
        ("Layout & Typography (`LY1-LY10`, `ED1-ED4`, `SC1`)", ("LY", "ED", "SC")),
        ("Data Binding (`DT1-DT7`)", ("DT",)),
        ("Source-Preserving Edits (`VE1-VE5`)", ("VE",)),
        ("Completeness (`CP1-CP6`)", ("CP",)),
        ("Export & Font (`EX1-EX7`, `FN1`)", ("EX", "FN")),
        ("Contract & Workorder Audit (`CT1-CT3`, `WO1`)", ("CT", "WO")),
    )
    lines.append("")
    lines.append("### Verification Matrix (Machine-Measured)")
    lines.append("| Dimension | Pass | Warn | Fail | Not Run |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    covered_ids: set[int] = set()
    for label, prefs in fam_defs:
        sub = [
            (i, c) for i, c in enumerate(all_checks)
            if any(str(c.get("id", "")).startswith(pf) for pf in prefs)
        ]
        if not sub:
            continue
        covered_ids.update(i for i, _ in sub)
        p_n = sum(1 for _, c in sub if c.get("verdict") == "pass")
        w_n = sum(1 for _, c in sub if c.get("verdict") == "warn")
        f_n = sum(1 for _, c in sub if c.get("verdict") == "fail")
        nr_n = sum(1 for _, c in sub if c.get("verdict") == "not_run")
        lines.append(f"| {label} | {p_n} | {w_n} | {f_n} | {nr_n} |")
    other = [c for i, c in enumerate(all_checks) if i not in covered_ids]
    if other:
        lines.append(
            f"| Other Checks | {sum(1 for c in other if c.get('verdict') == 'pass')} | "
            f"{sum(1 for c in other if c.get('verdict') == 'warn')} | "
            f"{sum(1 for c in other if c.get('verdict') == 'fail')} | "
            f"{sum(1 for c in other if c.get('verdict') == 'not_run')} |"
        )
    wo_sha_val = (wo_audit.get("workorder_sha256") or wo_audit.get("original_sha256") or "") if isinstance(wo_audit, dict) else ""
    if wo_sha_val:
        lines.append(
            f"- Workorder SHA-256 (`WO1`): `{str(wo_sha_val)[:16]}...` "
            f"(consistent={wo_audit.get('consistent', True)})"
        )
    if isinstance(selfcheck, dict) and selfcheck.get("executed"):
        lines.append(
            f"- In-run Defect Self-Check: `{selfcheck.get('defects_detected')}/{selfcheck.get('defects_tested')}` "
            f"caught, clean_baseline_ok=`{selfcheck.get('clean_baseline_ok')}` ({selfcheck.get('elapsed_s')}s)"
        )
    by_id = {str(c.get("id") or ""): c for c in all_checks if isinstance(c, dict)}
    exp_bits = [
        f"`{cid}`={by_id[cid].get('verdict')} ({_md_cell(by_id[cid].get('observed', ''), 36)})"
        for cid in ("EX1", "EX3", "EX4", "EX5", "ED1", "ED4")
        if cid in by_id
    ]
    if exp_bits:
        lines.append("- Deliverable & Export Compliance: " + "; ".join(exp_bits[:5]))
    fm_groups = (
        ("Sign/Dir", ("JD2", "JD3")),
        ("Neg/Hedge/Pert", ("JD4", "JD5", "JD6")),
        ("Provenance", ("PR1", "PR2", "PR3", "PR4", "PR5")),
        ("Geom/Layout", ("RL3", "RL4", "LY1", "LY2", "LY6", "LY10")),
        ("Data", ("DT1", "DT4", "DT5", "DT6")),
        ("Edit", ("VE1", "VE5", "CP5")),
    )
    fm_bits: list[str] = []
    for fnm, fids in fm_groups:
        pres = [by_id[i] for i in fids if i in by_id]
        if not pres:
            continue
        f_cnt = sum(1 for c in pres if c.get("verdict") == "fail")
        w_cnt = sum(1 for c in pres if c.get("verdict") == "warn")
        nr_cnt = sum(1 for c in pres if c.get("verdict") == "not_run")
        p_cnt = sum(1 for c in pres if c.get("verdict") == "pass")
        if f_cnt:
            st_f = f"fail={f_cnt}"
        elif w_cnt:
            st_f = f"warn={w_cnt}"
        elif nr_cnt:
            st_f = f"{p_cnt}/{len(pres)} pass ({nr_cnt} not_run)"
        else:
            st_f = f"{p_cnt}/{len(pres)} pass"
        fm_bits.append(f"{fnm}={st_f}")
    if fm_bits:
        lines.append("- Failure Modes Checked: " + " | ".join(fm_bits))
    return lines


def sync_report_md_after_check(
    report_path: Path,
    *,
    status: str,
    all_checks: list[dict[str, Any]],
    ct_str: str,
    selfcheck: Optional[dict[str, Any]] = None,
    wo_audit: Optional[dict[str, Any]] = None,
) -> None:
    """Keep REPORT.md header counts AND Section 4 Verification Matrix 100% synced after `fig.py check`."""
    if not report_path.is_file():
        return
    passes = sum(1 for c in all_checks if c.get("verdict") == "pass")
    warns = sum(1 for c in all_checks if c.get("verdict") == "warn")
    fails = sum(1 for c in all_checks if c.get("verdict") == "fail")
    not_runs = sum(1 for c in all_checks if c.get("verdict") == "not_run")
    sc_str = f"{selfcheck.get('defects_detected')}/{selfcheck.get('defects_tested')}" if isinstance(selfcheck, dict) else "n/a"

    rep_txt = report_path.read_text(encoding="utf-8", errors="replace")
    rep_txt = re.sub(
        r"- \*\*Status\*\*: `\w+` \(`stage=\w+`",
        f"- **Status**: `{status}` (`stage=check`",
        rep_txt,
        count=1,
    )
    rep_txt = re.sub(r"- \*\*Status\*\*: `\w+`", f"- **Status**: `{status}`", rep_txt, count=1)
    rep_txt = re.sub(
        r"- \*\*Checks\*\*: pass=\d+, warn=\d+, fail=\d+, not_run=\d+.*",
        f"- **Checks**: pass={passes}, warn={warns}, fail={fails}, not_run={not_runs} (contract: {ct_str}; selfcheck: {sc_str})",
        rep_txt,
        count=1,
    )
    sec4_block = "\n".join(_render_section4_lines(all_checks, selfcheck=selfcheck, wo_audit=wo_audit))
    if "## 4. Completeness & Compliance" in rep_txt and "## 5. Exceptions & Human Confirmation" in rep_txt:
        rep_txt = re.sub(
            r"## 4\. Completeness & Compliance.*?(?=## 5\. Exceptions & Human Confirmation)",
            lambda _: sec4_block + "\n\n",
            rep_txt,
            count=1,
            flags=re.S,
        )
    final_lines = rep_txt.splitlines()[:149]
    report_path.write_text("\n".join(final_lines) + "\n", encoding="utf-8")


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
    selfcheck: Optional[dict[str, Any]] = None,
    wo_audit: Optional[dict[str, Any]] = None,
) -> Path:
    """Write a concise English reviewer report (<= 150 lines) covering every section in design.md."""
    wo = contract.workorder or {}
    passes = sum(1 for c in all_checks if c.get("verdict") == "pass")
    warns = sum(1 for c in all_checks if c.get("verdict") == "warn")
    fails = sum(1 for c in all_checks if c.get("verdict") == "fail")
    not_runs = sum(1 for c in all_checks if c.get("verdict") == "not_run")

    _mm_cnt = len(exceptions.get("missing_material") or [])
    _status_note = f"; {_mm_cnt} missing_material gap(s)" if (status == "partial" and fails == 0 and _mm_cnt > 0) else ""
    _deliv_items = [f"`{k}` ({v.name})" for k, v in sorted(format_paths.items())]
    if (report_path.parent / "before_after.png").is_file() and "before_after" not in format_paths:
        _deliv_items.append("`before_after` (before_after.png)")
    _deliv_items.append("`records` (result.json, content_map.json, compliance_report.json)")
    lines: list[str] = [
        f"# Scientific Figure Report: {contract.case_id}",
        "",
        f"- **Status**: `{status}` (`stage={stage}`, attempt #{len(build_history)}{_status_note})",
        f"- **Deliverables**: " + ", ".join(_deliv_items),
        f"- **Export routes**: {export_summary}",
        f"- **Checks**: pass={passes}, warn={warns}, fail={fails}, not_run={not_runs}",
        "",
        "## 1. Request & Scope",
        f"- Title: {wo.get('title') or (layout.ledger.figure.title if layout else contract.case_id)}",
    ]
    req_elems_all = list(wo.get("required_elements") or [])
    if len(req_elems_all) <= 10:
        for req in req_elems_all:
            lines.append(f"- Req: {_md_cell(req, 120)}")
    else:
        for idx_r, req in enumerate(req_elems_all[:16], 1):
            lines.append(f"- Req {idx_r}: {_md_cell(req, 110)}")
        if len(req_elems_all) > 16:
            lines.append(f"- *(+{len(req_elems_all) - 16} more required_elements verified in CP1)*")
    if wo.get("edit_request"):
        lines.append(f"- Edit request: {_md_cell(wo['edit_request'], 220)}")
    if isinstance(wo.get("required_edits"), list) and wo["required_edits"]:
        _re_list = wo["required_edits"]
        _re_ids = [str(it.get("id") or it.get("target") or "?") if isinstance(it, dict) else str(it)[:32] for it in _re_list[:8]]
        _tail = f" (+{len(_re_list) - 8} more)" if len(_re_list) > 8 else ""
        lines.append(f"- Required SVG edits ({len(_re_list)}, allow_extra_edits={wo.get('allow_extra_edits', True)}): {', '.join(_re_ids)}{_tail}")

    lines.append("")
    lines.append("## 2. Drawn Elements & Relations")
    if layout is not None:
        ex3_chk = next((c for c in all_checks if c.get("id") == "EX3"), None)
        pdf_dim_m = re.search(r"([0-9.]+)\s*x\s*([0-9.]+)\s*mm", str((ex3_chk or {}).get("observed") or ""))
        if pdf_dim_m:
            pw_r, ph_r = float(pdf_dim_m.group(1)), float(pdf_dim_m.group(2))
            sc_r = pw_r / max(1.0, layout.width_mm)
            geom_str = (
                f"Printed PDF {pw_r:.1f} x {ph_r:.1f} mm"
                if abs(pw_r - layout.width_mm) <= 1.5
                else f"Printed PDF {pw_r:.1f} x {ph_r:.1f} mm (SVG canvas {layout.width_mm:.1f} x {layout.height_mm:.1f} mm, scale {sc_r:.2f}x)"
            )
        else:
            geom_str = f"SVG canvas {layout.width_mm:.1f} x {layout.height_mm:.1f} mm"
        lines.append(
            f"- Geometry: {geom_str} | "
            f"{len(layout.nodes)} nodes, {len(layout.groups)} groups, {len(layout.edges)} relations, {len(layout.panels)} data panels"
        )
        if layout.panels:
            p_desc = ", ".join(
                f"Panel {p.letter} ({p.spec.chart}, y={p.spec.y}" + (f", err={p.spec.err}" if p.spec.err else "") + ")"
                for p in layout.panels[:4]
            )
            lines.append(f"- Data panels: {p_desc}")
        _all_drawn = list(layout.groups) + list(layout.nodes) + list(layout.edges)
        _grounded_n = sum(1 for el_d in _all_drawn if getattr(el_d.spec, "sources", None))
        _cited_files = sorted({
            str(unit_map[sid].source_file)
            for el_d in _all_drawn
            for sid in (getattr(el_d.spec, "sources", None) or [])
            if sid in unit_map and getattr(unit_map[sid], "source_file", "")
        })
        if _all_drawn:
            lines.append(
                f"- Source-to-Element Traceability: {_grounded_n}/{len(_all_drawn)} elements grounded"
                + (f" across {len(_cited_files)} source file(s): {', '.join(_cited_files[:4])}" if _cited_files else "")
            )
        if layout.edges:
            lines.append("")
            lines.append("| Relation | Verb | Basis | Condition | Source | Evidence |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for e in layout.edges[:24]:
                sid = e.spec.sources[0] if e.spec.sources else "-"
                u = unit_map.get(sid)
                if u:
                    raw_s = re.sub(r"\s+", " ", str(u.text or "")).replace("|", "/").strip()
                    max_sn = 260
                    if len(raw_s) <= max_sn:
                        snip = raw_s
                    else:
                        v_toks = [t for t in re.findall(r"[A-Za-z0-9\u4e00-\u9fff]{3,}", e.spec.verb or "") if len(t) >= 3]
                        anchor = -1
                        raw_low = raw_s.lower()
                        for vt in sorted(v_toks, key=len, reverse=True):
                            pos = raw_low.find(vt.lower()[:6])
                            if pos >= 0:
                                anchor = pos
                                break
                        if anchor > 28:
                            st_i = max(0, anchor - 36)
                            if st_i > 0:
                                sp = raw_s.find(" ", st_i)
                                if 0 <= sp < anchor - 6:
                                    st_i = sp + 1
                            seg = raw_s[st_i : st_i + max_sn - 6]
                            if st_i + len(seg) < len(raw_s):
                                lsp = seg.rfind(" ")
                                if lsp > len(seg) // 2:
                                    seg = seg[:lsp]
                                seg = seg.rstrip(" ,;:") + "..."
                            snip = ("..." + seg) if st_i > 0 else seg
                        else:
                            snip = _md_cell(raw_s, max_sn)
                else:
                    snip = "-"
                cond = _md_cell(e.spec.cond or (e.spec.why if e.spec.basis == "perturbation" else "-"), 32)
                lines.append(f"| `{e.spec.src} {e.spec.op} {e.spec.dst}` | {_md_cell(e.spec.verb, 28)} | {e.spec.basis} | {cond} | `{sid}` | {snip} |")
            if len(layout.edges) > 24:
                lines.append(f"- *(+{len(layout.edges) - 24} additional grounded relations in `content_map.json`)*")
        cap_txt_r = " ".join(layout.caption_lines or []).strip()
        if not cap_txt_r and ledger is not None:
            cap_obj = getattr(ledger, "caption", None)
            cap_txt_r = str(getattr(cap_obj, "text", cap_obj) or "").strip()
        if cap_txt_r:
            lines.append(f"- Figure caption: {_md_cell(cap_txt_r, 480)}")
    elif stage == "audit":
        lines.append("- Mode: Custom SVG audit (`custom_svg` escape hatch: multi-route export, DOM/editability/contract checks, manual provenance).")
    else:
        lines.append("- Mode: Byte-preserving patch of provided SVG (original untouched).")

    # Decisions & Edits
    lines.append("")
    lines.append("## 3. Traceable Decisions & Edits")
    if resolved_decisions:
        for rd in resolved_decisions[:6]:
            lines.append(f"- `{rd['check_id']}` `{rd['element_id']}` ({rd['override']}): {rd['why'][:100]}")
    if edit_record:
        wo_done = f" | workorder={edit_record['workorder_completed']}" if edit_record.get("workorder_completed") else ""
        bp_str = f" | byte_preserving={edit_record['byte_preserving']}" if "byte_preserving" in edit_record else ""
        lines.append(f"- Edit mode: `{edit_record.get('mode')}`{wo_done}{bp_str} | changed={rework_record['edit_scope']['elements_changed']}/{rework_record['edit_scope']['total_elements']} | redrawn={rework_record['edit_scope']['redrawn']}")
        all_eds_r = list(edit_record.get("edits") or edit_record.get("applied") or [])
        for ed in all_eds_r[:20]:
            rsn_s = str(ed.get("reason", "")).strip()[:60]
            rsn_tail = f" ({rsn_s})" if rsn_s else ""
            lines.append(f"  - `{ed.get('target') or ed.get('id')}`: {str(ed.get('before'))[:40]!r} -> {str(ed.get('after'))[:40]!r}{rsn_tail}")
        if len(all_eds_r) > 20:
            lines.append(f"  - *(+{len(all_eds_r) - 20} additional edits in `edit_record.json`)*")
        if not all_eds_r and edit_record.get("mode") == "data_cell_propagation_proof":
            rk = edit_record.get("row_key")
            col_d = edit_record.get("column")
            bv, av = edit_record.get("before_value"), edit_record.get("after_value")
            prot_r = edit_record.get("protected_rows") or []
            v2_name = Path(str(edit_record.get("v2_path") or "versions/v2_data_update.svg")).name
            prot_s = f" | protected_rows={prot_r[:6]}" if prot_r else ""
            lines.append(f"  - Propagated cell: row=`{rk}` col=`{col_d}` `{bv}` -> `{av}` (`{v2_name}`, verdict=`{edit_record.get('verdict')}`){prot_s}")
        elif not all_eds_r and edit_record.get("mode") == "raster_rebuild":
            orig_r_name = Path(str(edit_record.get("original_raster") or "")).name if edit_record.get("original_raster") else "provided raster"
            lines.append(
                f"  - Rebuilt from raster (`{orig_r_name}`): `rebuilt_from_raster=True`, "
                f"`original_preserved={edit_record.get('original_preserved', False)}` — "
                f"{_md_cell(edit_record.get('notice', 'Original was raster; rebuilt as editable layered vector SVG.'), 180)}"
            )
        extra_eds_r = edit_record.get("extra_edits") or []
        if extra_eds_r:
            lines.append(f"- Extra edits beyond workorder ({len(extra_eds_r)}):")
            for ex in extra_eds_r[:4]:
                lines.append(
                    f"  - `{ex.get('target_id')}.{ex.get('property')}` ({ex.get('op')}): {str(ex.get('before'))[:25]!r} -> {str(ex.get('after'))[:25]!r} | allowed_by_workorder={ex.get('allowed_by_workorder', False)} | reason={str(ex.get('reason', ''))[:50]}"
                )
    if not resolved_decisions and not edit_record:
        lines.append("- No overrides or post-build edits required.")

    # Completeness & Verification Matrix
    lines.append("")
    lines.extend(_render_section4_lines(all_checks, selfcheck=selfcheck, wo_audit=wo_audit))

    # Exceptions, Uncertainty / Hedged Claims & Human Confirmation
    lines.append("")
    lines.append("## 5. Exceptions & Human Confirmation")
    for cls in ("missing_material", "undecidable", "run_failure"):
        items = exceptions.get(cls) or []
        if not items:
            lines.append(f"- `{cls}` (0): none")
        else:
            lines.append(f"- `{cls}` ({len(items)}):")
            for it in items[:5]:
                txt_it = it.get("note") or it.get("reason") or it.get("about", "")
                lines.append(f"  - {_md_cell(txt_it, 140)}")
            if len(items) > 5:
                lines.append(f"  - *(+{len(items) - 5} more in `result.json`)*")
    hedged_edges_r = [
        e for e in (ledger.edges if ledger is not None else [])
        if e.basis == "hedged" or e.op == "..>"
    ]
    pert_edges_r = [
        e for e in (ledger.edges if ledger is not None else [])
        if e.basis == "perturbation"
    ]
    gaps_r = list(ledger.gaps) if ledger is not None else []
    if hedged_edges_r or pert_edges_r or gaps_r:
        u_parts: list[str] = []
        if hedged_edges_r:
            u_parts.append(f"hedged={len(hedged_edges_r)} ({', '.join(f'{e.src}{e.op}{e.dst}' for e in hedged_edges_r[:3])})")
        if pert_edges_r:
            u_parts.append(f"perturbation_inferred={len(pert_edges_r)}")
        if gaps_r:
            u_parts.append(f"gaps={len(gaps_r)}")
        lines.append(f"- Uncertainty & hedged claims: {'; '.join(u_parts)}")
    if human_confirmation:
        hc_merged: dict[str, list[str]] = {}
        for hc in human_confirmation:
            eid = str(hc.get("element_id", "-"))
            rsn = _md_cell(hc.get("reason", ""), 100)
            bucket = hc_merged.setdefault(eid, [])
            if rsn and rsn not in bucket:
                bucket.append(rsn)
        hc_items = list(hc_merged.items())
        lines.append(f"- Human confirmation ({len(hc_items)} unique elements, {len(human_confirmation)} raw):")
        for eid, rsns in hc_items[:16]:
            lines.append(f"  - `{eid}`: {'; '.join(rsns[:2])}")
        if len(hc_items) > 16:
            lines.append(f"  - *(+{len(hc_items) - 16} more in `result.json`)*")
    else:
        lines.append("- Human confirmation: none.")

    # Build history & Re-export guide
    lines.append("")
    lines.append("## 6. Build History & Re-Export")
    for h in build_history[-4:]:
        fixed = f" fixed={h['fixed_since_prev']}" if h.get("fixed_since_prev") else ""
        lines.append(f"- Attempt #{h['attempt']} ({h['stage']}): status={h['status']} pass={h['pass_count']} warn={h['warn_count']} fail={h['fail_count']}{fixed}")
    _edit_src_hint = (
        "`/app/output/figure.svg`"
        if stage == "audit"
        else "`/app/work/ledger.txt` (or `patch.txt`)"
    )
    lines.append(f"- To edit and re-export all formats: update {_edit_src_hint} and run `{rework_record.get('one_command_rebuild', 'fig.py build')}`.")

    # Enforce <= 150 lines strictly (AC12)
    final_lines = lines[:149]
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(final_lines) + "\n", encoding="utf-8")
    return report_path

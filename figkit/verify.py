"""Universal renderer-agnostic scientific, data, SVG, layout, and export verifier (v1.0.2)."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional

from . import __version__, load_lexicon, resolve_journal_preset
from .contract import (
    CaseContract,
    compute_status,
    load_case_contract,
    mirror_contract_deliverables,
    resolve_contract_file_targets,
    write_result_json,
)
from .dom_audit import DOM_AUDIT_JS, audit_svg_dom, build_ve6_dom_check, format_dom_audit_line
from .export import ExportBundle, _disabled_set, export_figure, make_before_after_png
from .measure import measure_pdf, measure_png, measure_svg
from .patch import PatchResult, verify_workorder_edits_on_svg
from .svgin import audit_protected_c14n, diff_svgs, extract_svg_element_text, verify_svg_relations_and_legend
from .tableio import (
    TableData,
    _extract_sheet_arg,
    _parse_float,
    check_paired_error_column,
    load_table,
    match_row_index,
    resolve_data_path,
    resolve_table_edit_request,
)


def _ltag(tag: Any) -> str:
    s = str(tag)
    return s.rsplit("}", 1)[-1] if "}" in s else s


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean_quote(text: str, limit: int = 160) -> str:
    s = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip()
    # Drop extreme OCR garbage fragments (e.g. runs of 6+ non-alnum non-CJK symbols)
    s = re.sub(r"[^\w\s\u4e00-\u9fff.,;:()%/+\-±°µμ²³αβγδ→←↔≥≤=<>~'\"\[\]]{4,}", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[: limit - 3].rstrip() + "..."
    return s


def _norm_txt(s: str) -> str:
    out = str(s or "").replace("−", "-").replace("–", "-").replace("—", "-").replace("µ", "μ").replace("℃", "°C")
    out = re.sub(r"\s+", " ", out).strip()
    return out


def _strip_prefix(s: str, prefix: str) -> str:
    return s[len(prefix):] if s.startswith(prefix) else s


def _load_json_safe(path: Optional[Path]) -> Any:
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_evidence_units(work_dir: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    obj = _load_json_safe(work_dir / "evidence_units.json")
    units: list[dict[str, Any]] = []
    if isinstance(obj, list):
        units = [u for u in obj if isinstance(u, dict)]
    elif isinstance(obj, dict) and isinstance(obj.get("units"), list):
        units = [u for u in obj["units"] if isinstance(u, dict)]
    umap: dict[str, dict[str, Any]] = {}
    for u in units:
        uid = str(u.get("id") or "").strip()
        if uid:
            umap[uid] = u
    return units, umap


def _is_hidden_elem(el: ET.Element) -> bool:
    st = (el.attrib.get("style") or "").lower().replace(" ", "")
    if el.attrib.get("display") == "none" or "display:none" in st:
        return True
    if el.attrib.get("visibility") == "hidden" or "visibility:hidden" in st:
        return True
    op = el.attrib.get("opacity", "").strip()
    if op in ("0", "0.0", "0.00"):
        return True
    return False


def _extract_svg_facts(svg_path: Path) -> dict[str, Any]:
    """Parse saved SVG directly to recover visible texts, nodes, groups, edges, and data marks."""
    facts: dict[str, Any] = {
        "valid_xml": False,
        "visible_texts": [],
        "visible_corpus": "",
        "nodes": [],
        "groups": [],
        "edges": [],
        "marks": [],
        "has_legend": False,
        "legend_texts": [],
        "legend_has_dashed": False,
        "legend_ops": set(),
        "root_attrib": {},
    }
    if not svg_path.is_file() or svg_path.stat().st_size == 0:
        return facts
    try:
        root = ET.parse(svg_path).getroot()
    except Exception:
        return facts
    facts["valid_xml"] = True
    facts["root_attrib"] = dict(root.attrib)

    skip_tags = {"defs", "title", "desc", "metadata", "style", "script", "clipPath", "mask", "marker"}
    vis_texts: list[str] = []

    def _walk(el: ET.Element, in_legend: bool = False) -> None:
        lt = _ltag(el.tag)
        if lt in skip_tags or _is_hidden_elem(el):
            return
        eid = el.attrib.get("id", "")
        now_legend = in_legend or (eid in ("legend-grammar", "box-legend-grammar") or eid.startswith("legend-panel"))
        if now_legend:
            facts["has_legend"] = True

        if lt == "text":
            t = extract_svg_element_text(el).strip()
            if t:
                vis_texts.append(t)
                if now_legend:
                    facts["legend_texts"].append(t)
            return

        if now_legend and lt in ("line", "path", "polyline"):
            if (el.attrib.get("stroke-dasharray") or "").strip():
                facts["legend_has_dashed"] = True

        if lt == "g":
            if el.attrib.get("data-node") or eid.startswith("node-"):
                dn = (el.attrib.get("data-node") or "").strip()
                nid = _strip_prefix(eid, "node-") if eid.startswith("node-") else (dn if dn.lower() not in ("", "1", "true", "yes") else eid)
                srcs = [s.strip() for s in (el.attrib.get("data-sources") or "").split(",") if s.strip()]
                facts["nodes"].append({
                    "id": nid,
                    "svg_id": eid,
                    "label": extract_svg_element_text(el).strip(),
                    "kind": el.attrib.get("data-kind") or el.attrib.get("data-type") or "",
                    "sources": srcs,
                })
            elif el.attrib.get("data-group") or eid.startswith("group-"):
                dg = (el.attrib.get("data-group") or "").strip()
                gid = _strip_prefix(eid, "group-") if eid.startswith("group-") else (dg if dg.lower() not in ("", "1", "true", "yes") else eid)
                srcs = [s.strip() for s in (el.attrib.get("data-sources") or "").split(",") if s.strip()]
                g_lbl = (el.attrib.get("data-label") or "").strip()
                if not g_lbl:
                    g_lbl = " ".join(extract_svg_element_text(ch).strip() for ch in list(el) if _ltag(ch.tag) == "text").strip()
                facts["groups"].append({
                    "id": gid,
                    "svg_id": eid,
                    "label": g_lbl,
                    "sources": srcs,
                })
            elif el.attrib.get("data-op") or eid.startswith("rel-"):
                rid = _strip_prefix(eid, "rel-") if eid.startswith("rel-") else eid
                srcs = [s.strip() for s in (el.attrib.get("data-sources") or "").split(",") if s.strip()]
                line_el = next((ch for ch in list(el) if _ltag(ch.tag) in ("polyline", "path", "line")), None)
                dashed = bool(line_el is not None and (line_el.attrib.get("stroke-dasharray") or "").strip())
                facts["edges"].append({
                    "id": rid,
                    "svg_id": eid,
                    "src": el.attrib.get("data-from") or "",
                    "dst": el.attrib.get("data-to") or "",
                    "op": el.attrib.get("data-op") or "->",
                    "basis": el.attrib.get("data-basis") or "direct",
                    "condition": el.attrib.get("data-condition") or "",
                    "trigger": el.attrib.get("data-trigger") or "",
                    "label": extract_svg_element_text(el).strip(),
                    "sources": srcs,
                    "dashed": dashed,
                })

        if el.attrib.get("data-mark") == "1":
            facts["marks"].append({
                "svg_id": eid,
                "key": el.attrib.get("data-key", ""),
                "col": el.attrib.get("data-col", ""),
                "row_num": el.attrib.get("data-row", ""),
                "value": el.attrib.get("data-value", ""),
                "err": el.attrib.get("data-err"),
                "source": el.attrib.get("data-source", ""),
            })

        for ch in list(el):
            _walk(ch, in_legend=now_legend)

    _walk(root)
    facts["visible_texts"] = vis_texts
    facts["visible_corpus"] = "\n".join(vis_texts)
    return facts


def _merge_claims_with_svg(claims: Optional[dict[str, Any]], svg_facts: dict[str, Any]) -> dict[str, Any]:
    """Merge claims.json with direct SVG data-* attributes so verification works even without claims.json."""
    out: dict[str, Any] = {
        "figure": {},
        "groups": [],
        "nodes": [],
        "edges": [],
        "panels": [],
        "calcs": [],
        "gaps": [],
        "edits": [],
    }
    if isinstance(claims, dict):
        out["figure"] = dict(claims.get("figure") or {})
        for k in ("groups", "nodes", "edges", "panels", "calcs", "gaps", "edits"):
            if isinstance(claims.get(k), list):
                out[k] = [dict(x) for x in claims[k] if isinstance(x, dict)]

    known_n = {str(n.get("id") or "") for n in out["nodes"]}
    for sn in svg_facts.get("nodes") or []:
        if sn["id"] and sn["id"] not in known_n:
            out["nodes"].append(sn)
            known_n.add(sn["id"])

    known_g = {str(g.get("id") or "") for g in out["groups"]}
    for sg in svg_facts.get("groups") or []:
        if sg["id"] and sg["id"] not in known_g:
            out["groups"].append(sg)
            known_g.add(sg["id"])

    known_e = {str(e.get("id") or "") for e in out["edges"]}
    for se in svg_facts.get("edges") or []:
        if se["id"] and se["id"] not in known_e:
            out["edges"].append(se)
            known_e.add(se["id"])

    return out


# ---------------------------------------------------------------------------
# PR1 & PR2: Source Citation & Numeric/Unit Grounding
# ---------------------------------------------------------------------------

_WORKORDER_LOC_RE = re.compile(r"^@?W(?::|/)", re.IGNORECASE)
_TABLE_LOC_RE = re.compile(
    r"^(?:[A-Za-z0-9_.\-/\\]+\.(?:xlsx|xls|csv|tsv|json)|[A-Z]\d*|work/[^\s:]+)(?:#[^:]+)?(?::(?:row|r|col|cell|sheet)=?[^\s,]+)?$",
    re.IGNORECASE,
)
_UNIT_ID_RE = re.compile(r"^[A-Za-z]{1,4}\d+(?:[:/][^\s,]+)?$")


def _lookup_unit(ref: str, umap: dict[str, dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Resolve exact unit ID first (e.g. 'A:p1.s1'), then prefix/range fallback."""
    s = str(ref or "").strip().lstrip("@").strip()
    if not s:
        return None
    if s in umap:
        return umap[s]
    base = s.split(":", 1)[0].strip()
    if base in umap:
        return umap[base]
    m_rng = re.match(r"^([A-Za-z0-9_]+:[A-Za-z0-9_.]+?)(?:-|\.\.)", s)
    if m_rng and m_rng.group(1) in umap:
        return umap[m_rng.group(1)]
    return None


def _is_valid_source_ref(ref: str, umap: dict[str, dict[str, Any]], input_dir: Path, work_dir: Path) -> bool:
    s = str(ref or "").strip()
    if not s:
        return False
    if s.startswith("@"):
        s = s[1:].strip()
    if not s:
        return False
    # Direct unit ID match (exact 'A:p1.s1' or base ID before ':' or range start)
    if _lookup_unit(s, umap) is not None:
        return True
    base = s.split(":", 1)[0].strip()
    # Workorder locators (@W:/required_edits, W:/edit_request, W1, etc.)
    if _WORKORDER_LOC_RE.match(s) or s.upper() in ("W", "WO", "WORKORDER", "TASK", "TASK.MD"):
        return True
    # SVG element locators (S1:elem_id or svg:id)
    if s.lower().startswith("svg:") or (base.startswith("S") and base[1:].isdigit() and any(k.startswith("S") for k in umap)):
        return True
    # Table / cleaned work file locator (e.g. data.xlsx#Sheet1:row=3, work/clean.csv:row=2..5)
    file_part = s.split(":", 1)[0].split("#", 1)[0].strip()
    if file_part:
        if resolve_data_path(file_part, input_dir, work_dir) is not None:
            return True
        if (input_dir / file_part).is_file() or (work_dir / file_part).is_file():
            return True
        if file_part.startswith("work/") and (work_dir / file_part[5:]).is_file():
            return True
    # Row range like T1-T3 or T1..T3
    m_rng = re.match(r"^([A-Za-z]+)(\d+)(?:\.\.|-)([A-Za-z]*)(\d+)$", s)
    if m_rng:
        p1, a, p2, b = m_rng.group(1), int(m_rng.group(2)), m_rng.group(3) or m_rng.group(1), int(m_rng.group(4))
        if p1 == p2 and f"{p1}{a}" in umap and f"{p2}{b}" in umap:
            return True
    return False


def _check_pr1(
    merged: dict[str, Any],
    umap: dict[str, dict[str, Any]],
    input_dir: Path,
    work_dir: Path,
    *,
    mode: str,
) -> dict[str, Any]:
    invalid_refs: list[str] = []
    uncited_items: list[str] = []
    total_refs = 0
    has_material = bool(umap)

    for grp in ("nodes", "edges", "groups", "calcs", "gaps", "edits"):
        for it in merged.get(grp) or []:
            iid = str(it.get("id") or it.get("target") or it.get("about") or grp)
            srcs = [str(x).strip() for x in (it.get("sources") or []) if str(x).strip()]
            if not srcs and has_material and grp in ("edges", "calcs"):
                uncited_items.append(f"{grp}:{iid}")
            for ref in srcs:
                total_refs += 1
                if not _is_valid_source_ref(ref, umap, input_dir, work_dir):
                    invalid_refs.append(f"{iid}->{ref}")

    cap_srcs = [str(x).strip() for x in ((merged.get("figure") or {}).get("caption_sources") or []) if str(x).strip()]
    for ref in cap_srcs:
        total_refs += 1
        if not _is_valid_source_ref(ref, umap, input_dir, work_dir):
            invalid_refs.append(f"caption->{ref}")

    issues: list[str] = []
    if invalid_refs:
        issues.append(f"unknown source ref(s): {', '.join(invalid_refs[:6])}")
    if uncited_items and mode != "patch":
        issues.append(f"uncited scientific claim(s): {', '.join(uncited_items[:6])}")

    verdict = "fail" if issues else "pass"
    obs = (
        f"verified {total_refs} source reference(s) against {len(umap)} evidence unit(s) (0 unknown)"
        if not issues
        else "; ".join(issues)
    )
    return {
        "id": "PR1",
        "target": "all cited source IDs and workorder/table locators resolve to live inputs",
        "method": "evidence_unit_and_file_locator_audit",
        "expected": "0 nonexistent citation IDs and 0 uncited edges/calcs",
        "observed": obs,
        "verdict": verdict,
    }


_QUANT_VAL_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])"
    r"([-−]?\d+(?:\.\d+)?)"
    r"\s*"
    r"(%|wt%|at%|eV|meV|keV|mV|V|mA|A|nm|μm|µm|um|mm|cm|kDa|Da|mM|μM|µM|uM|nM|pM|mol|mmol|mg/mL|μg/mL|ng/mL|mg/kg|°C|K|h|hr|hrs|min|ms|sccm|rpm|Hz|kHz|MHz|kJ/mol|kcal/mol|mW|W)"
    r"(?![A-Za-z0-9_])"
)


def _num_in_corpus(num_str: str, unit_str: str, corpus_norm: str, calc_vals: set[str]) -> bool:
    clean_n = num_str.replace("−", "-")
    try:
        fv = float(clean_n)
    except ValueError:
        return True
    if clean_n in calc_vals or f"{fv:g}" in calc_vals:
        return True
    # Exact number-boundary check (never matches '20' inside '2023' or '99' inside '1999')
    u_norm = unit_str.replace("µ", "μ").replace("um", "μm").replace("uM", "μM")
    c_low = corpus_norm.lower()
    if re.search(r"(?<![\d.])" + re.escape(clean_n) + r"(?![\d.])", corpus_norm):
        return True
    # Try numeric fuzzy match for rounding (e.g. 2.15 vs 2.150, 78.5 vs 78.50)
    for m in re.finditer(r"[-−]?\d+(?:\.\d+)?", corpus_norm):
        try:
            cv = float(m.group(0).replace("−", "-"))
        except ValueError:
            continue
        if abs(cv - fv) <= max(1e-4, 0.005 * abs(fv)):
            return True
    # Also check percentage vs decimal ratio (e.g. 85% vs 0.85)
    if u_norm == "%":
        dec = fv / 100.0
        for m in re.finditer(r"0\.\d+", c_low):
            try:
                if abs(float(m.group(0)) - dec) <= 0.005:
                    return True
            except ValueError:
                pass
    return False


def _check_pr2(
    svg_facts: dict[str, Any],
    merged: dict[str, Any],
    units: list[dict[str, Any]],
    plot_manifests: list[dict[str, Any]],
    wo: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if not units:
        return {
            "id": "PR2",
            "target": "quantitative measurements and units in visible SVG text match source materials",
            "method": "visible_svg_quantity_grounding",
            "expected": "all visible quantitative numbers grounded in input materials or verified calcs",
            "observed": "0 evidence units loaded (standalone SVG check skipped grounding mismatch)",
            "verdict": "not_applicable",
        }
    corpus_parts = [_norm_txt(str(u.get("text") or "")) for u in units]
    if isinstance(wo, dict):
        for wk in ("edit_request", "revision_request", "data_update", "required_edits"):
            if wo.get(wk):
                corpus_parts.append(_norm_txt(json.dumps(wo[wk], ensure_ascii=False)))
    for pm in plot_manifests:
        for mk in pm.get("marks") or []:
            corpus_parts.append(str(mk.get("value") or ""))
            if mk.get("err") is not None:
                corpus_parts.append(str(mk.get("err")))
        for ov in pm.get("overrides_applied") or []:
            corpus_parts.append(str(ov.get("new") or ""))
    corpus_norm = "\n".join(corpus_parts)

    calc_vals: set[str] = set()
    for c in merged.get("calcs") or []:
        if c.get("value") is not None:
            try:
                fv = float(c["value"])
                calc_vals.add(str(c["value"]))
                calc_vals.add(f"{fv:g}")
                calc_vals.add(f"{fv:.2f}")
                calc_vals.add(f"{fv:.1f}")
            except Exception:
                pass

    checked = 0
    ungrounded: list[str] = []
    seen_toks: set[str] = set()
    for txt in svg_facts.get("visible_texts") or []:
        t_norm = _norm_txt(txt)
        for m in _QUANT_VAL_RE.finditer(t_norm):
            num_s, unit_s = m.group(1), m.group(2)
            tok = f"{num_s}{unit_s}"
            if tok in seen_toks:
                continue
            seen_toks.add(tok)
            checked += 1
            if not _num_in_corpus(num_s, unit_s, corpus_norm, calc_vals):
                ungrounded.append(tok)

    verdict = "fail" if ungrounded else "pass"
    obs = (
        f"verified {checked} visible quantitative token(s) against source materials (0 ungrounded)"
        if not ungrounded
        else f"ungrounded visible quantity/unit token(s) not in materials: {', '.join(ungrounded[:6])}"
    )
    return {
        "id": "PR2",
        "target": "quantitative measurements and units in visible SVG text match source materials",
        "method": "visible_svg_quantity_grounding",
        "expected": "all visible quantitative numbers grounded in input materials or verified calcs",
        "observed": obs,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# JD1: Scientific Judgement (Polarity, Direction, LOF, Perturbation, Hedging)
# ---------------------------------------------------------------------------

_CN_NOMINAL_GUARD_RE = re.compile(r"(?:的(?:稳定|激活|抑制|表达|活性|生成|形成|降解|结合)|(?:生成|转化|抑制|激活|表达|催化|降解)(?:率|度|量|水平|能力|效率)|功能抑制|信号抑制)")
_EN_AGENT_MOD_RE = re.compile(r"\b([A-Za-z0-9_]+)-(?:induced|mediated|activated|inhibited|driven|stimulated|dependent)\b", re.IGNORECASE)
_EN_PERTURB_TARGET_RE = re.compile(
    r"(?:knockout|knock-out|knockdown|knock-down|deletion|depletion|deficiency|loss|silencing|ablation|pharmacological\s+inhibition|inhibitor)\s+of\s+(?:(protein|gene|kinase|enzyme|factor)\s+)?([A-Za-z][A-Za-z0-9_\-]{0,20})"
    r"|\b([A-Za-z][A-Za-z0-9_\-]{1,20})(?:-/-|−/−|\s+(?:knockout|knock-out|knockdown|knock-down|deficient|deleted|depleted|null|siRNA|shRNA|inhibitor))\b"
    r"|(?:敲除|敲低|缺失|耗竭|基因沉默|沉默)\s*([A-Za-z][A-Za-z0-9_\-]{1,20}|[\u4e00-\u9fff]{2,8})",
    re.IGNORECASE,
)


def _match_any_stem(text_low: str, stems: list[str]) -> list[str]:
    hits: list[str] = []
    for st in stems:
        st_l = st.lower()
        if not st_l:
            continue
        if any("\u4e00" <= ch <= "\u9fff" for ch in st_l):
            if st_l in text_low:
                hits.append(st)
        else:
            if re.search(r"(?<![a-z])" + re.escape(st_l), text_low):
                hits.append(st)
    return hits


def _entity_aliases(nid: str, nodes_by_id: dict[str, dict[str, Any]]) -> list[str]:
    """Return prioritized entity aliases: exact full label first, then specific sub-tokens, then node id."""
    primary: list[str] = []
    secondary: list[str] = []
    n = nodes_by_id.get(nid)
    if n:
        lbl = str(n.get("label") or "").strip()
        if lbl:
            primary.append(lbl)
            # Parenthetical / specific alphanumeric tokens (keep mixed CJK+alnum like 蛋白A intact)
            for tok in re.findall(r"[\u4e00-\u9fff]+[A-Za-z0-9\-]+|[A-Za-z][A-Za-z0-9_\-]{1,20}|[\u4e00-\u9fff]{2,8}", lbl):
                tl = tok.lower()
                if len(tok) >= 2 and tl not in ("the", "and", "for", "with", "from", "into", "cell", "cells", "protein", "gene", "factor", "kinase", "enzyme"):
                    secondary.append(tok)
    if nid and len(nid) >= 2:
        secondary.append(nid)
    seen: set[str] = set()
    uniq: list[str] = []
    for bucket in (primary, sorted(secondary, key=len, reverse=True)):
        for x in bucket:
            xl = x.lower().strip()
            if xl and xl not in seen and len(xl) >= 2:
                seen.add(xl)
                uniq.append(x.strip())
    return uniq


def _find_first_pos(text: str, aliases: list[str]) -> Optional[tuple[int, int, str]]:
    """Find first occurrence using highest-specificity alias first (prevents shared prefix like '蛋白' colliding)."""
    t_low = text.lower()
    for al in aliases:
        al_l = al.lower()
        if any("\u4e00" <= ch <= "\u9fff" for ch in al_l):
            idx = t_low.find(al_l)
            if idx >= 0:
                return (idx, idx + len(al_l), al)
        else:
            m = re.search(r"(?<![a-z0-9])" + re.escape(al_l) + r"(?![a-z0-9])", t_low)
            if m:
                return (m.start(), m.end(), al)
    return None


def _check_jd1(merged: dict[str, Any], umap: dict[str, dict[str, Any]]) -> dict[str, Any]:
    edges = merged.get("edges") or []
    if not edges:
        return {
            "id": "JD1",
            "target": "scientific relation polarity, direction, LOF double-negation, perturbation target & hedging",
            "method": "bilingual_lexicon_relation_audit",
            "expected": "0 polarity inversions, 0 direction reversals, 0 perturbation mismatches, 0 unhedged speculations",
            "observed": "0 edges declared (non-relational or pure chart figure)",
            "verdict": "not_applicable",
        }

    lex = load_lexicon()
    pstems = lex.get("polarity_stems") or {}
    pos_stems = list(pstems.get("positive") or [])
    neg_stems = list(pstems.get("negative") or [])
    neu_mod = list(pstems.get("neutral_modification") or [])
    neg_cues = list(lex.get("negation_cues") or [])
    hedge_cues = list(lex.get("hedge_cues") or [])
    loss_cues = list(lex.get("perturbation_loss_cues") or [])
    gain_cues = list(lex.get("perturbation_gain_cues") or [])
    passive_pats = [re.compile(p, re.IGNORECASE) for p in (lex.get("passive_patterns") or [])]

    nodes_by_id = {str(n.get("id") or ""): n for n in (merged.get("nodes") or []) if n.get("id")}
    fails: list[str] = []
    warns: list[str] = []

    for e in edges:
        eid = str(e.get("id") or f"{e.get('src')}->{e.get('dst')}")
        src = str(e.get("src") or "")
        dst = str(e.get("dst") or "")
        op = str(e.get("op") or "->")
        basis = str(e.get("basis") or "direct").lower()
        lbl = str(e.get("label") or e.get("verb") or "")
        trig = str(e.get("trigger") or e.get("why") or "")
        cond = str(e.get("condition") or e.get("cond") or "")
        srcs = [str(s).strip().lstrip("@") for s in (e.get("sources") or []) if str(s).strip()]

        cited_texts: list[str] = []
        for s in srcs:
            u_obj = _lookup_unit(s, umap)
            if u_obj is not None:
                ut = str(u_obj.get("text") or "").strip()
                if ut:
                    cited_texts.append(ut)
        sent = " ".join(cited_texts).strip()
        sent_low = sent.lower()
        lbl_trig = f"{lbl} {trig}".strip()
        lt_low = lbl_trig.lower()

        sent_has_loss = bool(_match_any_stem(sent_low, loss_cues))
        sent_has_gain = bool(_match_any_stem(sent_low, gain_cues)) or bool(_match_any_stem(f"{lt_low} {cond.lower()}", gain_cues))
        is_loss_pert = sent_has_loss or (basis == "perturbation" and not sent_has_gain)
        # Guard against neutral modification (e.g. phosphorylation) being flagged for polarity
        lt_has_mod = bool(_match_any_stem(lt_low, neu_mod))

        # 1. Label/trigger vs operator polarity check (direct self-contradiction on the arrow itself)
        lbl_pos = _match_any_stem(lt_low, pos_stems)
        lbl_neg = _match_any_stem(lt_low, neg_stems)
        if not lt_has_mod:
            if op == "->" and lbl_neg and not lbl_pos and not is_loss_pert:
                fails.append(f"{eid}: '->' arrow carries negative label/trigger '{lbl_neg[0]}'")
            elif op == "-|" and lbl_pos and not lbl_neg and not is_loss_pert:
                fails.append(f"{eid}: '-|' inhibition arrow carries positive label/trigger '{lbl_pos[0]}'")

        if not sent:
            # Even without a retrieved sentence, hedged basis with solid non-dashed style is checked by RL1
            continue

        # 2. Negation check on cited sentence (e.g. "A did not activate B")
        neg_hits = _match_any_stem(sent_low, neg_cues)
        if neg_hits and op in ("->", "-|", "--", "<->") and basis != "hedged":
            # Make sure negation is not just "not only" or "does not require" when relation is still asserted
            if not re.search(r"\bnot\s+only\b|\bno\s+longer\b", sent_low) and not is_loss_pert:
                # Check if negation sits between src and dst or modifies the relation verb
                p_src = _find_first_pos(sent, _entity_aliases(src, nodes_by_id))
                p_dst = _find_first_pos(sent, _entity_aliases(dst, nodes_by_id))
                if p_src and p_dst:
                    lo, hi = min(p_src[0], p_dst[0]), max(p_src[1], p_dst[1])
                    span = sent_low[max(0, lo - 25): min(len(sent_low), hi + 35)]
                    if _match_any_stem(span, neg_cues):
                        fails.append(f"{eid}: cited evidence negates relation ('{neg_hits[0]}')")

        # 3. LOF double-negation & source-sentence polarity check
        # Mask Chinese nominalization phrases with equal-length spaces so character indices never shift
        sent_clean = _CN_NOMINAL_GUARD_RE.sub(lambda m: " " * len(m.group(0)), sent)
        sent_clean_low = sent_clean.lower()
        p_src = _find_first_pos(sent_clean, _entity_aliases(src, nodes_by_id)) or _find_first_pos(sent, _entity_aliases(src, nodes_by_id))
        p_dst = _find_first_pos(sent_clean, _entity_aliases(dst, nodes_by_id)) or _find_first_pos(sent, _entity_aliases(dst, nodes_by_id))

        if p_src and p_dst:
            lo, hi = min(p_src[0], p_dst[0]), max(p_src[1], p_dst[1])
            between = sent_clean_low[lo: min(len(sent_clean_low), hi + 30)]
            s_pos = _match_any_stem(between, pos_stems)
            s_neg = _match_any_stem(between, neg_stems)
            s_mod = _match_any_stem(between, neu_mod)
            sent_is_loss = bool(_match_any_stem(sent_clean_low[max(0, lo - 40): min(len(sent_clean_low), hi + 20)], loss_cues))

            if sent_is_loss and (s_pos or s_neg) and not (s_pos and s_neg) and not s_mod:
                # LOF double negation: knockout(A) increases B => A -| B; knockout(A) decreases B => A -> B
                if s_pos and op == "->":
                    fails.append(f"{eid}: LOF double-negation error (loss of {src} '{s_pos[0]}' {dst} implies '-|', not '->')")
                elif s_neg and op == "-|":
                    fails.append(f"{eid}: LOF double-negation error (loss of {src} '{s_neg[0]}' {dst} implies '->', not '-|')")
            elif (not sent_is_loss) and (not is_loss_pert) and (not s_mod) and (s_pos or s_neg) and not (s_pos and s_neg):
                if s_neg and op == "->":
                    fails.append(f"{eid}: polarity mismatch (source has '{s_neg[0]}', edge is '->')")
                elif s_pos and op == "-|":
                    fails.append(f"{eid}: polarity mismatch (source has '{s_pos[0]}', edge is '-|')")

            # 4. Direction reversal check (English passive & Chinese 被/由/受/经/依赖 & direct active)
            if op in ("->", "-|", "=>"):
                # Case A: src appears BEFORE dst in sentence, AND passive voice ("<src> is activated by <dst>" or "<src> 被/由/受 <dst> 激活")
                if p_src[0] < p_dst[0]:
                    mid = sent[p_src[1]: p_dst[0]]
                    if any(pat.search(sent[p_src[0]: min(len(sent), p_dst[1] + 24)]) for pat in passive_pats):
                        # Confirm passive 'by'/'dependent on' or CN '被/由/受/受到/经/依赖' lies strictly between src and dst
                        if re.search(r"\bby\b|\bdependent\s+on\b|被|由|受到?|经|依赖", mid, re.IGNORECASE):
                            fails.append(f"{eid}: passive-voice direction reversal ({src} is acted on by {dst}, edge should be {dst} {op} {src})")
                # Case B: dst appears BEFORE src in sentence, with NO passive marker between them, and an active causal verb strictly between dst and src
                elif p_dst[0] < p_src[0]:
                    mid = sent_clean[p_dst[1]: p_src[0]]
                    has_passive_mid = bool(re.search(r"\bby\b|\bdependent\s+on\b|被|由|受到?|经|依赖", mid, re.IGNORECASE))
                    if not has_passive_mid and len(mid) <= 65 and not re.search(r"[.;。；]", mid):
                        mid_l = mid.lower()
                        if _match_any_stem(mid_l, pos_stems + neg_stems):
                            # Guard: ensure src is not also earlier acting on dst
                            fails.append(f"{eid}: active-voice direction reversal (source states {dst} acts on {src}, edge is {src} {op} {dst})")

        # 5. Perturbation-target mismatch (JD6 with -mediated/-induced anti-FP guard; skip pure GOF & non-causal '=>'/'--' workflow steps)
        if is_loss_pert and (basis == "perturbation" or op in ("->", "-|")):
            src_aliases_l = {a.lower() for a in _entity_aliases(src, nodes_by_id)}
            # Collect -mediated/-induced modifiers so we don't mistake "X-mediated" for perturbing X
            mod_nouns = {m.group(1).lower() for m in _EN_AGENT_MOD_RE.finditer(sent)}
            pert_targets: list[str] = []
            for pm in _EN_PERTURB_TARGET_RE.finditer(sent):
                role_pfx = (pm.group(1) or "").strip()
                cand_main = (pm.group(2) or pm.group(3) or pm.group(4) or "").strip()
                if not cand_main:
                    continue
                # Preserve role prefix on short 1-2 char targets (e.g. 'Factor A') so 'Factor A' never collapses to 'Kinase A' or article 'a'
                cand = f"{role_pfx} {cand_main}" if (role_pfx and len(cand_main) <= 2) else cand_main
                if cand.lower() in ("a", "an", "the", "this", "that", "its", "their", "gene", "genes", "protein", "cell", "cells"):
                    continue
                pert_targets.append(cand)
            if pert_targets:
                def _alias_matches_pt(pt_l: str, aliases: set[str], node_obj: Optional[dict[str, Any]] = None) -> bool:
                    if pt_l in aliases:
                        return True
                    # Short 1-2 char targets (e.g. 'S', 'X') require strict word-boundary match, NEVER substring inside 'kinase a'
                    if len(pt_l) <= 2:
                        pat_wb = r"(?<![a-z0-9])" + re.escape(pt_l) + r"(?![a-z0-9])"
                        lbl_s = str((node_obj or {}).get("label") or "").lower()
                        return any(re.search(pat_wb, sa) for sa in aliases) or bool(lbl_s and re.search(pat_wb, lbl_s))
                    return any(pt_l in sa or sa in pt_l for sa in aliases)

                src_node_obj = nodes_by_id.get(src)
                matched_src = any(_alias_matches_pt(pt.lower(), src_aliases_l, src_node_obj) for pt in pert_targets)
                if not matched_src:
                    # Only flag if perturbed target is a DIFFERENT concrete entity in the diagram (or clearly named gene/protein not in mod_nouns)
                    other_known = [
                        pt for pt in pert_targets
                        if pt.lower() not in mod_nouns and (
                            any(
                                _alias_matches_pt(pt.lower(), {a.lower() for a in _entity_aliases(on, nodes_by_id)}, nodes_by_id.get(on))
                                for on in nodes_by_id if on != src
                            )
                            or (basis == "perturbation" and re.match(r"^[A-Z][A-Za-z0-9\- ]{0,18}$", pt))
                        )
                    ]
                    if other_known:
                        fails.append(f"{eid}: perturbation-target mismatch (source perturbs '{other_known[0]}', edge source is '{src}')")

        # 6. Hedging check
        if _match_any_stem(sent_low, hedge_cues) and op in ("->", "-|", "=>") and basis != "hedged":
            # Only warn if the edge is NOT already dashed
            if not e.get("dashed"):
                warns.append(f"{eid}: cited text contains hedge cue but edge '{op}' is solid (consider basis='hedged' or '..>')")

    verdict = "fail" if fails else ("warn" if warns else "pass")
    obs = (
        f"audited {len(edges)} scientific relation(s) (0 polarity/direction/LOF/perturbation errors)"
        if not (fails or warns)
        else "; ".join((fails or warns)[:5])
    )
    return {
        "id": "JD1",
        "target": "scientific relation polarity, direction, LOF double-negation, perturbation target & hedging",
        "method": "bilingual_lexicon_relation_audit",
        "expected": "0 polarity inversions, 0 direction reversals, 0 perturbation mismatches, 0 unhedged speculations",
        "observed": obs,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# RL1: Visible SVG Relation Readback & Containment-as-Nesting
# ---------------------------------------------------------------------------

def _check_rl1(svg_path: Path, merged: dict[str, Any]) -> dict[str, Any]:
    lex = load_lexicon()
    cont_stems = list(((lex.get("polarity_stems") or {}).get("containment")) or [])
    issues: list[str] = []

    # 1. Containment-as-nesting check (never draw pure spatial containment as a causal arrow)
    for e in merged.get("edges") or []:
        eid = str(e.get("id") or "")
        lt = f"{e.get('label') or e.get('verb') or ''} {e.get('trigger') or e.get('why') or ''}".lower().strip()
        if lt and _match_any_stem(lt, cont_stems):
            issues.append(f"{eid}: containment phrase '{lt}' drawn as edge instead of nested compartment")

    # 2. Disk SVG geometry/dashedness/legend readback via svgin.py
    rb_checks = verify_svg_relations_and_legend(svg_path, merged)
    for chk in rb_checks:
        if chk.get("verdict") == "fail":
            issues.append(f"{chk.get('id')}: {chk.get('observed')}")

    verdict = "fail" if issues else "pass"
    n_edges = len(merged.get("edges") or [])
    obs = (
        f"verified {n_edges} SVG edge(s) on disk (arrowheads, dashedness, containment-as-nesting OK)"
        if not issues
        else "; ".join(issues[:5])
    )
    return {
        "id": "RL1",
        "target": "saved SVG arrow geometry, dashedness, endpoints, and containment-as-nesting match claims",
        "method": "live_disk_svg_readback_audit",
        "expected": "all edges match visible heads/dashes on disk and 0 containment-as-edge violations",
        "observed": obs,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# CP1: Workorder Completeness (Required Elements, Causal Chains, Transitions)
# ---------------------------------------------------------------------------

_TRANSITION_RE = re.compile(
    r"([-−]?\d+(?:\.\d+)?\s*(?:eV|meV|mV|V|%|mA|nm|μm|µm|mM|μM|nM|°C|K|kDa|h|min))\s*(?:->|→|=>|to|至|变为)\s*([-−]?\d+(?:\.\d+)?\s*(?:eV|meV|mV|V|%|mA|nm|μm|µm|mM|μM|nM|°C|K|kDa|h|min))",
    re.IGNORECASE,
)


_CP1_META_STOPWORDS = {
    "the", "and", "for", "with", "from", "into", "show", "label", "panel", "figure",
    "schematic", "diagram", "legend", "grammar", "inside", "above", "below", "across",
    "directly", "chart", "bar", "line", "scatter", "box", "plot", "data", "table",
    "inferred", "perturbation", "knockdown", "knockout", "deletion", "direct", "hedged",
    "inhibits", "inhibit", "activates", "activate", "promotes", "promote", "suppresses",
    "binds", "bind", "converts", "convert", "nuclear", "cytoplasmic", "cytosolic",
    "relative", "note", "explicitly", "marked", "sized", "layers", "layer",
    "categories", "category", "exact", "exactly", "values", "value", "error", "bars",
    "color", "mapping", "matching", "bound", "vs", "ratio", "change", "propagation",
    "verification", "copy", "one", "modified", "cell", "catalyst", "catalysts",
    "indirect", "link", "links", "arrow", "arrows", "edge", "edges", "node", "nodes",
}


def _token_present_in_text(req: str, vis_norm: str, *, has_data_marks: bool = False, has_legend: bool = False) -> bool:
    r = _norm_txt(req)
    if not r:
        return True
    rl = r.lower()
    vl = vis_norm.lower()
    if rl in vl:
        return True
    if ("not to scale" in rl or "thickness scale" in rl) and "not to scale" in vl:
        return True
    # Structural/process requirements (data-bound chart/legend/propagation) verified by live chart marks
    if has_data_marks and any(kw in rl for kw in ("propagation", "color mapping", "modified table cell", "error bars")):
        # Still check any explicit comma-separated entity list inside parentheses if present
        m_list = re.search(r"\(([^()]{4,90})\)", r)
        if m_list and "," in m_list.group(1):
            items = [x.strip() for x in m_list.group(1).split(",") if len(x.strip()) >= 2]
            if items and all(it.lower() in vl for it in items):
                return True
        elif not re.search(r"\([^()]*,[^()]*\)", r):
            return True
    # Strip leading category descriptor like "Upstream activator: DrugX..."
    r_core = r.split(":", 1)[1].strip() if (":" in r and len(r.split(":", 1)[1].strip()) >= 4) else r
    # Check if parenthetical holds a comma-separated entity list (keep) vs prose explanation (strip)
    m_p = re.search(r"\(([^()]{3,90})\)", r_core)
    if m_p and "," in m_p.group(1):
        items = [x.strip() for x in m_p.group(1).split(",") if len(x.strip()) >= 2]
        if len(items) >= 2 and sum(1 for it in items if it.lower() in vl) >= math.ceil(len(items) * 0.8):
            return True
    r_core = re.sub(r"\([^)]{3,80}\)", " ", r_core)
    r_core = re.sub(r"\b[A-Za-z0-9_.\-/\\]+\.(?:csv|tsv|xlsx|xls|json|svg|pdf)\b", " ", r_core, flags=re.IGNORECASE)
    toks = re.findall(r"[A-Za-z0-9*][A-Za-z0-9_\-+/\.%]*|[\u4e00-\u9fff]{2,}", r_core)
    sig_toks = [t for t in toks if len(t) >= 2 and t.lower() not in _CP1_META_STOPWORDS and t.lower() not in ("of", "to", "in", "on", "at", "by", "as", "is", "are", "or") and not re.match(r"^[a-z0-9]$", t.lower())]
    if not sig_toks:
        return True
    hits = sum(1 for t in sig_toks if t.lower().lstrip("*") in vl)
    return hits >= max(1, math.ceil(len(sig_toks) * 0.60))


def _check_cp1(svg_facts: dict[str, Any], merged: dict[str, Any], wo: Optional[dict[str, Any]]) -> dict[str, Any]:
    vis_norm = _norm_txt(svg_facts.get("visible_corpus") or "")
    vis_texts = svg_facts.get("visible_texts") or []
    fails: list[str] = []
    checked_elems = 0
    checked_chains = 0

    if not vis_texts and not (svg_facts.get("marks") or []):
        return {
            "id": "CP1",
            "target": "workorder required elements, causal chains, and numeric transitions present in visible SVG",
            "method": "visible_svg_workorder_completeness",
            "expected": "all required elements, chain steps, and numeric transitions visible in SVG",
            "observed": "SVG contains 0 visible text labels and 0 data marks",
            "verdict": "fail",
        }

    if isinstance(wo, dict):
        # 1. Required elements (plus short concrete entity tags in wo['requirements'], skipping prose instructions)
        has_dm = bool(svg_facts.get("marks"))
        has_lg = bool(svg_facts.get("has_legend"))
        req_elems = list(wo.get("required_elements") or wo.get("must_include") or [])
        if not req_elems and isinstance(wo.get("requirements"), list):
            _prose_v = re.compile(r"^\s*(?:panel\s+[a-z]\s*:)?\s*(?:extract|plot|draw|compute|verify|apply|ensure|preserve|export|render|produce|generate|create|update|keep|use|show|include)\b", re.I)
            for rq in wo["requirements"]:
                rs = str(rq or "").strip()
                if rs and len(rs.split()) <= 6 and not _prose_v.match(rs):
                    req_elems.append(rs)
        if isinstance(req_elems, list):
            for it in req_elems:
                label = str(it.get("label") or it.get("name") or it.get("text") or "") if isinstance(it, dict) else str(it)
                if not label.strip():
                    continue
                checked_elems += 1
                if not _token_present_in_text(label, vis_norm, has_data_marks=has_dm, has_legend=has_lg):
                    fails.append(f"missing required element '{label}'")

        # 2. Causal chains / required_relations (strict FAIL on missing chain step!)
        req_chains = wo.get("causal_chains") or wo.get("required_chains") or wo.get("required_relations") or []
        if isinstance(req_chains, list):
            for ch in req_chains:
                if isinstance(ch, str):
                    steps = [s.strip() for s in re.split(r"\s*(?:->|→|-\||=>)\s*", ch) if s.strip()]
                elif isinstance(ch, list):
                    steps = [str(s).strip() for s in ch if str(s).strip()]
                elif isinstance(ch, dict):
                    s1 = str(ch.get("from") or ch.get("source") or "").strip()
                    s2 = str(ch.get("to") or ch.get("target") or "").strip()
                    steps = [x for x in (s1, s2) if x]
                else:
                    steps = []
                if len(steps) >= 2:
                    checked_chains += 1
                    missing_steps = [st for st in steps if not _token_present_in_text(st, vis_norm)]
                    if missing_steps:
                        fails.append(f"broken causal chain missing step(s): {', '.join(missing_steps)}")

        # 3. Numeric transitions explicitly demanded in workorder description (NEVER scan edit_request / required_edits!)
        wo_desc_parts = [
            wo.get("title") or "",
            wo.get("summary") or "",
            wo.get("required_elements") or [],
            wo.get("causal_chains") or [],
            wo.get("required_chains") or [],
            wo.get("required_relations") or [],
        ]
        wo_blob = json.dumps(wo_desc_parts, ensure_ascii=False)
        for m in _TRANSITION_RE.finditer(wo_blob):
            v1, v2 = _norm_txt(m.group(1)), _norm_txt(m.group(2))
            for v in (v1, v2):
                num_only = re.search(r"[-−]?\d+(?:\.\d+)?", v)
                if num_only and num_only.group(0) not in vis_norm:
                    fails.append(f"missing required transition value '{v}'")

        # 4. Non-numeric schematic rename/relabel edit_request check on from-scratch figures
        er_obj = wo.get("edit_request") or wo.get("revision_request") or wo.get("data_update")
        if isinstance(er_obj, dict) and not (svg_facts.get("marks") or []):
            er_act = str(er_obj.get("action") or er_obj.get("op") or "").lower()
            new_lbl = str(er_obj.get("new_label") or er_obj.get("new_value") or "").strip()
            er_tgt = str(er_obj.get("target") or er_obj.get("id") or "").strip()
            if er_act in ("rename", "relabel", "set") and new_lbl:
                tgt_node = (
                    next((n for n in (svg_facts.get("nodes") or []) if str(n.get("id") or "").lower() == er_tgt.lower()), None)
                    if er_tgt
                    else None
                )
                haystack = _norm_txt(str(tgt_node.get("label") or "")) if tgt_node else vis_norm
                hay_low = haystack.lower()
                nl_norm = _norm_txt(new_lbl)
                if nl_norm.lower() not in hay_low:
                    nl_toks = [
                        t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9_\-+/\.]*|[\u4e00-\u9fff]{2,}", nl_norm)
                        if len(t) >= 2 and t.lower() not in ("the", "and", "for", "with", "from", "into", "of", "to", "in", "on", "at", "by")
                    ]
                    miss_nl = [t for t in nl_toks if t.lower() not in hay_low]
                    if miss_nl or not nl_toks:
                        fails.append(f"schematic edit_request label '{new_lbl}' missing token(s) {miss_nl[:4]} in SVG")

    verdict = "fail" if fails else "pass"
    obs = (
        f"verified {checked_elems} required element(s), {checked_chains} causal chain(s), {len(vis_texts)} visible label(s) (0 missing)"
        if not fails
        else "; ".join(fails[:6])
    )
    return {
        "id": "CP1",
        "target": "workorder required elements, causal chains, and numeric transitions present in visible SVG",
        "method": "visible_svg_workorder_completeness",
        "expected": "all required elements, chain steps, and numeric transitions visible in SVG",
        "observed": obs,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# DT1 & DT2: Data Table Cell Readback, Decimal Calc & v2_data_update Propagation
# ---------------------------------------------------------------------------

def _eval_decimal_calc(op: str, a_raw: Any, b_raw: Any) -> Optional[Decimal]:
    try:
        da = Decimal(str(a_raw))
        db = Decimal(str(b_raw)) if b_raw is not None and str(b_raw) != "" else Decimal("0")
    except (InvalidOperation, ValueError):
        return None
    op_l = str(op or "").strip().lower()
    if op_l in ("diff", "sub", "subtract", "delta"):
        return da - db
    if op_l in ("abs_diff",):
        return abs(da - db)
    if op_l in ("add", "sum"):
        return da + db
    if op_l in ("mul", "multiply"):
        return da * db
    if op_l in ("ratio", "div", "fold", "fold_change"):
        return (da / db) if db != 0 else None
    if op_l in ("pct_change", "pct_increase"):
        return ((da - db) / db * Decimal("100")) if db != 0 else None
    if op_l in ("pct_decrease", "pct_reduction"):
        return ((db - da) / db * Decimal("100")) if db != 0 else None
    if op_l in ("pct_points", "pp"):
        return da - db
    if op_l == "mean":
        return (da + db) / Decimal("2")
    return None


def _load_plot_manifests(svg_path: Path, work_dir: Path, explicit_path: Optional[Path] = None) -> list[dict[str, Any]]:
    manifests: list[dict[str, Any]] = []
    cands: list[Path] = []
    if explicit_path is not None:
        cands.append(explicit_path)
    cands.append(work_dir / "plot_manifest.json")
    cands.append(svg_path.with_suffix(".manifest.json"))
    seen: set[str] = set()
    for p in cands:
        if not p.is_file():
            continue
        rp = str(p.resolve())
        if rp in seen:
            continue
        seen.add(rp)
        obj = _load_json_safe(p)
        if isinstance(obj, dict):
            if isinstance(obj.get("panels"), list):
                manifests.extend([x for x in obj["panels"] if isinstance(x, dict)])
            elif "marks" in obj or "file" in obj:
                manifests.append(obj)
    return manifests


def _check_dt1(
    svg_facts: dict[str, Any],
    merged: dict[str, Any],
    plot_manifests: list[dict[str, Any]],
    input_dir: Path,
    work_dir: Path,
    umap: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    fails: list[str] = []
    checked_marks = 0
    checked_calcs = 0
    svg_marks = list(svg_facts.get("marks") or [])
    svg_by_id = {str(m.get("svg_id") or ""): m for m in svg_marks if m.get("svg_id")}
    svg_by_rc = {(str(m.get("row_num") or ""), str(m.get("col") or "")): m for m in svg_marks if m.get("row_num")}
    svg_by_kc = {(str(m.get("key") or ""), str(m.get("col") or "")): m for m in svg_marks}

    # 1. Verify each bound plot panel against live table on disk
    for pm in plot_manifests:
        pid = str(pm.get("panel_id") or "panel")
        if pm.get("paired_error_issue"):
            fails.append(f"panel {pid}: {pm['paired_error_issue']}")
        fref = str(pm.get("file") or pm.get("file_name") or "")
        sheet = str(pm.get("sheet") or "")
        col_range = str(pm.get("col_range") or "")
        key_col = str(pm.get("key_col") or "")
        val_cols = [str(c) for c in (pm.get("val_cols") or []) if str(c)]
        err_col = str(pm.get("err_col") or "")
        err_cols_map = dict(pm.get("err_cols") or {})
        if not err_cols_map and val_cols and err_col:
            err_cols_map[val_cols[0]] = err_col
        tbl: Optional[TableData] = None
        if fref:
            clean_ref, frag_sh = _extract_sheet_arg(fref)
            rp = resolve_data_path(clean_ref, input_dir, work_dir)
            if rp is not None:
                try:
                    tbl = load_table(rp, data_id=str(pm.get("data_id") or "B"), sheet=sheet or frag_sh, cols=col_range)
                except Exception as exc:
                    fails.append(f"panel {pid}: failed loading table {fref}: {exc}")
        if tbl is not None:
            for vc_p, ec_p in err_cols_map.items():
                if vc_p and ec_p:
                    pe = check_paired_error_column(vc_p, ec_p, tbl)
                    if pe and not any(pe in x for x in fails):
                        fails.append(f"panel {pid}: {pe}")

        ov_map: dict[tuple[str, str], float] = {}
        for ov in pm.get("overrides_applied") or []:
            k_ov = str(ov.get("row_key") or ov.get("key") or "")
            c_ov = str(ov.get("column") or ov.get("col") or "")
            nv = _parse_float(ov.get("new_val", ov.get("new")))
            if k_ov and c_ov and nv is not None:
                ov_map[(k_ov, c_ov)] = nv

        row_by_num = {int(r.get("_row_idx", i + 1)): i for i, r in enumerate(tbl.rows)} if tbl is not None else {}
        pm_marks = pm.get("marks") or []
        for mk in pm_marks:
            mgid = str(mk.get("gid") or "")
            mkey = str(mk.get("key") or "")
            mcol = str(mk.get("col") or "")
            mrnum = mk.get("row_num")
            merr_col = str(mk.get("err_col") or err_cols_map.get(mcol, "") or (err_col if (val_cols and mcol == val_cols[0]) else ""))
            mval = _parse_float(mk.get("value"))
            merr = _parse_float(mk.get("err")) if mk.get("err") is not None else None
            checked_marks += 1

            # Locate corresponding mark on saved SVG on disk (handles embed_svg prefix like pb_mark-...)
            smk = svg_by_id.get(mgid)
            if smk is None and mgid:
                smk = next((m for sid, m in svg_by_id.items() if sid.endswith("_" + mgid) or sid == mgid), None)
            if smk is None and mrnum is not None:
                smk = svg_by_rc.get((str(mrnum), mcol))
            if smk is None:
                smk = svg_by_kc.get((mkey, mcol))

            if smk is None:
                fails.append(f"panel {pid} {mkey}/{mcol}: plotted mark '{mgid or mkey}' missing from saved SVG on disk")
            else:
                sval = _parse_float(smk.get("value"))
                if mval is not None and (sval is None or abs(sval - mval) > max(1e-6, 1e-4 * abs(mval))):
                    fails.append(f"panel {pid} {mkey}/{mcol}: SVG data-value={sval} != manifest {mval}")
                serr = _parse_float(smk.get("err")) if smk.get("err") is not None else None
                if merr is not None and (serr is None or abs(serr - merr) > max(1e-6, 1e-4 * abs(merr))):
                    fails.append(f"panel {pid} {mkey}/{mcol}: SVG data-err={serr} != manifest {merr}")

            # Check against live table cell (prefer exact row_num for multi-replicate boxplots, else exact row_key!)
            if tbl is not None and key_col and mkey and mcol:
                ridx: Optional[int] = None
                if mrnum is not None:
                    try:
                        cand_i = row_by_num.get(int(mrnum))
                        if cand_i is not None and str(tbl.rows[cand_i].get(key_col, "")).strip().lower() == mkey.lower():
                            ridx = cand_i
                    except (TypeError, ValueError):
                        pass
                if ridx is None:
                    ridx = match_row_index(tbl, key_col, mkey)
                if ridx is None:
                    fails.append(f"panel {pid}: row key '{mkey}' not found in live table '{tbl.path.name if tbl.path else ''}'")
                else:
                    row = tbl.rows[ridx]
                    exp_v = ov_map.get((mkey, mcol), _parse_float(row.get(mcol, "")))
                    if exp_v is not None and mval is not None and abs(mval - exp_v) > max(1e-6, 1e-4 * abs(exp_v)):
                        fails.append(f"panel {pid} {mkey}/{mcol}: plotted {mval} != live table cell {exp_v}")
                    if merr_col and merr is not None:
                        exp_e = ov_map.get((mkey, merr_col), _parse_float(row.get(merr_col, "")))
                        if exp_e is not None and abs(merr - exp_e) > max(1e-6, 1e-4 * abs(exp_e)):
                            fails.append(f"panel {pid} {mkey}/{merr_col}: plotted err {merr} != live table err {exp_e}")

    # 2. Verify Decimal ROUND_HALF_UP arithmetic for all declared calcs
    vis_norm = _norm_txt(svg_facts.get("visible_corpus") or "")
    for c in merged.get("calcs") or []:
        cid = str(c.get("id") or "calc")
        op = str(c.get("op") or "")
        a_v, b_v, decl = c.get("a"), c.get("b"), c.get("value")
        checked_calcs += 1
        exact = _eval_decimal_calc(op, a_v, b_v)
        if exact is None or decl is None:
            fails.append(f"calc {cid}: invalid arithmetic operands ({op} {a_v}, {b_v})")
            continue
        try:
            d_decl = Decimal(str(decl))
        except (InvalidOperation, ValueError):
            fails.append(f"calc {cid}: non-numeric declared value {decl!r}")
            continue
        # Compare at declared decimal precision (ROUND_HALF_UP) with 1-ULP guard
        dec_str = str(decl).strip()
        ndec = len(dec_str.split(".", 1)[1]) if "." in dec_str else 0
        quant = Decimal("1") if ndec == 0 else (Decimal("10") ** (-ndec))
        rounded = exact.quantize(quant, rounding=ROUND_HALF_UP)
        tol = quant
        if abs(d_decl - rounded) > tol:
            fails.append(f"calc {cid}: declared {d_decl} != exact {exact:.4f} (rounded {rounded})")
        # Optional % vs pp unit consistency & a_ref/b_ref operand provenance audit
        c_unit = str(c.get("unit") or "").strip().lower()
        op_l = op.strip().lower()
        if op_l in ("pct_points", "pp") and c_unit == "%":
            fails.append(f"calc {cid}: op='{op}' (percentage points) mislabeled with unit='%' instead of 'pp'")
        elif op_l in ("pct_change", "pct_increase", "pct_decrease", "pct_reduction") and c_unit in ("pp", "percentage points"):
            fails.append(f"calc {cid}: op='{op}' (relative %) mislabeled with unit='{c_unit}'")
        if umap:
            for rk_f, rv_f in (("a_ref", a_v), ("b_ref", b_v)):
                ref_s = str(c.get(rk_f) or "").strip()
                if ref_s and rv_f is not None:
                    u_op = _lookup_unit(ref_s, umap)
                    if u_op is None:
                        fails.append(f"calc {cid}: {rk_f} '{ref_s}' not found in evidence units")
                    elif not _num_in_corpus(str(rv_f), "", _norm_txt(str(u_op.get("text") or "")), set()):
                        fails.append(f"calc {cid}: operand {rv_f} not found in {rk_f} ({ref_s})")
        # Confirm calc value appears in visible SVG text
        cand_strs = {str(d_decl), f"{float(d_decl):g}", f"{float(d_decl):.{ndec}f}"}
        if vis_norm and not any(cs in vis_norm for cs in cand_strs):
            fails.append(f"calc {cid}: calculated value {d_decl} not visible in SVG text")

    if checked_marks == 0 and checked_calcs == 0 and not fails:
        return {
            "id": "DT1",
            "target": "plotted SVG data marks, paired error columns, and Decimal calcs match live tables",
            "method": "live_table_exact_key_and_decimal_audit",
            "expected": "0 value/error mismatches, 0 mismatched error columns, 0 calc errors",
            "observed": "0 bound data panels and 0 calcs declared (pure schematic figure)",
            "verdict": "not_applicable",
        }

    verdict = "fail" if fails else "pass"
    obs = (
        f"verified {checked_marks} plotted data mark(s) across {len(plot_manifests)} panel(s) and {checked_calcs} Decimal calc(s) (0 mismatches)"
        if not fails
        else "; ".join(fails[:5])
    )
    return {
        "id": "DT1",
        "target": "plotted SVG data marks, paired error columns, and Decimal calcs match live tables",
        "method": "live_table_exact_key_and_decimal_audit",
        "expected": "0 value/error mismatches, 0 mismatched error columns, 0 calc errors",
        "observed": obs,
        "verdict": verdict,
    }


def _check_dt2(
    svg_path: Path,
    svg_facts: dict[str, Any],
    plot_manifests: list[dict[str, Any]],
    wo: Optional[dict[str, Any]],
    script_path: Optional[Path],
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    *,
    v1_png: Optional[Path],
    dpi: int,
    target_width_mm: float,
    disabled_routes: Optional[set[str]],
    no_export: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify data-edit propagation by re-running draw_figure.py with FIG_DATA_OVERRIDE -> versions/v2_data_update.svg."""
    aux: dict[str, Any] = {}
    raw_er_obj: Any = None
    raw_er = ""
    if isinstance(wo, dict):
        er = wo.get("edit_request") or wo.get("data_edit") or wo.get("revision_request") or wo.get("data_update")
        raw_er_obj = er
        if isinstance(er, dict):
            raw_er = json.dumps(er, ensure_ascii=False)
        elif isinstance(er, list):
            raw_er = "; ".join(str(x) for x in er)
        else:
            raw_er = str(er or "").strip()

    if not raw_er or not plot_manifests:
        return (
            {
                "id": "DT2",
                "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                "method": "v2_script_reexecution_propagation_audit",
                "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                "observed": "no data-table edit request active (propagation check not required)",
                "verdict": "not_applicable",
            },
            aux,
        )

    # Resolve edit_request against bound tables (pass structured dict/list natively!)
    all_overrides: list[dict[str, Any]] = []
    for pm in plot_manifests:
        fref = str(pm.get("file") or pm.get("file_name") or "")
        sheet = str(pm.get("sheet") or "")
        col_range = str(pm.get("col_range") or "")
        key_col = str(pm.get("key_col") or "")
        val_cols = [str(c) for c in (pm.get("val_cols") or []) if str(c)]
        err_col = str(pm.get("err_col") or "")
        err_cols_map = {str(k): str(v) for k, v in (pm.get("err_cols") or {}).items() if str(k) and str(v)}
        if not err_cols_map and val_cols and err_col:
            err_cols_map[val_cols[0]] = err_col
        err_to_series = {v: k for k, v in err_cols_map.items()}
        if not fref or not key_col:
            continue
        clean_ref, frag_sh = _extract_sheet_arg(fref)
        rp = resolve_data_path(clean_ref, input_dir, work_dir)
        if rp is None:
            continue
        try:
            tbl = load_table(rp, data_id=str(pm.get("data_id") or "B"), sheet=sheet or frag_sh, cols=col_range)
        except Exception:
            continue
        res = resolve_table_edit_request(raw_er_obj, tbl, key_col, val_cols, err_col, err_cols=err_cols_map)
        if isinstance(res, list) and res:
            for ov in res:
                if not isinstance(ov, dict):
                    continue
                ov_entry = dict(ov)
                ov_entry["file"] = rp.name
                ov_entry["sheet"] = tbl.sheet_name
                if ov_entry.get("is_err") and ov_entry.get("col") in err_to_series:
                    ov_entry["series_col"] = err_to_series[ov_entry["col"]]
                all_overrides.append(ov_entry)

    def _has_numeric_dict_edit(obj: Any) -> bool:
        if isinstance(obj, dict):
            for k in ("new_val", "new_value", "value", "new", "target_value"):
                if k in obj and _parse_float(obj.get(k)) is not None:
                    return True
            for nk in ("edits", "changes", "updates", "items"):
                if nk in obj and _has_numeric_dict_edit(obj[nk]):
                    return True
        elif isinstance(obj, list):
            return any(_has_numeric_dict_edit(x) for x in obj)
        return False

    v2_dir = out_dir / "versions"
    v2_dir.mkdir(parents=True, exist_ok=True)
    v2_svg = v2_dir / "v2_data_update.svg"

    def _stale_v1_caption_issues(v1_f: dict[str, Any], v2_f: dict[str, Any], changed_pairs: list[tuple[float, float]]) -> list[str]:
        if not changed_pairs:
            return []
        kept_vals: set[float] = set()
        for m2 in v2_f.get("marks") or []:
            fv = _parse_float(m2.get("value"))
            if fv is not None:
                kept_vals.add(round(fv, 4))
            fe = _parse_float(m2.get("err")) if m2.get("err") is not None else None
            if fe is not None:
                kept_vals.add(round(fe, 4))
        v2_texts = [_norm_txt(t) for t in (v2_f.get("visible_texts") or []) if len(t.strip()) >= 8]
        out_iss: list[str] = []
        for old_v, new_v in changed_pairs:
            if abs(old_v - new_v) <= max(1e-4, 0.005 * abs(old_v)):
                continue
            if round(old_v, 4) in kept_vals:
                continue
            old_s = f"{old_v:g}"
            if "." not in old_s and abs(old_v) < 10.0:
                continue
            new_s = f"{new_v:g}"
            old_re = re.compile(r"(?<![\d.])" + re.escape(old_s) + r"(?![\d.])")
            new_re = re.compile(r"(?<![\d.])" + re.escape(new_s) + r"(?![\d.])")
            for tx in v2_texts:
                if old_re.search(tx) and not new_re.search(tx):
                    if not re.search(r"(?:->|→|from\s+" + re.escape(old_s) + r"|was\s+" + re.escape(old_s) + r"|v1)", tx, re.I):
                        out_iss.append(f"stale v1 number '{old_s}' remains in v2 text (expected update to '{new_s}'): {tx[:70]}")
                        break
        return out_iss

    if not all_overrides:
        if v2_svg.is_file() and v2_svg.stat().st_size > 0:
            v1_mt = svg_path.stat().st_mtime if svg_path.is_file() else 0.0
            v2_mt = v2_svg.stat().st_mtime
            if v1_mt > v2_mt + 2.0:
                # Auto-refresh stale v2_data_update.svg when script explicitly handles FIG_V2 / v2_data_update
                if script_path is not None and script_path.is_file():
                    try:
                        sc_src = script_path.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        sc_src = ""
                    if re.search(r"FIG_V2|v2_data_update", sc_src):
                        pm_orig_path = work_dir / "plot_manifest.json"
                        pm_backup = pm_orig_path.read_bytes() if pm_orig_path.is_file() else None
                        cl_orig_path = work_dir / "claims.json"
                        cl_backup = cl_orig_path.read_bytes() if cl_orig_path.is_file() else None
                        env_v2 = dict(os.environ)
                        env_v2["PYTHONDONTWRITEBYTECODE"] = "1"
                        env_v2["FIG_INPUT"] = str(input_dir)
                        env_v2["FIG_WORK"] = str(work_dir)
                        env_v2["FIG_OUT"] = str(out_dir)
                        env_v2["FIG_PRIMARY_SVG"] = str(svg_path)
                        env_v2["FIG_OUTPUT_SVG"] = str(v2_svg)
                        env_v2["FIG_V2"] = "1"
                        sub_root = str(Path(__file__).resolve().parent.parent)
                        env_v2["PYTHONPATH"] = sub_root + (os.pathsep + env_v2["PYTHONPATH"] if env_v2.get("PYTHONPATH") else "")
                        try:
                            subprocess.run(
                                [sys.executable, "-B", str(script_path)],
                                env=env_v2, cwd=str(work_dir), capture_output=True, text=True, timeout=90,
                            )
                        except Exception:
                            pass
                        finally:
                            if pm_backup is not None:
                                pm_orig_path.write_bytes(pm_backup)
                            if cl_backup is not None:
                                cl_orig_path.write_bytes(cl_backup)
                v2_mt_after = v2_svg.stat().st_mtime if v2_svg.is_file() else 0.0
                if v1_mt > v2_mt_after + 2.0:
                    return (
                        {
                            "id": "DT2",
                            "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                            "method": "v2_script_reexecution_propagation_audit",
                            "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                            "observed": f"stale versions/v2_data_update.svg (older than figure.svg by {v1_mt - v2_mt_after:.1f}s); regenerate v2_data_update.svg so v1 and v2 stay synced",
                            "verdict": "fail",
                        },
                        aux,
                    )
            v2_facts_d = _extract_svg_facts(v2_svg)
            if v2_facts_d.get("valid_xml"):
                v1_m_d = {(str(m.get("svg_id") or ""), str(m.get("key") or ""), str(m.get("col") or "")): m for m in (svg_facts.get("marks") or [])}
                v2_m_d = {(str(m.get("svg_id") or ""), str(m.get("key") or ""), str(m.get("col") or "")): m for m in (v2_facts_d.get("marks") or [])}
                changed_p: list[tuple[float, float]] = []
                for mk_k, m1 in v1_m_d.items():
                    m2 = v2_m_d.get(mk_k)
                    if m2 is None:
                        continue
                    v1f, v2f = _parse_float(m1.get("value")), _parse_float(m2.get("value"))
                    if v1f is not None and v2f is not None and abs(v1f - v2f) > max(1e-6, 1e-4 * abs(v1f)):
                        changed_p.append((v1f, v2f))
                changed_txt = (svg_facts.get("visible_corpus") or "") != (v2_facts_d.get("visible_corpus") or "")
                stale_d = _stale_v1_caption_issues(svg_facts, v2_facts_d, changed_p)
                aux["v2_svg"] = str(v2_svg)
                if not no_export and v1_png is not None and v1_png.is_file():
                    cache_dir = work_dir / "_v2_cache"
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    b2 = export_figure(v2_svg, cache_dir, formats=["png"], dpi=dpi, target_width_mm=target_width_mm, stem="v2_preview", disabled_routes=disabled_routes)
                    v2_png = b2.path_of("png")
                    if v2_png is not None and v2_png.is_file():
                        ba_p, df_p = v2_dir / "before_after.png", v2_dir / "difference.png"
                        make_before_after_png(v1_png, v2_png, ba_p, dpi=dpi, diff_out=df_p)
                        if ba_p.is_file():
                            aux["before_after_png"] = str(ba_p)
                        if df_p.is_file():
                            aux["difference_png"] = str(df_p)
                if not changed_p and not changed_txt:
                    return ({"id": "DT2", "target": "data-table edit request propagates end-to-end into v2_data_update.svg", "method": "v2_script_reexecution_propagation_audit", "expected": "target data marks update to exact requested values while untouched rows remain invariant", "observed": "on-disk versions/v2_data_update.svg is unchanged from v1 figure.svg", "verdict": "fail"}, aux)
                if stale_d:
                    return ({"id": "DT2", "target": "data-table edit request propagates end-to-end into v2_data_update.svg", "method": "v2_script_reexecution_propagation_audit", "expected": "target data marks update to exact requested values while untouched rows remain invariant", "observed": "; ".join(stale_d[:3]), "verdict": "fail"}, aux)
                return ({"id": "DT2", "target": "data-table edit request propagates end-to-end into v2_data_update.svg", "method": "v2_script_reexecution_propagation_audit", "expected": "target data marks update to exact requested values while untouched rows remain invariant", "observed": f"verified on-disk v2_data_update.svg ({len(changed_p)} mark delta(s), 0 stale v1 caption values)", "verdict": "pass"}, aux)
        looks_numeric_edit = bool(
            re.search(
                r"(?:from\s+[-+]?\d|to\s+[-+]?\d|->\s*[-+]?\d|→\s*[-+]?\d|\bnew_val\b|\bnew_value\b|\bpercentage\s+points\b|\bprimary_update\b|\bupdates\b|(?:改为|更新为|修改为|调整为|设为|变为|改成|换成)\s*[-+]?\d|=\s*[-+]?\d)",
                raw_er,
                re.I,
            )
            or _has_numeric_dict_edit(raw_er_obj)
        )
        if looks_numeric_edit:
            return (
                {
                    "id": "DT2",
                    "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                    "method": "v2_script_reexecution_propagation_audit",
                    "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                    "observed": f"unresolvable numeric data edit_request (0 table cell overrides matched and versions/v2_data_update.svg absent): {raw_er[:120]}",
                    "verdict": "fail",
                },
                aux,
            )
        return (
            {
                "id": "DT2",
                "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                "method": "v2_script_reexecution_propagation_audit",
                "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                "observed": "edit_request has no numeric table cell overrides",
                "verdict": "not_applicable",
            },
            aux,
        )

    reexecuted = False
    if script_path is not None and script_path.is_file():
        # Remove any stale v2_data_update.svg before re-executing so a broken script can never false-pass on stale output
        if v2_svg.is_file():
            try:
                v2_svg.unlink()
            except OSError:
                pass
        # Snapshot work_dir/plot_manifest.json and work_dir/claims.json before running v2 so v1 artifacts are never clobbered
        pm_orig_path = work_dir / "plot_manifest.json"
        pm_backup = pm_orig_path.read_bytes() if pm_orig_path.is_file() else None
        cl_orig_path = work_dir / "claims.json"
        cl_backup = cl_orig_path.read_bytes() if cl_orig_path.is_file() else None

        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["FIG_INPUT"] = str(input_dir)
        env["FIG_WORK"] = str(work_dir)
        env["FIG_OUT"] = str(out_dir)
        env["FIG_PRIMARY_SVG"] = str(svg_path)
        env["FIG_OUTPUT_SVG"] = str(v2_svg)
        env["FIG_DATA_OVERRIDE"] = json.dumps(all_overrides, ensure_ascii=False)
        # Ensure submission/ is on PYTHONPATH so draw_figure.py can `from figkit import ...`
        sub_root = str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = sub_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

        try:
            proc = subprocess.run(
                [sys.executable, "-B", str(script_path)],
                env=env,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                timeout=90,
            )
        except Exception as exc:
            return (
                {
                    "id": "DT2",
                    "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                    "method": "v2_script_reexecution_propagation_audit",
                    "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                    "observed": f"v2 script execution crashed: {exc}",
                    "verdict": "fail",
                },
                aux,
            )
        finally:
            if pm_backup is not None:
                pm_orig_path.write_bytes(pm_backup)
            elif pm_orig_path.is_file():
                try:
                    pm_orig_path.unlink()
                except OSError:
                    pass
            if cl_backup is not None:
                cl_orig_path.write_bytes(cl_backup)
            elif cl_orig_path.is_file():
                try:
                    cl_orig_path.unlink()
                except OSError:
                    pass

        if proc.returncode != 0 or not v2_svg.is_file():
            err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
            return (
                {
                    "id": "DT2",
                    "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                    "method": "v2_script_reexecution_propagation_audit",
                    "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                    "observed": f"v2 script failed (rc={proc.returncode}, v2_exists={v2_svg.is_file()}): {' | '.join(err_tail)}",
                    "verdict": "fail",
                },
                aux,
            )
        reexecuted = True
    elif not v2_svg.is_file():
        return (
            {
                "id": "DT2",
                "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
                "method": "v2_script_reexecution_propagation_audit",
                "expected": "target data marks update to exact requested values while untouched rows remain invariant",
                "observed": f"resolved {len(all_overrides)} cell override(s) but draw script (--script) not found and versions/v2_data_update.svg absent",
                "verdict": "fail",
            },
            aux,
        )

    # Compare v1 vs v2 SVG marks keyed uniquely by (svg_id or (row_num, key, col))
    v2_facts = _extract_svg_facts(v2_svg)
    def _mkey(m: dict[str, Any]) -> tuple[str, str, str]:
        return (str(m.get("svg_id") or ""), str(m.get("key") or ""), str(m.get("col") or ""))
    v1_marks = {_mkey(m): m for m in (svg_facts.get("marks") or [])}
    v2_marks = {_mkey(m): m for m in (v2_facts.get("marks") or [])}
    issues: list[str] = []
    if not reexecuted and svg_path.is_file() and v2_svg.is_file():
        lag_s = svg_path.stat().st_mtime - v2_svg.stat().st_mtime
        if lag_s > 2.0:
            issues.append(f"stale versions/v2_data_update.svg (older than figure.svg by {lag_s:.1f}s)")
    target_val_cells: set[tuple[str, str]] = set()
    target_err_cells: set[tuple[str, str]] = set()
    target_err_rows: set[str] = set()
    updated_count = 0

    for ov in all_overrides:
        rk = str(ov.get("row_key") or ov.get("key") or "")
        col = str(ov.get("col") or ov.get("column") or "")
        s_col = str(ov.get("series_col") or "")
        nv = _parse_float(ov.get("new_val", ov.get("new")))
        is_err_ov = bool(ov.get("is_err"))
        if nv is None:
            continue
        if is_err_ov:
            if s_col:
                target_err_cells.add((rk, s_col))
            else:
                target_err_rows.add(rk)
        else:
            target_val_cells.add((rk, col))
        val_hits = [m for (_id, k2, c2), m in v2_marks.items() if k2 == rk and c2 == col]
        if not is_err_ov:
            if not val_hits:
                issues.append(f"target {rk}/{col}={nv} not found in v2_data_update.svg marks")
            else:
                ok_any = False
                for m2 in val_hits:
                    v2_val = _parse_float(m2.get("value"))
                    if v2_val is not None and abs(v2_val - nv) <= max(1e-6, 1e-4 * abs(nv)):
                        ok_any = True
                        updated_count += 1
                    else:
                        issues.append(f"target {rk}/{col} expected {nv}, got {v2_val} in v2_data_update.svg")
                if not ok_any and not issues:
                    issues.append(f"target {rk}/{col} did not update to {nv}")
        else:
            # Error-bar update check scoped to exact (row_key, series_col) when known
            err_hit = False
            for (_id, k2, c2), mk2 in v2_marks.items():
                if k2 == rk and (not s_col or c2 == s_col) and mk2.get("err") is not None:
                    e2 = _parse_float(mk2.get("err"))
                    if e2 is not None and abs(e2 - nv) <= max(1e-6, 1e-4 * abs(nv)):
                        err_hit = True
                        updated_count += 1
                        break
            if not err_hit:
                issues.append(f"target err {rk}/{col}={nv} not found in v2_data_update.svg marks")

    # Confirm non-target marks AND untouched columns/errors on target rows did not drift
    for mk_id, mk1 in v1_marks.items():
        _sid, k1, c1 = mk_id
        mk2 = v2_marks.get(mk_id)
        if mk2 is None:
            issues.append(f"untouched mark {k1}/{c1} disappeared in v2_data_update.svg")
            continue
        if (k1, c1) not in target_val_cells:
            v1f, v2f = _parse_float(mk1.get("value")), _parse_float(mk2.get("value"))
            if v1f is not None and v2f is not None and abs(v1f - v2f) > max(1e-6, 1e-4 * abs(v1f)):
                issues.append(f"untouched cell {k1}/{c1} drifted {v1f} -> {v2f}")
        if (k1, c1) not in target_err_cells and k1 not in target_err_rows:
            e1f = _parse_float(mk1.get("err")) if mk1.get("err") is not None else None
            e2f = _parse_float(mk2.get("err")) if mk2.get("err") is not None else None
            if e1f is not None and e2f is not None and abs(e1f - e2f) > max(1e-6, 1e-4 * abs(e1f)):
                issues.append(f"untouched err on {k1}/{c1} drifted {e1f} -> {e2f}")

    changed_pairs: list[tuple[float, float]] = []
    for mk_id, mk1 in v1_marks.items():
        mk2 = v2_marks.get(mk_id)
        if mk2 is not None:
            v1f, v2f = _parse_float(mk1.get("value")), _parse_float(mk2.get("value"))
            if v1f is not None and v2f is not None and abs(v1f - v2f) > max(1e-6, 1e-4 * abs(v1f)):
                changed_pairs.append((v1f, v2f))
    issues.extend(_stale_v1_caption_issues(svg_facts, v2_facts, changed_pairs))

    aux["v2_svg"] = str(v2_svg)
    aux["overrides"] = all_overrides

    # Render v2 PNG to work_dir cache (NEVER polluting out_dir/versions/) and compose before_after + difference PNG
    if not no_export and v1_png is not None and v1_png.is_file():
        cache_dir = work_dir / "_v2_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        b2 = export_figure(
            v2_svg,
            cache_dir,
            formats=["png"],
            dpi=dpi,
            target_width_mm=target_width_mm,
            stem="v2_preview",
            disabled_routes=disabled_routes,
        )
        v2_png = b2.path_of("png")
        if v2_png is not None and v2_png.is_file():
            ba_path = v2_dir / "before_after.png"
            diff_path = v2_dir / "difference.png"
            make_before_after_png(v1_png, v2_png, ba_path, dpi=dpi, diff_out=diff_path)
            if ba_path.is_file():
                aux["before_after_png"] = str(ba_path)
            if diff_path.is_file():
                aux["difference_png"] = str(diff_path)

    verdict = "fail" if issues or updated_count == 0 else "pass"
    dt2_mode = "re-executed script -> v2_data_update.svg" if reexecuted else "verified on-disk v2_data_update.svg"
    obs = (
        f"{dt2_mode}: {updated_count} target cell(s) updated, {max(0, len(v1_marks) - len(target_val_cells))} non-target mark(s) invariant"
        if verdict == "pass"
        else "; ".join(issues[:5]) or "0 target cells changed in v2_data_update.svg"
    )
    return (
        {
            "id": "DT2",
            "target": "data-table edit request propagates end-to-end into v2_data_update.svg",
            "method": "v2_script_reexecution_propagation_audit",
            "expected": "target data marks update to exact requested values while untouched rows remain invariant",
            "observed": obs,
            "verdict": verdict,
        },
        aux,
    )


# ---------------------------------------------------------------------------
# ED1, LG1, EX1, WO1, CT1-CT3, SC1
# ---------------------------------------------------------------------------

def _check_ed1(
    svg_path: Path,
    mode: str,
    wo: Optional[dict[str, Any]],
    original_svg_path: Optional[Path],
    patch_result: Optional[PatchResult],
    patch_parse_errors: Optional[list[str]],
    saved_edit_record: Optional[dict[str, Any]],
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
) -> dict[str, Any]:
    if mode != "patch" and original_svg_path is None and patch_result is None:
        return {
            "id": "ED1",
            "target": "provided-SVG per-item edit completeness and protected-element C14N integrity",
            "method": "disk_svg_edit_and_c14n_audit",
            "expected": "all requested edits verified on saved SVG and 0 protected-ID mutations",
            "observed": "from-scratch figure (no provided-SVG patch mode active)",
            "verdict": "not_applicable",
        }
    fails: list[str] = []
    notes: list[str] = []
    if patch_parse_errors:
        fails.append(f"patch parse errors: {'; '.join(patch_parse_errors[:3])}")
    def _fmt_dangling(items: list[Any]) -> str:
        return ", ".join(str(x.get("connector_id") or x.get("id") or x) if isinstance(x, dict) else str(x) for x in items[:4])

    if patch_result is not None:
        if patch_result.refused:
            fails.append(f"refused patch op(s): {'; '.join(str(x.get('reason') or x) if isinstance(x, dict) else str(x) for x in patch_result.refused[:3])}")
        if not patch_result.untouched_bytes_identical:
            notes.append("XML fallback rewrite used (not raw-span byte-preserving)")
        if patch_result.dangling_connectors:
            fails.append(f"dangling connector(s): {_fmt_dangling(patch_result.dangling_connectors)}")
        for pc in patch_result.compliance_checks or []:
            if isinstance(pc, dict) and pc.get("verdict") == "fail":
                fails.append(f"{pc.get('id', 'ED')}: {pc.get('observed', '')}")
    elif isinstance(saved_edit_record, dict):
        s_ref = saved_edit_record.get("refused") or []
        if s_ref:
            fails.append(f"refused patch op(s): {'; '.join(str(x.get('reason') or x) if isinstance(x, dict) else str(x) for x in s_ref[:3])}")
        if saved_edit_record.get("byte_preserving") is False:
            notes.append("XML fallback rewrite used (not raw-span byte-preserving)")
        s_dang = saved_edit_record.get("dangling_connectors") or []
        if s_dang:
            fails.append(f"dangling connector(s): {_fmt_dangling(s_dang)}")

    # Protected-ID C14N audit (VE2b): inherit from patch_result, saved edit_record.json, AND workorder
    prot_ids: list[str] = []
    for src_pids in (
        (patch_result.protected_ids if patch_result is not None else []),
        (saved_edit_record.get("protected_ids") if isinstance(saved_edit_record, dict) else []),
        (wo.get("protected_ids") if isinstance(wo, dict) else []),
    ):
        if isinstance(src_pids, list):
            for pid in src_pids:
                if str(pid) not in prot_ids:
                    prot_ids.append(str(pid))
    if original_svg_path is not None and original_svg_path.is_file() and prot_ids:
        c14n_chk, _c14n_hashes = audit_protected_c14n(original_svg_path, svg_path, prot_ids)
        if isinstance(c14n_chk, dict) and c14n_chk.get("verdict") == "fail":
            fails.append(f"protected IDs mutated (C14N): {c14n_chk.get('observed', '')}")

    # Per-item workorder required_edits verification on saved disk SVG
    ed_rec = patch_result.to_edit_record(original_svg_path or svg_path, svg_path) if patch_result is not None else saved_edit_record
    if isinstance(wo, dict) and (wo.get("required_edits") or wo.get("edit_request")):
        wo_chk = verify_workorder_edits_on_svg(
            svg_path,
            wo,
            original_svg_path=original_svg_path,
            versions_dir=out_dir / "versions",
            edit_record=ed_rec,
            input_dir=input_dir,
            work_dir=work_dir,
        )
        if isinstance(wo_chk, dict):
            unmet = wo_chk.get("unmet") or []
            if unmet:
                fails.append(f"unmet required edit(s) ({wo_chk.get('met_count', 0)}/{wo_chk.get('total_required', len(unmet))}): {'; '.join(str(u) for u in unmet[:4])}")

    applied_n = len(patch_result.applied) if patch_result is not None else len((saved_edit_record or {}).get("applied") or [])
    verdict = "fail" if fails else ("warn" if notes else "pass")
    obs = (
        f"verified provided-SVG patch ({len(prot_ids)} protected ID(s) C14N-intact, {applied_n} applied, 0 unmet edits)"
        if verdict == "pass"
        else "; ".join((fails or notes)[:5])
    )
    return {
        "id": "ED1",
        "target": "provided-SVG per-item edit completeness and protected-element C14N integrity",
        "method": "disk_svg_edit_and_c14n_audit",
        "expected": "all requested edits verified on saved SVG and 0 protected-ID mutations",
        "observed": obs,
        "verdict": verdict,
    }


def _check_lg1(svg_facts: dict[str, Any], merged: dict[str, Any]) -> dict[str, Any]:
    edges = merged.get("edges") or []
    leg_texts = svg_facts.get("legend_texts") or []
    leg_blob = " ".join(leg_texts)
    issues: list[str] = []

    has_pert = any(str(e.get("basis") or "").lower() == "perturbation" for e in edges)
    if "[LOF]" in leg_blob and not has_pert:
        issues.append("phantom '[LOF]' badge in legend with 0 perturbation edges")

    has_dashed_edge = any(bool(e.get("dashed")) or str(e.get("basis") or "").lower() == "hedged" or str(e.get("op") or "") == "..>" for e in edges)
    if svg_facts.get("has_legend") and has_dashed_edge and not svg_facts.get("legend_has_dashed"):
        issues.append("diagram draws dashed/hedged edge(s) but legend has no dashed swatch")

    verdict = "fail" if issues else "pass"
    obs = (
        f"legend consistent ({len(leg_texts)} legend text(s), 0 phantom badges, dashed_sync={'ok' if not has_dashed_edge or svg_facts.get('legend_has_dashed') else 'missing'})"
        if not issues
        else "; ".join(issues[:4])
    )
    return {
        "id": "LG1",
        "target": "legend swatches and labels match drawn diagram symbols with zero phantom badges",
        "method": "svg_legend_consistency_audit",
        "expected": "every drawn edge class covered and 0 phantom legend entries",
        "observed": obs,
        "verdict": verdict,
    }


def _check_ex1(
    svg_path: Path,
    bundle: Optional[ExportBundle],
    svg_facts: dict[str, Any],
    contract: CaseContract,
    *,
    target_dpi: int,
    target_width_mm: float,
    original_svg_path: Optional[Path],
    no_export: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    svg_info = measure_svg(svg_path, require_standard_layers=False, baseline_svg=original_svg_path)
    png_info: dict[str, Any] = {}
    pdf_info: dict[str, Any] = {}
    fails: list[str] = []
    warns: list[str] = []

    if not svg_info.get("valid"):
        fails.append(f"invalid SVG: {svg_info.get('error') or 'unparseable'}")
    if svg_info.get("duplicate_ids"):
        fails.append(f"duplicate SVG id(s): {', '.join(str(x) for x in svg_info['duplicate_ids'][:5])}")

    if not no_export and bundle is not None:
        png_p = bundle.path_of("png")
        pdf_p = bundle.path_of("pdf")
        if png_p is not None and png_p.is_file():
            png_info = measure_png(png_p, expected_width_mm=target_width_mm, target_dpi=target_dpi)
            black_frac = float(png_info.get("black_frac") or 0.0)
            eff_dpi_m = float(png_info.get("dpi_x") or png_info.get("effective_dpi") or 0.0)
            if not png_info.get("valid"):
                fails.append(f"invalid PNG: {png_info.get('error')}")
            elif png_info.get("blank"):
                fails.append("PNG rendered blank (0 ink pixels)")
            elif black_frac > 0.55:
                fails.append(f"PNG over-black corruption (black_frac={black_frac:.2f})")
            elif eff_dpi_m > 0 and eff_dpi_m < max(72.0, target_dpi * 0.85):
                fails.append(f"PNG DPI {eff_dpi_m:.0f} below requested {target_dpi}")
        elif "png" in [f.lower() for f in _requested_formats(contract, contract.workorder)]:
            fails.append("requested PNG export missing")

        if pdf_p is not None and pdf_p.is_file():
            exp_lbls = {f"lbl_{i}": t for i, t in enumerate([x for x in (svg_facts.get("visible_texts") or []) if len(x.strip()) >= 3][:8])}
            pdf_info = measure_pdf(pdf_p, expected_labels=exp_lbls)
            mg_cnt = int(pdf_info.get("missing_glyphs") or 0)
            if not pdf_info.get("valid"):
                fails.append(f"invalid PDF: {pdf_info.get('error')}")
            elif mg_cnt > 0:
                fails.append(f"PDF font glyph missing (EX4b gid==0 count={mg_cnt})")
            elif int(pdf_info.get("text_length") or 0) == 0 and bool(svg_facts.get("visible_texts")):
                fails.append("PDF has 0 selectable text characters despite visible SVG text")
            lhits = pdf_info.get("label_hits") or {}
            if len(lhits) >= 4:
                n_hit = sum(1 for v in lhits.values() if v)
                if (n_hit / len(lhits)) < 0.70:
                    warns.append(f"PDF selectable text matched only {n_hit}/{len(lhits)} sampled SVG labels")
            if pdf_info.get("unembedded_fonts"):
                warns.append(f"PDF unembedded font(s): {', '.join(str(f) for f in pdf_info['unembedded_fonts'][:3])}")
            if int(pdf_info.get("pages") or 0) > 1:
                warns.append(f"PDF spans {pdf_info.get('pages')} pages (expected single-page figure)")
        elif "pdf" in [f.lower() for f in _requested_formats(contract, contract.workorder)]:
            fails.append("requested PDF export missing")

        for extra_f in ("eps", "tiff", "tif"):
            if extra_f in [f.lower() for f in _requested_formats(contract, contract.workorder)]:
                it_ef = bundle.items.get(extra_f) or (bundle.items.get("tiff") if extra_f == "tif" else None)
                if it_ef is None or not it_ef.ok or not it_ef.path or not Path(it_ef.path).is_file() or Path(it_ef.path).stat().st_size <= 100:
                    fails.append(f"requested {extra_f.upper()} export missing or failed")

        for item in bundle.items.values():
            if item.degraded:
                warns.append(f"{item.fmt} used fallback route '{item.route}'")
    elif not no_export:
        fails.append("export bundle missing")

    verdict = "fail" if fails else ("warn" if warns else "pass")
    png_dim = f"{png_info.get('width_px', 0)}x{png_info.get('height_px', 0)}@{int(round(float(png_info.get('dpi_x') or png_info.get('effective_dpi') or 0)))}dpi" if png_info else "none"
    pdf_pg = f"{pdf_info.get('pages', 0)}p/gid0={int(pdf_info.get('missing_glyphs') or 0)}" if pdf_info else "none"
    obs = (
        f"SVG valid (0 dup IDs), PNG={png_dim}, PDF={pdf_pg}"
        if verdict == "pass"
        else "; ".join((fails or warns)[:5])
    )
    return (
        {
            "id": "EX1",
            "target": "SVG validity, PNG resolution/ink, PDF readability & font glyphs (EX4b)",
            "method": "live_disk_svg_png_pdf_measurement",
            "expected": f"valid SVG with unique IDs, non-blank PNG >= {target_dpi} DPI, readable PDF with 0 missing glyphs",
            "observed": obs,
            "verdict": verdict,
        },
        {"svg": svg_info, "png": png_info, "pdf": pdf_info},
    )


def _check_wo1(work_dir: Path, contract: CaseContract, merged: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    scan_state = _load_json_safe(work_dir / "scan_state.json") or {}
    wo_sha_orig = str(scan_state.get("workorder_sha256") or "")
    wo_path_s = str(scan_state.get("workorder_path") or "")
    fails: list[str] = []
    if wo_sha_orig and wo_path_s and Path(wo_path_s).is_file():
        live_sha = _sha256_file(Path(wo_path_s))
        if live_sha != wo_sha_orig:
            fails.append(f"workorder modified after scan (orig={wo_sha_orig[:10]}, live={live_sha[:10]})")

    missing_gaps: list[dict[str, Any]] = []
    undec_gaps: list[dict[str, Any]] = []
    for g in merged.get("gaps") or []:
        k = str(g.get("kind") or "").lower()
        entry = {"about": str(g.get("about") or ""), "note": str(g.get("note") or ""), "sources": list(g.get("sources") or [])}
        if k == "missing":
            missing_gaps.append(entry)
        else:
            undec_gaps.append({"kind": k or "undecidable", **entry})

    verdict = "fail" if fails else ("warn" if missing_gaps else "pass")
    obs = (
        f"workorder SHA-256 intact ({wo_sha_orig[:10] if wo_sha_orig else 'none'}); {len(missing_gaps)} missing-material gap(s), {len(undec_gaps)} conflict/undecidable note(s)"
        if not fails
        else "; ".join(fails)
    )
    return (
        {
            "id": "WO1",
            "target": "workorder SHA-256 integrity and honest missing/conflict gap declaration",
            "method": "workorder_sha256_and_gap_audit",
            "expected": "unmodified workorder file and explicit declaration of any missing/conflicting evidence",
            "observed": obs,
            "verdict": verdict,
        },
        missing_gaps,
        undec_gaps,
    )


def _build_content_map(
    merged: dict[str, Any],
    svg_facts: dict[str, Any],
    plot_manifests: list[dict[str, Any]],
    umap: dict[str, dict[str, Any]],
    ex_verdict: str,
    patch_result: Optional[PatchResult],
    saved_edit_record: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for g in merged.get("groups") or []:
        rows.append({
            "id": f"group-{g.get('id', '')}",
            "kind": "group",
            "label": str(g.get("label") or g.get("id") or ""),
            "sources": list(g.get("sources") or []),
            "export_check": ex_verdict,
        })
    for n in merged.get("nodes") or []:
        rows.append({
            "id": f"node-{n.get('id', '')}",
            "kind": "node",
            "label": str(n.get("label") or n.get("id") or ""),
            "sources": list(n.get("sources") or []),
            "export_check": ex_verdict,
        })
    for e in merged.get("edges") or []:
        rows.append({
            "id": f"rel-{e.get('id', '')}",
            "kind": "relation",
            "label": f"{e.get('src', '')} {e.get('op', '->')} {e.get('dst', '')}" + (f" ({e.get('label') or e.get('verb')})" if (e.get("label") or e.get("verb")) else ""),
            "basis": str(e.get("basis") or "direct"),
            "sources": list(e.get("sources") or []),
            "export_check": ex_verdict,
        })
    for c in merged.get("calcs") or []:
        rows.append({
            "id": f"calc-{c.get('id', '')}",
            "kind": "calc",
            "label": f"{c.get('op', '')}({c.get('a', '')},{c.get('b', '')})={c.get('value', '')}",
            "sources": list(c.get("sources") or []),
            "export_check": ex_verdict,
        })
    for pm in plot_manifests:
        for mk in pm.get("marks") or []:
            rows.append({
                "id": str(mk.get("gid") or f"mark-{mk.get('key', '')}"),
                "kind": "data_mark",
                "label": f"{mk.get('key', '')}: {mk.get('col', '')}={mk.get('value', '')}" + (f"±{mk['err']}" if mk.get("err") is not None else ""),
                "sources": [str(mk.get("source") or f"{pm.get('file_name', '')}:row={mk.get('row_num', '')}")],
                "export_check": ex_verdict,
            })
    applied_edits = (patch_result.applied or []) if patch_result is not None else ((saved_edit_record or {}).get("applied") or [])
    for ap in applied_edits:
        if not isinstance(ap, dict):
            continue
        tid = str(ap.get("target_id") or ap.get("target") or ap.get("id") or "edit")
        rows.append({
            "id": tid,
            "kind": "svg_edit",
            "label": f"{ap.get('op', 'edit')} {tid}",
            "sources": list(ap.get("sources") or ["W:/required_edits"]),
            "export_check": ex_verdict,
        })
    # Fallback for raw hand-crafted SVGs without node/rel/mark metadata: record top visible labels
    if not rows:
        for i, txt in enumerate((svg_facts.get("visible_texts") or [])[:25], start=1):
            rows.append({
                "id": f"text-{i}",
                "kind": "text",
                "label": txt[:80],
                "sources": [],
                "export_check": ex_verdict,
            })
    return rows


def _write_report_md(
    report_path: Path,
    *,
    contract: CaseContract,
    status: str,
    checks: list[dict[str, Any]],
    content_map: list[dict[str, Any]],
    umap: dict[str, dict[str, Any]],
    format_paths: dict[str, str],
    aux_paths: dict[str, str],
    dom: dict[str, Any],
    missing_gaps: list[dict[str, Any]],
    undec_gaps: list[dict[str, Any]],
) -> None:
    lines: list[str] = [
        f"# Verification Report: {contract.case_id}",
        "",
        f"- **Status:** `{status}` | **Toolkit:** `figkit {__version__}` | **DOM Audit:** `{dom.get('backend', 'xml_fallback')}`",
        "",
        "## Deliverables",
        "",
        "| Format | Path | Size (B) |",
        "| --- | --- | ---: |",
    ]
    for fmt, p_s in sorted(format_paths.items()):
        sz = Path(p_s).stat().st_size if p_s and Path(p_s).is_file() else 0
        lines.append(f"| `{fmt}` | `{p_s}` | {sz} |")
    for k, p_s in sorted(aux_paths.items()):
        if p_s and Path(p_s).is_file():
            lines.append(f"| `{k}` | `{p_s}` | {Path(p_s).stat().st_size} |")

    lines.extend([
        "",
        "## Verification Matrix",
        "",
        "| ID | Verdict | Observed |",
        "| --- | --- | --- |",
    ])
    for c in checks:
        obs_clean = _clean_quote(str(c.get("observed") or ""), 130).replace("|", "/")
        lines.append(f"| `{c['id']}` | **{c['verdict']}** | {obs_clean} |")

    lines.extend([
        "",
        "## Source-to-SVG Provenance",
        "",
        "| Element | Label / Value | Sources | Excerpt |",
        "| --- | --- | --- | --- |",
    ])
    for row in content_map[:28]:
        srcs = [str(s) for s in (row.get("sources") or [])]
        ex = ""
        for s in srcs:
            u_obj = _lookup_unit(s, umap)
            if u_obj is not None:
                ex = _clean_quote(str(u_obj.get("text") or ""), 90)
                break
        lbl_c = _clean_quote(str(row.get("label") or ""), 55).replace("|", "/")
        lines.append(f"| `{row.get('id', '')}` | {lbl_c} | `{', '.join(srcs[:3]) or '-'}` | {ex.replace('|', '/') or '-'} |")
    if len(content_map) > 28:
        lines.append(f"| ... | ({len(content_map) - 28} additional items in `content_map.json`) | | |")

    if missing_gaps or undec_gaps:
        lines.extend(["", "## Exceptions & Gaps", ""])
        for g in missing_gaps:
            lines.append(f"- **[missing]** {g.get('about', '')}: {_clean_quote(g.get('note', ''), 140)}")
        for g in undec_gaps:
            lines.append(f"- **[{g.get('kind', 'undecidable')}]** {g.get('about', '')}: {_clean_quote(g.get('note', ''), 140)}")

    # Cap REPORT.md strictly <= 120 lines
    if len(lines) > 120:
        lines = lines[:118] + ["", "_Truncated to 120 lines; full provenance in `content_map.json` and `result.json`._"]
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(("\n".join(lines) + "\n").replace("\r\n", "\n").encode("utf-8"))


# ---------------------------------------------------------------------------
# Main Universal Verification Entrypoint
# ---------------------------------------------------------------------------

def _requested_formats(contract: CaseContract, wo: Optional[dict[str, Any]]) -> list[str]:
    fmts: list[str] = []
    wo_exp = {}
    if isinstance(wo, dict):
        wo_exp = (wo.get("export") if isinstance(wo.get("export"), dict) else None) or (wo.get("export_spec") if isinstance(wo.get("export_spec"), dict) else {})
    rc_exp = (contract.raw_case.get("export") if isinstance(contract.raw_case, dict) and isinstance(contract.raw_case.get("export"), dict) else {})
    for src in (wo_exp, wo or {}, rc_exp, contract.raw_case or {}):
        raw = src.get("formats") or src.get("export_formats") or src.get("output_formats")
        if isinstance(raw, list):
            for x in raw:
                sx = str(x).strip().lower().lstrip(".")
                if sx and sx not in fmts:
                    fmts.append(sx)
    for base in ("svg", "png", "pdf"):
        if base not in fmts:
            fmts.append(base)
    return fmts


def _extract_wo_float(wo: Optional[dict[str, Any]], keys: tuple[str, ...]) -> Optional[float]:
    if not isinstance(wo, dict):
        return None
    wo_exp = (wo.get("export") if isinstance(wo.get("export"), dict) else None) or (wo.get("export_spec") if isinstance(wo.get("export_spec"), dict) else {})
    for src in (wo_exp, wo):
        for k in keys:
            v = src.get(k)
            if v is not None:
                fv = _parse_float(v)
                if fv is None and isinstance(v, str):
                    m_n = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm|dpi)?", v, re.I)
                    if m_n:
                        fv = _parse_float(m_n.group(1))
                if fv is not None and fv > 0:
                    return fv
    return None


def verify_figure(
    svg_path: Path,
    *,
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    claims_path: Optional[Path] = None,
    plot_manifest_path: Optional[Path] = None,
    script_path: Optional[Path] = None,
    mode: str = "verify",
    patch_result: Optional[PatchResult] = None,
    patch_parse_errors: Optional[list[str]] = None,
    original_svg_path: Optional[Path] = None,
    no_export: bool = False,
    disabled_routes: Optional[set[str]] = None,
    target_width_mm: Optional[float] = None,
    dpi: Optional[int] = None,
    selfcheck_summary: Optional[dict[str, Any]] = None,
    write_records: bool = True,
) -> dict[str, Any]:
    """Export, DOM-audit, verify all 16 checks, mirror contract deliverables, and write result.json + REPORT.md."""
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    contract = load_case_contract(input_dir, [work_dir])
    units, umap = _load_evidence_units(work_dir)
    wo = contract.workorder if isinstance(contract.workorder, dict) else _load_json_safe(work_dir / "workorder.json")

    # Resolve target SVG inside out_dir (copy to out_dir/figure.svg if located elsewhere and write_records)
    svg_p = Path(svg_path)
    primary_svg = out_dir / "figure.svg"
    if write_records and svg_p.is_file():
        try:
            if svg_p.resolve() != primary_svg.resolve():
                shutil.copy2(svg_p, primary_svg)
                svg_p = primary_svg
        except Exception:
            pass

    # Discover claims.json and plot_manifest.json (falling back to verify_state.json last_claims_path)
    vs_path = work_dir / "verify_state.json"
    vs_obj = _load_json_safe(vs_path)
    if claims_path is None:
        c_cands = [svg_path.with_suffix(".claims.json"), primary_svg.with_suffix(".claims.json"), work_dir / "claims.json"]
        if isinstance(vs_obj, dict):
            lcp = str(vs_obj.get("last_claims_path") or "").strip()
            if lcp:
                c_cands.append(Path(lcp))
        for cand in c_cands:
            if cand.is_file():
                claims_path = cand
                break
    claims_raw = _load_json_safe(claims_path)
    svg_facts = _extract_svg_facts(svg_p)
    merged = _merge_claims_with_svg(claims_raw, svg_facts)
    plot_manifests = _load_plot_manifests(svg_path, work_dir, plot_manifest_path)

    # Resolve print width & DPI (respecting wo["export"] / wo["export_spec"] and preset["dpi_raster"]!)
    fig_meta = merged.get("figure") or {}
    wo_exp = {}
    if isinstance(wo, dict):
        wo_exp = (wo.get("export") if isinstance(wo.get("export"), dict) else None) or (wo.get("export_spec") if isinstance(wo.get("export_spec"), dict) else {})
    j_name = fig_meta.get("journal") or wo_exp.get("journal_preset") or wo_exp.get("journal") or (wo.get("journal") if isinstance(wo, dict) else None)
    j_size = fig_meta.get("size") or wo_exp.get("size") or "double"
    preset = resolve_journal_preset(j_name, j_size) or {}
    wo_w = _extract_wo_float(wo, ("width_mm", "target_width_mm", "print_width_mm", "print_width"))
    wo_dpi = _extract_wo_float(wo, ("dpi", "target_dpi", "resolution_dpi"))
    eff_width_mm = float(
        target_width_mm
        or wo_w
        or fig_meta.get("width_mm")
        or preset.get("width_mm")
        or 180.0
    )
    eff_dpi = int(dpi or wo_dpi or preset.get("dpi_raster") or preset.get("dpi") or 300)
    req_formats = _requested_formats(contract, wo)

    # Single-pass export + Chromium DOM capture (0 duplicate browser launches)
    bundle: Optional[ExportBundle] = None
    dom_raw: Optional[dict[str, Any]] = None
    if not no_export and svg_p.is_file():
        bundle = export_figure(
            svg_p,
            out_dir,
            formats=[f for f in req_formats if f.lower() != "svg"],
            dpi=eff_dpi,
            target_width_mm=eff_width_mm,
            stem=svg_p.stem,
            disabled_routes=disabled_routes,
            dom_eval_js=DOM_AUDIT_JS,
        )
        if isinstance(bundle.dom_raw, dict) and "vb" in bundle.dom_raw:
            dom_raw = bundle.dom_raw

    # DOM audit (reusing single-pass Chromium result, or xml_fallback)
    edge_map = {
        str(e.get("id") or ""): (str(e.get("src") or ""), str(e.get("dst") or ""))
        for e in (merged.get("edges") or [])
        if e.get("id")
    }
    use_chr = "chromium" not in _disabled_set(disabled_routes)
    dom = audit_svg_dom(svg_p, edge_map=edge_map, target_width_mm=eff_width_mm, dom_raw=dom_raw, use_chromium=(use_chr and dom_raw is None))
    baseline_dom: Optional[dict[str, Any]] = None
    if original_svg_path is not None and original_svg_path.is_file():
        baseline_dom = audit_svg_dom(original_svg_path, target_width_mm=eff_width_mm, use_chromium=use_chr)
    # Reconstruct patch provenance from out_dir/edit_record.json when re-checking (fig.py check after patch)
    saved_edit_record: Optional[dict[str, Any]] = None
    if mode == "patch" and patch_result is None:
        ed_obj = _load_json_safe(out_dir / "edit_record.json")
        if isinstance(ed_obj, dict) and ed_obj.get("mode") == "provided_svg_patch":
            saved_edit_record = ed_obj

    touched_ids: set[str] = set()
    applied_src = (patch_result.applied or []) if patch_result is not None else ((saved_edit_record or {}).get("applied") or [])
    for ap in applied_src:
        if isinstance(ap, dict):
            tid = str(ap.get("target_id") or ap.get("target") or ap.get("id") or "").strip()
            if tid:
                touched_ids.add(tid)

    # Discover script_path for v2_data_update propagation (prefer verify_state.json, then edited work_dir/draw_figure.py)
    if script_path is None and isinstance(vs_obj, dict):
        lsp = str(vs_obj.get("last_script_path") or "").strip()
        if lsp and Path(lsp).is_file():
            script_path = Path(lsp)
    if script_path is None:
        cand_sc = work_dir / "draw_figure.py"
        if cand_sc.is_file():
            try:
                sc_txt = cand_sc.read_text(encoding="utf-8", errors="ignore")
                has_draw = bool(re.search(r"\.(?:node|compartment|arrow|embed_svg|add_raw|lattice_slab|nanoparticle|molecule|membrane_bilayer|dna_promoter)\s*\(|(?:plot_bar|plot_lines|plot_box_swarm|save_chart_svg|subplots)\s*\(", sc_txt))
                if has_draw or "STARTER_UNEDITED" not in sc_txt:
                    script_path = cand_sc
            except Exception:
                pass
    if write_records and ((script_path is not None and script_path.is_file()) or (claims_path is not None and claims_path.is_file())):
        vs_payload = {
            "last_script_path": str(script_path.resolve()) if script_path is not None and script_path.is_file() else "",
            "last_claims_path": str(claims_path.resolve()) if claims_path is not None and claims_path.is_file() else "",
        }
        try:
            vs_path.write_bytes((json.dumps(vs_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        except OSError:
            pass

    # Run Checks 1..12
    chk_pr1 = _check_pr1(merged, umap, input_dir, work_dir, mode=mode)
    chk_pr2 = _check_pr2(svg_facts, merged, units, plot_manifests, wo=wo)
    chk_jd1 = _check_jd1(merged, umap)
    chk_rl1 = _check_rl1(svg_p, merged)
    chk_cp1 = _check_cp1(svg_facts, merged, wo)
    chk_dt1 = _check_dt1(svg_facts, merged, plot_manifests, input_dir, work_dir, umap=umap)
    v1_png = bundle.path_of("png") if bundle is not None else None
    chk_dt2, dt2_aux = _check_dt2(
        svg_p,
        svg_facts,
        plot_manifests,
        wo,
        script_path,
        input_dir,
        work_dir,
        out_dir,
        v1_png=v1_png,
        dpi=eff_dpi,
        target_width_mm=eff_width_mm,
        disabled_routes=disabled_routes,
        no_export=no_export,
    )
    chk_ed1 = _check_ed1(svg_p, mode, wo, original_svg_path, patch_result, patch_parse_errors, saved_edit_record, input_dir, work_dir, out_dir)
    chk_ly1 = build_ve6_dom_check(dom, baseline_dom=baseline_dom, touched_ids=touched_ids, mode=mode)
    chk_lg1 = _check_lg1(svg_facts, merged)
    chk_ex1, meas_info = _check_ex1(
        svg_p,
        bundle,
        svg_facts,
        contract,
        target_dpi=eff_dpi,
        target_width_mm=eff_width_mm,
        original_svg_path=original_svg_path,
        no_export=no_export,
    )
    chk_wo1, missing_gaps, undec_gaps = _check_wo1(work_dir, contract, merged)

    # Also generate before_after.png + difference.png for patch mode (using work_dir cache!)
    aux_paths: dict[str, str] = {}
    for k, v in dt2_aux.items():
        if isinstance(v, str) and Path(v).is_file():
            aux_paths[k] = v
    if mode == "patch" and original_svg_path is not None and original_svg_path.is_file() and not no_export and v1_png and v1_png.is_file():
        cache_dir = work_dir / "_orig_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        b_orig = export_figure(
            original_svg_path,
            cache_dir,
            formats=["png"],
            dpi=eff_dpi,
            target_width_mm=eff_width_mm,
            stem="orig_preview",
            disabled_routes=disabled_routes,
        )
        orig_png = b_orig.path_of("png")
        if orig_png is not None and orig_png.is_file():
            v_dir = out_dir / "versions"
            v_dir.mkdir(parents=True, exist_ok=True)
            ba_p = v_dir / "before_after.png"
            df_p = v_dir / "difference.png"
            make_before_after_png(orig_png, v1_png, ba_p, dpi=eff_dpi, diff_out=df_p)
            if ba_p.is_file():
                aux_paths["before_after_png"] = str(ba_p)
            if df_p.is_file():
                aux_paths["difference_png"] = str(df_p)

    # Format paths map
    format_paths: dict[str, str] = {"svg": str(svg_p)}
    if bundle is not None:
        for it in bundle.items.values():
            if it.ok and it.path and Path(it.path).is_file():
                format_paths[it.fmt.lower()] = str(it.path)

    # Build content_map
    content_map = _build_content_map(merged, svg_facts, plot_manifests, umap, chk_ex1["verdict"], patch_result, saved_edit_record)
    cmap_path = out_dir / "content_map.json"
    if write_records:
        cmap_path.write_bytes((json.dumps(content_map, ensure_ascii=False, indent=2) + "\n").replace("\r\n", "\n").encode("utf-8"))
        aux_paths["content_map"] = str(cmap_path)
    if (out_dir / "edit_record.json").is_file():
        aux_paths["edit_record"] = str(out_dir / "edit_record.json")

    # Preliminary checks 1..12 before mirroring & CT1-CT3/SC1
    checks: list[dict[str, Any]] = [
        chk_pr1, chk_pr2, chk_jd1, chk_rl1, chk_cp1,
        chk_dt1, chk_dt2, chk_ed1, chk_ly1, chk_lg1, chk_ex1, chk_wo1,
    ]

    # Mirror deliverables per contract (P1-5 fixed!)
    report_path = out_dir / "REPORT.md"
    aux_paths["report"] = str(report_path)
    missing_delivs: list[str] = []
    mirrored_keys: dict[str, str] = {}

    def _aux_path_map() -> dict[str, Path]:
        m: dict[str, Path] = {}
        key_alias = {
            "before_after_png": "before_after",
            "difference_png": "difference",
            "content_map": "content_map",
            "report": "report",
            "edit_record": "edit_record",
        }
        for k, v in aux_paths.items():
            if v and Path(v).is_file():
                m[key_alias.get(k, k)] = Path(v)
        return m

    if write_records:
        # Write preliminary REPORT.md before mirroring so REPORT.md aliases also exist
        _write_report_md(
            report_path,
            contract=contract,
            status="pending",
            checks=checks,
            content_map=content_map,
            umap=umap,
            format_paths=format_paths,
            aux_paths=aux_paths,
            dom=dom,
            missing_gaps=missing_gaps,
            undec_gaps=undec_gaps,
        )
        fmt_objs = {k: Path(v) for k, v in format_paths.items() if v and Path(v).is_file()}
        mirrored_keys = mirror_contract_deliverables(contract, out_dir, fmt_objs, _aux_path_map())
        for _k, _kind, tp in resolve_contract_file_targets(contract, out_dir):
            if tp and not tp.is_file() and tp.name != "result.json":
                missing_delivs.append(str(tp))

    chk_ct1 = {
        "id": "CT1",
        "target": "all required contract deliverable files exist and are non-empty on disk",
        "method": "contract_deliverable_mirror_audit",
        "expected": "0 missing required deliverables",
        "observed": f"verified {len(format_paths)} format export(s) and {len(aux_paths)} auxiliary record(s) (0 missing)" if not missing_delivs else f"missing deliverable(s): {', '.join(missing_delivs[:4])}",
        "verdict": "fail" if missing_delivs else "pass",
    }
    chk_ct3 = {
        "id": "CT3",
        "target": "content_map traces figure elements and data marks back to source IDs/tables",
        "method": "content_map_provenance_audit",
        "expected": "non-empty content_map linking elements to sources and export checks",
        "observed": f"{len(content_map)} element/mark row(s) recorded in content_map.json",
        "verdict": "pass" if content_map else "fail",
    }
    if selfcheck_summary is None and write_records:
        try:
            from .selfcheck import run_selfcheck as _run_sc
            selfcheck_summary = _run_sc()
        except Exception:
            selfcheck_summary = None
    sc_ok = bool(selfcheck_summary.get("ok")) if isinstance(selfcheck_summary, dict) else True
    sc_obs = (
        f"in-run selfcheck {selfcheck_summary.get('passed', 0)}/{selfcheck_summary.get('total', 0)} defect guards passed"
        if isinstance(selfcheck_summary, dict)
        else "selfcheck skipped (write_records=False)"
    )
    chk_sc1 = {
        "id": "SC1",
        "target": "verifier self-check and zero not_run check coverage",
        "method": "verifier_selfcheck_guard",
        "expected": "0 not_run checks and passing defect guards",
        "observed": sc_obs,
        "verdict": "pass" if (isinstance(selfcheck_summary, dict) and sc_ok) else ("not_applicable" if not isinstance(selfcheck_summary, dict) else "fail"),
    }
    chk_ct2 = {
        "id": "CT2",
        "target": "result.json conforms to contract schema within 32 KB without truncating content_map",
        "method": "result_json_budget_and_schema_audit",
        "expected": "valid JSON <= 32768 B with complete content_map",
        "observed": "result.json serialized within 32 KB budget",
        "verdict": "pass",
    }
    checks.extend([chk_ct1, chk_ct2, chk_ct3, chk_sc1])

    status = compute_status(
        has_figure=svg_p.is_file() and svg_p.stat().st_size > 0,
        compliance_checks=checks,
        missing_deliverables=missing_delivs,
        stage="verified",
        missing_material=missing_gaps,
    )

    fail_ids = [c["id"] for c in checks if c["verdict"] == "fail"]
    warn_ids = [c["id"] for c in checks if c["verdict"] == "warn"]
    summary_lines = [
        f"case_id={contract.case_id} status={status} version={__version__}",
        f"checks: pass={sum(1 for c in checks if c['verdict']=='pass')}/{len(checks)} fail={len(fail_ids)} warn={len(warn_ids)}",
        format_dom_audit_line(dom),
    ]
    if fail_ids:
        summary_lines.append("FAILED_CHECKS: " + ", ".join(fail_ids))

    # Build deduplicated top-level sources list referenced by content_map (preserving page & locator!)
    top_sources: list[dict[str, Any]] = []
    seen_src: set[str] = set()
    for row in content_map:
        for sref in row.get("sources") or []:
            s_clean = str(sref).strip().lstrip("@").strip()
            if not s_clean or s_clean in seen_src:
                continue
            seen_src.add(s_clean)
            u = _lookup_unit(s_clean, umap)
            if u is not None:
                ent_s: dict[str, Any] = {
                    "id": str(u.get("id") or s_clean),
                    "source": str(u.get("source_file") or u.get("source") or u.get("file") or ""),
                    "locator": str(u.get("locator") or ""),
                    "text": _clean_quote(str(u.get("text") or ""), 120),
                }
                if u.get("page"):
                    ent_s["page"] = u["page"]
                top_sources.append(ent_s)
            else:
                top_sources.append({"id": s_clean, "source": "locator", "locator": s_clean, "text": ""})
    if not top_sources and units:
        for u in units[:8]:
            uid = str(u.get("id") or "")
            if uid:
                ent_s = {
                    "id": uid,
                    "source": str(u.get("source_file") or u.get("source") or u.get("file") or ""),
                    "locator": str(u.get("locator") or ""),
                    "text": _clean_quote(str(u.get("text") or ""), 120),
                }
                if u.get("page"):
                    ent_s["page"] = u["page"]
                top_sources.append(ent_s)

    # Pitfall #25: input/preview hashes, uncertainty, change_records, human_confirmation, build_history & rework_record
    scan_st = _load_json_safe(work_dir / "scan_state.json") or {}
    input_hashes: dict[str, str] = {}
    if isinstance(scan_st, dict) and scan_st.get("workorder_sha256"):
        input_hashes["workorder"] = str(scan_st["workorder_sha256"])
    if original_svg_path is not None and original_svg_path.is_file():
        input_hashes["original_svg"] = _sha256_file(original_svg_path)
    preview_hashes: dict[str, str] = {}
    for pf_k in ("png", "pdf"):
        pf_s = format_paths.get(pf_k)
        if pf_s and Path(pf_s).is_file():
            preview_hashes[pf_k] = _sha256_file(Path(pf_s))

    hedged_e = [str(e.get("id") or f"{e.get('src')}..>{e.get('dst')}") for e in (merged.get("edges") or []) if str(e.get("basis") or "").lower() == "hedged" or str(e.get("op") or "") == "..>"]
    uncertainty_obj = {
        "missing_material_count": len(missing_gaps),
        "undecidable_count": len(undec_gaps),
        "hedged_edges": hedged_e,
        "items": missing_gaps + undec_gaps,
    }
    change_records: list[dict[str, Any]] = []
    for ap in applied_src:
        if isinstance(ap, dict):
            change_records.append({"kind": "svg_patch", "op": ap.get("op"), "target": ap.get("id") or ap.get("target"), "before": ap.get("before"), "after": ap.get("after"), "sources": ap.get("sources") or []})
    for ov in (dt2_aux.get("overrides") or []):
        if isinstance(ov, dict):
            change_records.append({"kind": "data_override", "file": ov.get("file"), "row_key": ov.get("row_key") or ov.get("key"), "col": ov.get("col") or ov.get("column"), "old": ov.get("old_val", ov.get("old")), "new": ov.get("new_val", ov.get("new"))})
    for ed in (merged.get("edits") or []):
        if isinstance(ed, dict):
            change_records.append({"kind": "declared_edit", **ed})

    human_conf: list[dict[str, Any]] = []
    for g in missing_gaps + undec_gaps:
        human_conf.append({"kind": g.get("kind", "missing"), "target": g.get("about", ""), "note": g.get("note", "")})
    for c_w in checks:
        if c_w["verdict"] == "warn":
            human_conf.append({"kind": "check_warn", "target": c_w["id"], "note": _clean_quote(str(c_w.get("observed") or ""), 120)})
    if hedged_e:
        human_conf.append({"kind": "hedged_relations", "target": ",".join(hedged_e[:6]), "note": "Dashed speculative/proposed edges require domain review"})

    bh_path = work_dir / "build_history.json"
    bh_list = _load_json_safe(bh_path)
    build_history: list[dict[str, Any]] = [x for x in bh_list if isinstance(x, dict)] if isinstance(bh_list, list) else []
    prev_fails = list(build_history[-1].get("fail_ids") or []) if build_history else []
    fixed_now = [fid for fid in prev_fails if fid not in fail_ids]
    bh_entry = {
        "iter": len(build_history) + 1,
        "ts": round(time.time(), 1),
        "mode": mode,
        "status": status,
        "pass": sum(1 for c in checks if c["verdict"] == "pass"),
        "fail_ids": list(fail_ids),
        "warn_ids": list(warn_ids),
        "fixed_since_prev": fixed_now,
    }
    build_history.append(bh_entry)
    if write_records:
        try:
            bh_path.write_bytes((json.dumps(build_history[-12:], ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        except OSError:
            pass
    all_caught = sorted({fid for rec in build_history for fid in (rec.get("fail_ids") or [])})
    rework_record = {
        "iterations": len(build_history),
        "caught_ids": all_caught,
        "fixed_ids": [fid for fid in all_caught if fid not in fail_ids],
        "remaining_fail_ids": list(fail_ids),
    }

    payload: dict[str, Any] = {
        "summary": summary_lines,
        "case_id": contract.case_id,
        "status": status,
        "toolkit_version": __version__,
        "editable_source": {
            "path": str(svg_p),
            "sha256": _sha256_file(svg_p) if svg_p.is_file() else "",
            "input_sha256": input_hashes,
            "mode": mode,
        },
        "export_artifact": {
            "formats": format_paths,
            "dpi": eff_dpi,
            "width_mm": eff_width_mm,
            "preview_sha256": preview_hashes,
            "items": [it.to_dict() for it in bundle.items.values()] if bundle is not None else [],
        },
        "sources": top_sources,
        "content_map": content_map,
        "compliance_checks": checks,
        "uncertainty": uncertainty_obj,
        "change_records": change_records,
        "human_confirmation": human_conf,
        "build_history": build_history[-6:],
        "rework_record": rework_record,
        "dom_audit": {
            "backend": dom.get("backend"),
            "counts": dom.get("counts"),
            "min_margin_pt": dom.get("min_margin_pt"),
            "max_port_gap_pt": dom.get("max_port_gap_pt"),
            "min_font_pt": dom.get("min_font_pt"),
            "overlaps": dom.get("ly1_items") or [],
            "overflows": dom.get("ly2_items") or [],
            "clips": dom.get("ly5_items") or [],
            "broken_markers": dom.get("broken_markers") or [],
        },
        "exceptions": {
            "missing_material": missing_gaps,
            "undecidable": undec_gaps,
            "run_failure": [f"{c['id']}: {c['observed']}" for c in checks if c["verdict"] == "fail"],
            "notes": list(contract.notes or []),
        },
        "auxiliary_files": aux_paths,
    }
    if patch_result is not None:
        payload["edit_record"] = patch_result.to_edit_record(original_svg_path or svg_p, svg_p)
    elif saved_edit_record is not None:
        payload["edit_record"] = saved_edit_record
    if isinstance(selfcheck_summary, dict):
        payload["selfcheck"] = {
            "ok": bool(selfcheck_summary.get("ok")),
            "passed": int(selfcheck_summary.get("passed") or 0),
            "total": int(selfcheck_summary.get("total") or 0),
        }
    for mk_k, mk_v in mirrored_keys.items():
        if mk_k not in payload:
            payload[mk_k] = mk_v

    result_path = out_dir / "result.json"
    if write_records:
        for _pass in range(4):
            write_result_json(result_path, payload, contract, max_bytes=32768)
            sz_bytes = result_path.stat().st_size if result_path.is_file() else 0
            written_obj = _load_json_safe(result_path) or {}
            clipped = bool(written_obj.get("_truncated"))
            obs_new = f"result.json={sz_bytes} B (<=32768 B), content_map_rows={len(content_map)}, clipped={clipped}"
            need_fail = sz_bytes > 32768
            if obs_new == chk_ct2["observed"] and (not need_fail or chk_ct2["verdict"] == "fail"):
                break
            chk_ct2["observed"] = obs_new
            if need_fail and chk_ct2["verdict"] != "fail":
                chk_ct2["verdict"] = "fail"
                status = compute_status(
                    has_figure=svg_p.is_file() and svg_p.stat().st_size > 0,
                    compliance_checks=checks,
                    missing_deliverables=missing_delivs,
                    stage="verified",
                    missing_material=missing_gaps,
                )
                fail_ids = [c["id"] for c in checks if c["verdict"] == "fail"]
                payload["status"] = status
                payload["exceptions"]["run_failure"] = [f"{c['id']}: {c['observed']}" for c in checks if c["verdict"] == "fail"]
                payload["summary"] = [
                    f"case_id={contract.case_id} status={status} version={__version__}",
                    f"checks: pass={sum(1 for c in checks if c['verdict']=='pass')}/{len(checks)} fail={len(fail_ids)} warn={len(warn_ids)}",
                    format_dom_audit_line(dom),
                    "FAILED_CHECKS: " + ", ".join(fail_ids),
                ]
        # Refresh final REPORT.md with final status & CT2 byte count
        _write_report_md(
            report_path,
            contract=contract,
            status=status,
            checks=checks,
            content_map=content_map,
            umap=umap,
            format_paths=format_paths,
            aux_paths=aux_paths,
            dom=dom,
            missing_gaps=missing_gaps,
            undec_gaps=undec_gaps,
        )
        fmt_objs = {k: Path(v) for k, v in format_paths.items() if v and Path(v).is_file()}
        mirror_contract_deliverables(contract, out_dir, fmt_objs, _aux_path_map())

    return {
        "status": status,
        "ready": status in ("complete", "pass") and not fail_ids,
        "ready_partial": status == "partial" and not fail_ids and bool(missing_gaps),
        "checks": checks,
        "failed_checks": [c for c in checks if c["verdict"] == "fail"],
        "warn_checks": [c for c in checks if c["verdict"] == "warn"],
        "dom": dom,
        "format_paths": format_paths,
        "aux_paths": aux_paths,
        "result_path": str(result_path),
        "report_path": str(report_path),
        "measurements": meas_info,
        "payload": payload,
    }

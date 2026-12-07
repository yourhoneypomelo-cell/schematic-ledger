"""Structured records, completeness/contract audits, 3-class exceptions, build history,
rework record, and <=150-line REPORT.md generator (AC11, AC12, DF7).

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

from .contract import CaseContract, compute_status, resolve_contract_file_targets
from .layout import FigureLayout
from .ledger import Ledger

# ---------------------------------------------------------------------------
# Completeness checks CP1-CP6, structured SVG claim read-back & FN1
# ---------------------------------------------------------------------------

_CP1_STOP = set(
    "the and for with from into that this using show draw include panel figure values exact "
    "label labels must required edit update verify clearly keep preserve direct against source "
    "paper data table chart plot schematic diagram mechanism workflow structure layer layers "
    "legend grammar inside above below across between under over each both all only real true "
    "node nodes edge edges group groups arrow arrows bars error series items element elements "
    "mode file files path unit units".split()
)
_REL_STOP = _CP1_STOP | set(
    "a an of in on at to by via or as is are was be may might could can will should also then "
    "than not no intermediate production transcription signaling signal mark repressive epithelial "
    "gene genes protein proteins catalyst catalysts cathode anode front back contact pathway "
    "process cell cells patient patients level levels activity expression relay surface site sites "
    "compartment containing clinical hedged relation proposed hypothesized experimental observation "
    "author potentially possible possibly indirect link dashed solid inferred perturbation backed "
    "findings parallel upstream downstream energy pharmacological activator effect effector functions "
    "role note dual therapy limitation contribution risk charge carrier transport alignment band "
    "shift change ratio categories max min opt optimal peak average mean vs per phosphorylation "
    "degradation regulation repression activation inhibition suppression synthesis stress adaptation "
    "survival".split()
)
_MOD_TOKS = set("excess excessive ko kd dko cko knockout knockdown depletion deletion deficiency loss mutant mutated inhibitor".split())
_LOF_RE = re.compile(r"(?i)\b(?:ko|kd|dko|cko|knockout|knockdown|depletion|deletion|deficiency|loss(?:-of-function)?|lof|inhibition|silencing|sh[a-z0-9]{2,}|si[a-z0-9]{2,})\b")
_HEDGE_RE = re.compile(r"(?i)(?:\b(?:may|might|could|potentially|possible|possibly|proposed|hypothesized|hedged)\b|可能|推测|假设)")
_BIND_V_RE = re.compile(r"(?i)(?:bind|captur|interact|recruit|coupl|associat|adsorb|complex|结合|捕获|相互作用|招募|偶联)")
_GEN_CARGO = set("electron electrons hole holes e- h+ proton protons ion ions charge carrier link indirect signal energy".split())
_UNIT_PAT = r"(?:wt\s+per\s+mille|wt‰|per\s+mille|‰|%|°\s*C|℃|deg\.?\s*C|kDa|mmol|μmol|umol|mol|mM|μM|uM|nM|M|eV|keV|MeV|nm|μm|um|mm|cm|mV|kV|V|mA|μA|uA|mg|μg|ug|ng|kg|g|mW|kW|W|hrs?|hours?|h|min|fxn|kb|bp|C|K)(?![A-Za-z0-9])"
_UCANON = {
    "wt per mille": "permille", "wt‰": "permille", "per mille": "permille", "‰": "permille", "%": "%",
    "°c": "c", "℃": "c", "deg c": "c", "deg. c": "c", "C": "c", "hr": "h", "hrs": "h", "hour": "h",
    "hours": "h", "h": "h", "min": "min", "M": "molar", "mM": "mmolar", "uM": "umolar", "nM": "nmolar",
    "m": "meter", "mm": "mm", "um": "um", "nm": "nm", "cm": "cm", "eV": "ev", "keV": "kev", "MeV": "mev",
    "mV": "mv", "kV": "kv", "V": "v", "mA": "ma", "uA": "ua", "mg": "mg", "ug": "ug", "ng": "ng",
    "kg": "kg", "g": "g", "mW": "mw", "kW": "kw", "W": "w", "K": "k", "mmol": "mmol", "umol": "umol",
    "mol": "mol", "kDa": "kda", "fxn": "fxn", "kb": "kb", "bp": "bp",
}
_UMATCH = {
    "permille": re.compile(r"(?i)(?:wt\s*‰|wt\s+per\s+mille|per\s+mille|‰|o/oo)"),
    "%": re.compile(r"(?i)(?:%|\bpct\b|\bpercent\b)"),
    "c": re.compile(r"(?:°\s*C|℃|\bdeg\.?\s*C\b|(?<=\d)\s*C(?![A-Za-z0-9]))"),
    "molar": re.compile(r"(?<![A-Za-z])M(?![A-Za-z0-9])"),
    "mmolar": re.compile(r"(?<![A-Za-z])mM(?![A-Za-z0-9])"),
    "umolar": re.compile(r"(?<![A-Za-z])[uμµ]M(?![A-Za-z0-9])"),
    "nmolar": re.compile(r"(?<![A-Za-z])nM(?![A-Za-z0-9])"),
    "h": re.compile(r"(?i)(?<![A-Za-z])(?:h|hrs?|hours?)(?![A-Za-z0-9])"),
}
_E_OPT = r"(?:[A-Za-z][A-Za-z0-9αβγδμκ\-/*+]*\s+)?"
_N_PAT = r"[-−+]?\d[\d,]*(?:\.\d+)?"
_TR_PATS = (
    re.compile(rf"(?P<e1>{_E_OPT})(?P<n1>{_N_PAT})\s*(?P<u1>{_UNIT_PAT})?\s*(?:->|→|=>|⟶)\s*(?P<e2>{_E_OPT})(?P<n2>{_N_PAT})\s*(?P<u2>{_UNIT_PAT})?"),
    re.compile(rf"(?:(?i:\bfrom\s+)|(?<=\())(?P<e1>{_E_OPT})(?P<n1>{_N_PAT})\s*(?P<u1>{_UNIT_PAT})?\s+(?i:to)\s+(?P<e2>{_E_OPT})(?P<n2>{_N_PAT})\s*(?P<u2>{_UNIT_PAT})?"),
    re.compile(rf"从\s*(?P<n1>{_N_PAT})\s*(?P<u1>{_UNIT_PAT})?\s*(?:变化?|提升|升高|增加|降低|下降|移|到|至)+\s*(?P<n2>{_N_PAT})\s*(?P<u2>{_UNIT_PAT})?"),
)
_QTY_RE = re.compile(rf"(?<![A-Za-z0-9.\u0370-\u03ff])(?P<n>{_N_PAT})\s*(?P<u>{_UNIT_PAT})")
_REF_PRE_RE = re.compile(r"(?i)(?:\b(?:table|fig\.?|figure|step|panel|pp?\.|no\.|sheet|column|row|version|v)\s*|[±]\s*|\+/-\s*)$")
_EXCL_RE = re.compile(r"(?:\s*[—–-]{1,2}\s*|\(\s*|;\s*|,\s*)\bNOT\b.*$")
_XFER_RE = re.compile(
    r"(?i)(?P<cargo>[A-Za-z0-9αβγδμκ*][^->→=>;:,()]{0,42}?)\s+(?:(?:is|are|gets?|being)\s+)?"
    r"(?:transferred|transfer|shuttled|shuttle|transported|transport|migrates?|migrating|diffuses?|diffusing|moves?|moving|translocates?|translocating|flows?|carried|spills?\s+over)\s+"
    r"from\s+(?P<chain>[A-Za-z0-9αβγδμκ*+\-/]+(?:\s+[A-Za-z0-9αβγδμκ*+\-/]+){0,2}(?:\s+to\s+[A-Za-z0-9αβγδμκ*+\-/]+(?:\s+[A-Za-z0-9αβγδμκ*+\-/]+){0,2})+)"
)
_FROM_TO_RE = re.compile(
    r"(?i)(?:(?P<cargo>(?:electrons?|holes?|e-|h\+|protons?|ions?|charge|indirect\s+link|link|signal))\s*(?:\([^)]{0,12}\)\s*)?)?"
    r"\bfrom\s+(?P<chain>[A-Za-z][A-Za-z0-9αβγδμκ*+\-/]*(?:\s+to\s+[A-Za-z][A-Za-z0-9αβγδμκ*+\-/]*)+)"
)
_CN_XFER_RE = re.compile(r"(?P<cargo>[A-Za-z0-9αβγδμκ*\u4e00-\u9fff+\-/]{1,24}?)\s*从\s*(?P<src>[A-Za-z0-9αβγδμκ*\u4e00-\u9fff+\-/]{1,20}?)\s*(?:转移|迁移|传输|扩散|转运|流向|输送|溢流)(?:到|至)\s*(?P<dst>[A-Za-z0-9αβγδμκ*\u4e00-\u9fff+\-/]{1,20})")
_NEG_V = r"negatively\s+regulates?|negative\s+regulation\s+of|translational\s+repression\s+of|inhibits?|inhibiting|suppresses?|suppressing|represses?|repressing|silences?|silencing|blocks?|blocking|attenuates?|reduces?|decreases?|downregulates?|demethylates?|depletes?|degrades?"
_POS_V = r"activates?|activating|stimulates?|stimulating|promotes?|promoting|enhances?|enhancing|increases?|increasing|raises?|raising|drives?|driving|induces?|inducing|triggers?|phosphorylates?|upregulates?|sustains?|creates?|generates?|produces?|catalyzes?|converts?"
_BND_V = r"binds?(?:\s+to)?|captures?|interacts?\s+with|recruits?|associates?\s+with|couples?\s+with"
_BIN_RE = re.compile(rf"(?i)^(?P<s>.+?)\s+(?:(?:may|might|could|potentially|directly|also|further|effectively)\s+)*(?P<v>(?:(?:{_BND_V})\s+and\s+(?:{_POS_V})|(?:{_NEG_V})\s*/\s*(?:{_NEG_V})|(?:{_POS_V})\s*/\s*(?:{_POS_V})|{_NEG_V}|{_POS_V}|{_BND_V}))\s+(?P<o>.+)$")
_CN_BIN_RE = re.compile(r"^(?P<s>[A-Za-z0-9αβγδμκ*\u4e00-\u9fff()（）\-/+\s]{1,36}?)(?P<v>抑制|阻遏|阻断|降低|减少|下调|沉默|降解|削弱|激活|促进|增强|提高|升高|增加|上调|诱导|驱动|磷酸化|催化|结合|捕获)(?P<o>[A-Za-z0-9αβγδμκ*\u4e00-\u9fff()（）\-/+\s]{1,36})$")
_CONJ_V_RE = re.compile(rf"(?i)\s+and\s+(?=(?:(?:may|might|could|potentially|also)\s+)*(?:{_NEG_V}|{_POS_V}|{_BND_V})\b)")
_GREEK_MAP = (("α", "a"), ("β", "b"), ("γ", "g"), ("δ", "d"), ("ε", "e"), ("ζ", "z"), ("θ", "th"), ("κ", "k"), ("λ", "l"), ("μ", "u"), ("µ", "u"), ("σ", "s"), ("τ", "t"), ("ω", "w"), ("−", "-"), ("–", "-"), ("—", "-"))
_PTM_PFX_RE = re.compile(r"^(?:p|ac|ub|me|sumo)-([a-z0-9]{2,})$")
_CJK_EN_ALIASES = {
    "细胞核": ("nucleus", "nuclear"), "细胞质": ("cytoplasm", "cytosol"), "线粒体": ("mitochondr",),
    "细胞膜": ("membrane",), "抑制": ("inhibit", "suppress", "repress", "decrease"), "激活": ("activat", "promot", "stimulat"),
    "磷酸化": ("phosphorylat",), "去甲基化": ("demethylat",), "转移": ("metastas", "transfer"), "图例": ("legend",),
    "图注": ("caption", "not to scale"), "误差": ("error", "err"), "比例": ("scale",), "未按比例": ("not to scale",),
    "催化": ("cataly",), "选择性": ("selectiv",), "含氧": ("oxygenate",), "柱状图": ("bar",), "折线图": ("line",),
    "流程": ("workflow",), "编辑": ("edit",), "基因": ("gene",), "蛋白": ("protein",), "激酶": ("kinase",),
    "药物": ("drug",), "吸收层": ("absorber",), "电子传输": ("electron transport", "etl"),
    "空穴传输": ("hole transport", "htl"), "钙钛矿": ("perovskite",),
}


def _norm_cp_text(s: str) -> str:
    t = s.lower()
    for a, b in _GREEK_MAP: t = t.replace(a, b)
    return t


def _norm_unit(u: str) -> str:
    raw = re.sub(r"\s+", " ", (u or "").replace("μ", "u").replace("µ", "u").strip())
    return _UCANON.get(raw) or _UCANON.get(raw.lower()) or raw.lower().replace(" ", "")


def _parse_dec(s: str) -> Optional[Decimal]:
    try:
        d = Decimal(re.sub(r"(?<=\d),(?=\d{3}\b)", "", (s or "").replace("−", "-").replace("–", "-").strip()))
        return d if d.is_finite() and abs(d.adjusted()) < 300 else None
    except (InvalidOperation, ValueError):
        return None


def _nums_in_text(text: str) -> list[Decimal]:
    cl = re.sub(r"(?<=\d)-(?=\d)", " ", re.sub(r"(?<=\d),(?=\d{3}\b)", "", (text or "").replace("−", "-").replace("–", "-").replace("—", "-")))
    return [d for m in re.finditer(r"(?<![A-Za-z0-9.\u0370-\u03ff])([-+]?\d+(?:\.\d+)?)(?![0-9.])", cl) for d in (_parse_dec(m.group(1)),) if d is not None]


def _has_unit(text: str, uc: str) -> bool:
    if not uc: return True
    pat = _UMATCH.get(uc)
    if pat is not None: return bool(pat.search(text or ""))
    return bool(re.search(rf"(?i)(?<![A-Za-z]){re.escape(uc)}(?![A-Za-z0-9])", (text or "").replace("μ", "u").replace("µ", "u")))


def _ltag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _is_hidden(el: ET.Element, pm: dict[ET.Element, ET.Element]) -> bool:
    is_txt = _ltag(el.tag) in ("text", "tspan")
    cur: Optional[ET.Element] = el
    while cur is not None:
        st = (cur.attrib.get("style") or "").lower()
        stc = st.replace(" ", "")
        if (cur.attrib.get("display") or "").strip().lower() == "none" or "display:none" in stc: return True
        if (cur.attrib.get("visibility") or "").strip().lower() in ("hidden", "collapse") or "visibility:hidden" in stc: return True
        op = (cur.attrib.get("opacity") or "").strip()
        if op in ("0", "0.0") or re.search(r"\bopacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$)", st): return True
        if is_txt:
            fs = (cur.attrib.get("font-size") or "").strip().lower()
            mfs = re.search(r"\bfont-size\s*:\s*([0-9.]+)", st)
            if (fs and re.match(r"^0+(?:\.0+)?(?:px|pt|em|rem|%)?$", fs)) or (mfs and float(mfs.group(1)) <= 0.0): return True
            if cur is el:
                fl = (el.attrib.get("fill") or "").strip().lower()
                sk = (el.attrib.get("stroke") or "").strip().lower()
                fo = (el.attrib.get("fill-opacity") or "").strip()
                no_sk = (not sk or sk in ("none", "transparent")) and ("stroke:" not in stc or "stroke:none" in stc)
                if no_sk and (fl in ("none", "transparent") or "fill:none" in stc or "fill:transparent" in stc or fo in ("0", "0.0") or re.search(r"\bfill-opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$)", st)):
                    return True
        cur = pm.get(cur)
    return False


def _split_top(s: str, sep_re: str) -> list[str]:
    out, depth, buf, i, cre = [], 0, [], 0, re.compile(sep_re)
    while i < len(s):
        ch = s[i]
        if ch in "([（【": depth += 1; buf.append(ch); i += 1
        elif ch in ")]）】": depth = max(0, depth - 1); buf.append(ch); i += 1
        elif depth == 0 and (m := cre.match(s, i)): out.append("".join(buf).strip()); buf = []; i = m.end()
        else: buf.append(ch); i += 1
    if buf: out.append("".join(buf).strip())
    return [p for p in out if p]


def _entity_tokens(phrase: str) -> tuple[list[str], bool]:
    p = re.sub(r"\([^)]*\)", lambda m: f" {m.group(0)[1:-1]} " if len(m.group(0)) <= 22 else " ", _EXCL_RE.sub("", phrase or "").strip())
    toks, has_mod = [], False
    for rt in re.findall(r"[\u4e00-\u9fff]+[A-Za-z0-9αβγδμκ*+\-]*|[A-Za-z0-9αβγδμκ*][A-Za-z0-9αβγδμκ/*\-+']*", p):
        nt = _norm_cp_text(rt.strip("'*.,;:"))
        if not nt: continue
        if re.search(r"[\u4e00-\u9fff]", nt):
            if len(nt) >= 2 and nt not in toks: toks.append(nt)
            continue
        if nt in _MOD_TOKS or _LOF_RE.search(nt): has_mod = True
        mp = _PTM_PFX_RE.match(nt)
        if mp: nt = mp.group(1)
        if nt in _REL_STOP or nt.isdigit() or len(nt) < 2: continue
        if len(nt) == 2 and not (re.search(r"[A-Z]", rt) or re.search(r"[\d*+\-]", rt)): continue
        if "/" in nt and not re.search(r"\d", nt):
            for sp in nt.split("/"):
                sp = sp.strip()
                if len(sp) >= 2 and sp not in _REL_STOP and sp not in toks: toks.append(sp)
        elif nt not in toks: toks.append(nt)
    return toks, has_mod


def _tok_hit(tok: str, norm_t: str, comp_t: str) -> bool:
    if not tok or not norm_t: return False
    if re.search(r"[\u4e00-\u9fff]", tok):
        return tok in norm_t or re.sub(r"[\s\-_/*()]+", "", tok) in comp_t
    base = tok.strip("*")
    if len(base) <= 2: return bool(re.search(rf"(?<![a-z0-9/]){re.escape(base)}(?![a-z0-9/])", norm_t))
    if tok in norm_t or base in norm_t:
        return True if len(base) > 3 else bool(re.search(rf"(?<![a-z0-9]){re.escape(base)}(?![a-z0-9])", norm_t))
    cb = re.sub(r"[\s\-_/*()]+", "", base)
    if len(cb) >= 4 and cb in comp_t: return True
    mb = re.match(r"^([a-z]{4,})\d*[a-z]?$", cb)
    return bool(mb and mb.group(1) in comp_t)


def _token_in_drawn(tok: str, drawn_norm: str, drawn_compact: str) -> bool:
    if tok in drawn_norm: return True
    ct = re.sub(r"[\s\-_/()]+", "", tok)
    if len(ct) >= 3 and ct in drawn_compact: return True
    mb = re.match(r"^([a-z]{3,})\d*[a-z]?$", ct)
    return bool(mb and len(mb.group(1)) >= 4 and mb.group(1) in drawn_compact)


def _extract_claim_model(*, svg_path: Optional[Path], ledger: Optional[Ledger], layout: Optional[FigureLayout], bound_panels: Optional[list[Any]], patched_texts: Optional[list[str]], refined_summary: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Read ground-truth nodes, groups, edges, and visible SVG text (no edge.why or edit.before)."""
    nodes, groups, edges, vis_d, vis_p, used_svg, has_leg = {}, {}, [], [], [], False, False
    ln_m = {n.id: n for n in ledger.nodes} if ledger else {}
    lg_m = {g.id: g for g in ledger.groups} if ledger else {}
    le_m = {e.id: e for e in ledger.edges} if ledger else {}
    if svg_path is not None and svg_path.is_file():
        try:
            from .svgin import _visible_svg_texts, extract_svg_element_text
            root = ET.parse(svg_path).getroot()
            pm = {c: p for p in root.iter() for c in p}
            used_svg = True
            for el in root.iter():
                if _is_hidden(el, pm): continue
                eid, cls, lt = el.attrib.get("id", ""), el.attrib.get("class", ""), _ltag(el.tag)
                if "legend" in eid.lower() or "data-legend-item" in cls: has_leg = True
                if lt != "g": continue
                srcs = [s for s in (el.attrib.get("data-sources") or "").split(",") if s]
                if eid.startswith("group-"):
                    gid = eid[6:]
                    ts = [extract_svg_element_text(t) for t in el.iter() if _ltag(t.tag) == "text" and not _is_hidden(t, pm)]
                    hdr = ts[0] if ts else (el.attrib.get("data-label") or (lg_m[gid].label if gid in lg_m else gid))
                    groups[gid] = {"id": gid, "svg_id": eid, "text": hdr, "sources": srcs or (list(lg_m[gid].sources) if gid in lg_m else []), "members": []}
                elif eid.startswith("node-"):
                    nid, ln = eid[5:], ln_m.get(eid[5:])
                    ts = [extract_svg_element_text(t) for t in el.iter() if _ltag(t.tag) == "text" and not _is_hidden(t, pm)]
                    nodes[nid] = {"id": nid, "svg_id": eid, "group": el.attrib.get("data-in") or (ln.group if ln else "") or "", "text": " ".join(t for t in ts if t).strip() or (el.attrib.get("data-label") or ""), "aka": (ln.aka if ln else ""), "sources": srcs or (list(ln.sources) if ln else [])}
                elif eid.startswith("rel-"):
                    rid, le = eid[4:], le_m.get(eid[4:])
                    ts = [extract_svg_element_text(t) for t in el.iter() if _ltag(t.tag) == "text" and not _is_hidden(t, pm)]
                    edges.append({"id": rid, "svg_id": eid, "src": el.attrib.get("data-from") or (le.src if le else ""), "dst": el.attrib.get("data-to") or (le.dst if le else ""), "op": el.attrib.get("data-op") or (le.op if le else ""), "basis": el.attrib.get("data-basis") or (le.basis if le else "direct"), "verb": (" ".join(t for t in ts if t) + " " + (el.attrib.get("data-verb") or (le.verb if le else ""))).strip(), "cond": (le.cond if le else ""), "sources": srcs or (list(le.sources) if le else [])})
            for nid, nd in nodes.items():
                if nd["group"] in groups: groups[nd["group"]]["members"].append(nid)
            for tel, txt in _visible_svg_texts(root):
                if _is_hidden(tel, pm): continue
                tid, tcls, oid, osrcs, cur = tel.attrib.get("id", ""), tel.attrib.get("class", ""), tel.attrib.get("id", "") or "svg", [], tel
                while cur is not None:
                    cid = cur.attrib.get("id", "")
                    if cid.startswith(("node-", "group-", "rel-", "panel-")):
                        oid, osrcs = cid, [s for s in (cur.attrib.get("data-sources") or "").split(",") if s]; break
                    cur = pm.get(cur)
                (vis_p if ("caption" in tid.lower() or "caption" in tcls.lower()) else vis_d).append((oid, osrcs, txt))
        except Exception:
            used_svg = False
    if not used_svg:
        if layout is not None:
            has_leg = bool(layout.legend_rect is not None and layout.legend_items)
            for g in layout.groups:
                groups[g.spec.id] = {"id": g.spec.id, "svg_id": f"group-{g.spec.id}", "text": g.spec.label, "sources": list(g.spec.sources), "members": []}
                vis_d.append((f"group-{g.spec.id}", list(g.spec.sources), g.spec.label))
            for n in layout.nodes:
                gid = n.spec.group or ""
                nodes[n.spec.id] = {"id": n.spec.id, "svg_id": f"node-{n.spec.id}", "group": gid, "text": n.spec.label, "aka": n.spec.aka, "sources": list(n.spec.sources)}
                if gid in groups: groups[gid]["members"].append(n.spec.id)
                qt = f" {n.spec.qty} {n.spec.unit}".strip() if n.spec.qty is not None and n.spec.unit else ""
                vis_d.append((f"node-{n.spec.id}", list(n.spec.sources), (n.spec.label + (" " + qt if qt else "")).strip()))
            for e in layout.edges:
                lbl = (getattr(e, "label_text", "") or e.spec.verb or "").strip()
                edges.append({"id": e.spec.id, "svg_id": f"rel-{e.spec.id}", "src": e.spec.src, "dst": e.spec.dst, "op": e.spec.op, "basis": e.spec.basis, "verb": f"{lbl} {e.spec.verb}".strip(), "cond": e.spec.cond, "sources": list(e.spec.sources)})
                if lbl: vis_d.append((f"rel-{e.spec.id}", list(e.spec.sources), lbl))
            vis_p.extend(("caption", [], cl) for cl in layout.caption_lines)
            vis_d.extend(("title", [], tl) for tl in layout.title_lines)
        elif isinstance(refined_summary, dict):
            has_leg = bool(refined_summary.get("has_legend"))
            rn, rg, re_ = set(refined_summary.get("node_ids") or []), set(refined_summary.get("group_ids") or []), set(refined_summary.get("edge_ids") or [])
            if ledger:
                for g in ledger.groups:
                    if g.id in rg: groups[g.id] = {"id": g.id, "svg_id": f"group-{g.id}", "text": g.label, "sources": list(g.sources), "members": []}
                for n in ledger.nodes:
                    if n.id in rn:
                        gid = n.group or ""
                        nodes[n.id] = {"id": n.id, "svg_id": f"node-{n.id}", "group": gid, "text": n.label, "aka": n.aka, "sources": list(n.sources)}
                        if gid in groups: groups[gid]["members"].append(n.id)
                for e in ledger.edges:
                    if e.id in re_: edges.append({"id": e.id, "svg_id": f"rel-{e.id}", "src": e.src, "dst": e.dst, "op": e.op, "basis": e.basis, "verb": e.verb, "cond": e.cond, "sources": list(e.sources)})
            vis_d.extend(("svg", [], str(t)) for t in (refined_summary.get("drawn_texts") or refined_summary.get("all_texts") or []))
            if refined_summary.get("caption_text"): vis_p.append(("caption", [], str(refined_summary["caption_text"])))
        for bp in (bound_panels or []):
            tbl = getattr(bp, "table", None)
            if tbl: vis_d.extend(("panel", [], " ".join(str(v) for v in rw.values())) for rw in (getattr(tbl, "rows", None) or [])[:30] if isinstance(rw, dict))
        vis_d.extend(("patched", [], str(t)) for t in (patched_texts or []))
    gap_txt = _norm_cp_text(" ".join(f"{g.about} {g.note}" for g in (ledger.gaps if ledger else []) if g.kind in ("missing", "unreadable", "absent")))
    return {"used_svg": used_svg, "has_legend": has_leg, "nodes": nodes, "groups": groups, "edges": edges, "vis_drawn": vis_d, "vis_prose": vis_p, "gap_text": gap_txt, "cond_texts": [(e["svg_id"], e["sources"], e["cond"]) for e in edges if e.get("cond")]}


def _resolve_entities(phrase: str, nodes: dict[str, dict[str, Any]], groups: dict[str, dict[str, Any]]) -> tuple[set[str], set[str]]:
    toks, has_mod = _entity_tokens(phrase)
    if not toks: return set(), set()
    sn: list[tuple[float, str]] = []
    for nid, nd in nodes.items():
        raw = nd["text"] or ""
        hp = raw.split("(", 1)[0]
        hn, hc = _norm_cp_text(hp), re.sub(r"[\s\-_/*()]+", "", _norm_cp_text(hp))
        fn = _norm_cp_text(f"{raw} {nd.get('aka', '')} {nid.replace('_', ' ')}")
        fc = re.sub(r"[\s\-_/*()]+", "", fn)
        hits, hb = 0, 0.0
        for tk in toks:
            if _tok_hit(tk, fn, fc):
                hits += 1; hb += (1.0 if _tok_hit(tk, hn, hc) else 0.35) + (0.3 if ("*" in tk and tk in fn) else 0.0)
        if hits == 0 or (len(toks) >= 2 and hits < max(1, (len(toks) + 1) // 2) and hb < 1.2): continue
        ntoks = [x for x in re.findall(r"[a-z0-9]+", hn) if x not in _REL_STOP]
        pen = -1.5 if (not has_mod and any(_tok_hit(m, hn, hc) for m in _MOD_TOKS)) else 0.0
        sn.append(((hits / len(toks)) * 3.0 + hb + hits / max(1, len(ntoks) + 1) + pen, nid))
    mx = max((s for s, _ in sn), default=0.0)
    direct = {nid for s, nid in sn if s >= mx - 0.55} if mx > 0.5 else set()
    sg: list[tuple[float, str]] = []
    for gid, gd in groups.items():
        rg = gd["text"] or ""
        hn, hc = _norm_cp_text(rg.split("(", 1)[0]), re.sub(r"[\s\-_/*()]+", "", _norm_cp_text(rg.split("(", 1)[0]))
        fn = _norm_cp_text(f"{rg} {gid.replace('_', ' ')}")
        h0 = sum(1 for tk in toks if _tok_hit(tk, hn, hc))
        if h0: sg.append((h0 * 2.0 / len(toks), gid))
        else:
            h1 = sum(1 for tk in toks if _tok_hit(tk, fn, re.sub(r"[\s\-_/*()]+", "", fn)))
            if h1: sg.append((h1 * 0.4, gid))
    mg, comp = max((s for s, _ in sg), default=0.0), set()
    if mg >= 1.0:
        for s, gid in sg:
            if s >= mg - 0.25: comp.update(groups[gid]["members"])
    return direct, comp


def _find_svg_path(edges: list[dict[str, Any]], srcs: set[str], dsts: set[str], *, mode: str, max_hops: int = 3, cargo_toks: Optional[list[str]] = None, require_hedged: bool = False) -> Optional[list[dict[str, Any]]]:
    if not srcs or not dsts: return None
    adj: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for e in edges:
        u, v, op = e.get("src", ""), e.get("dst", ""), e.get("op", "")
        if u and v:
            adj.setdefault(u, []).append((v, e))
            if op in ("--", "<->"): adj.setdefault(v, []).append((u, e))
    q: deque[tuple[str, list[dict[str, Any]], int, bool, bool]] = deque((s, [], 0, False, False) for s in sorted(srcs))
    vis: set[tuple[str, int, int, bool, bool]] = set()
    while q:
        cur, path, neg_c, hdg, cg = q.popleft()
        if path and cur in dsts and (not require_hedged or hdg) and (not cargo_toks or cg):
            if (mode == "neg" and neg_c % 2 == 1) or (mode == "pos" and neg_c % 2 == 0) or (mode == "flow" and neg_c == 0) or mode == "any": return path
            if mode == "bind" and any(pe["op"] in ("--", "<->") or _BIND_V_RE.search(pe.get("verb", "")) for pe in path): return path
        if len(path) >= max_hops: continue
        for nxt, e in adj.get(cur, ()):
            if any(pe["id"] == e["id"] for pe in path) or (mode == "flow" and e.get("op") == "-|"): continue
            nn, nh, nc = neg_c + (1 if e.get("op") == "-|" else 0), hdg or e.get("op") == "..>" or e.get("basis") == "hedged", cg
            if cargo_toks and not nc:
                vn = _norm_cp_text(f"{e.get('verb', '')} {e.get('cond', '')}")
                nc = any(_tok_hit(ct, vn, re.sub(r"[\s\-_/*()]+", "", vn)) for ct in cargo_toks)
            k = (nxt, len(path) + 1, nn % 2, nh, nc)
            if k not in vis: vis.add(k); q.append((nxt, path + [e], nn, nh, nc))
    return None


def _match_qty(val: Decimal, uc: str, vis_d: list[tuple[str, list[str], str]], ob: dict[str, str], extra: Optional[list[tuple[str, list[str], str]]] = None) -> Optional[tuple[str, list[str]]]:
    for oid, srcs, txt in vis_d:
        if any(d == val for d in _nums_in_text(txt)) and (_has_unit(txt, uc) or _has_unit(ob.get(oid, ""), uc)): return oid, srcs
    for oid, srcs, txt in (extra or ()):
        if any(d == val for d in _nums_in_text(txt)) and _has_unit(txt, uc): return oid, srcs
    return None


def _ent_vis_ok(ent: str, other: str, vn: str, vc: str) -> bool:
    et, ot = _norm_cp_text((ent or "").strip(" :;,()[]")), _norm_cp_text((other or "").strip(" :;,()[]"))
    if not et or len(et) < 2 or et in _REL_STOP or et.isdigit(): return True
    if et == ot or et not in ot: return _tok_hit(et, vn, vc)
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(et)}(?![a-z0-9\-/])", vn))


def _audit_structured_claims(req_elems: list[str], model: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nodes, groups, edges, vis_d, conds, gtxt = model["nodes"], model["groups"], model["edges"], model["vis_drawn"], model["cond_texts"], model["gap_text"]
    ob: dict[str, str] = {}
    for oid, _, txt in vis_d: ob[oid] = (ob.get(oid, "") + " " + txt).strip()
    vn = _norm_cp_text(" ".join(t for _, _, t in vis_d))
    vc = re.sub(r"[\s\-_/*()]+", "", vn)
    rows, fails = [], []

    def _rec(idx: int, req: str, kind: str, clm: str, ok: bool, det: str, sids: list[str], srcs: list[str]) -> None:
        r = {"source": f"W:/required_elements/{idx}", "quote": req[:120], "kind": kind, "claim": clm[:96], "verdict": "pass" if ok else "fail", "detail": det[:150], "svg_ids": sorted(dict.fromkeys(sids))[:6], "evidence_sources": sorted(dict.fromkeys(srcs))[:6]}
        rows.append(r)
        if not ok: fails.append(r)

    for idx, req in enumerate(req_elems):
        rl = req.lower()
        if any(k in rl for k in ("data-change propagation", "propagation verification", "updated value", "in a copy", "locked-layout v2 edit", "caption", "scale note", "not to scale", "图注", "比例")): continue
        if ("color mapping" in rl or "colour mapping" in rl) and ("legend" in rl or "data-bound" in rl): continue
        creq = _EXCL_RE.sub("", req).strip()
        is_ch = bool(re.search(r"(?i)\b(?:bar|line|scatter|box)\s*(?:chart|plot)\b|data-bound\s+(?:bar|line)", rl))
        if gtxt:
            gt, _ = _entity_tokens(creq)
            if gt and sum(1 for t in gt if t in gtxt) >= max(1, (len(gt) + 1) // 2):
                _rec(idx, req, "gap", creq[:60], True, "covered by declared gap missing", [], []); continue

        spans: list[tuple[int, int]] = []
        for pat in _TR_PATS:
            for m in pat.finditer(creq):
                if any(a <= m.start() < b for a, b in spans): continue
                gd = m.groupdict()
                u2r = (gd.get("u2") or "").strip(); u1r = (gd.get("u1") or u2r).strip()
                d1, d2 = _parse_dec(gd["n1"]), _parse_dec(gd["n2"])
                both_dec = ("." in gd["n1"] and "." in gd["n2"])
                if d1 is None or d2 is None or (not u2r and not both_dec): continue
                spans.append((m.start(), m.end()))
                e1, e2 = (gd.get("e1") or "").strip(), (gd.get("e2") or "").strip()
                h1, h2 = _match_qty(d1, _norm_unit(u1r), vis_d, ob), _match_qty(d2, _norm_unit(u2r), vis_d, ob)
                mp = ([f"start {gd['n1']} {u1r}".strip()] if not h1 else []) + ([f"end {gd['n2']} {u2r}".strip()] if not h2 else []) + ([f"start entity '{e1}'"] if not _ent_vis_ok(e1, e2, vn, vc) else []) + ([f"end entity '{e2}'"] if not _ent_vis_ok(e2, e1, vn, vc) else [])
                _rec(idx, req, "num_shift", m.group(0).strip(), not mp, "both endpoints visible in SVG" if not mp else f"missing {', '.join(mp)} in visible SVG text (edit ledger.txt & rebuild)", ([f"#{h1[0]}"] if h1 else []) + ([f"#{h2[0]}"] if h2 else []), (h1[1] if h1 else []) + (h2[1] if h2 else []))

        if not is_ch:
            for m in _QTY_RE.finditer(creq):
                if any(a <= m.start() < b for a, b in spans) or _REF_PRE_RE.search(creq[max(0, m.start() - 16):m.start()]): continue
                ns, ur = m.group("n"), m.group("u").strip()
                if m.start() > 1 and creq[m.start() - 1] == "-" and creq[m.start() - 2].isdigit(): ns = ns.lstrip("-")
                dv = _parse_dec(ns)
                if dv is None: continue
                uc = _norm_unit(ur)
                ac = uc in ("h", "min") and abs(dv) <= Decimal("720") and bool(re.search(r"\([^)]*,\s*" + re.escape(ns), creq))
                hit = _match_qty(dv, uc, vis_d, ob, extra=(conds if ac else None))
                _rec(idx, req, "quantity", f"{ns} {ur}", hit is not None, f"visible in #{hit[0]}" if hit else f"missing value {ns} {ur} in visible SVG text (edit ledger.txt & rebuild)", [f"#{hit[0]}"] if hit else [], hit[1] if hit else [])

        if not nodes or is_ch: continue
        body = re.sub(r"^(?:Panel\s+[a-z]\s+schematic|Relay\s+mechanism\s+panel|Charge\s+carrier\s+transport|Clinical/hedged\s+relation|Direct/experimental\s+observation|Perturbation(?:-backed)?\s+(?:experimental\s+observation|findings))\s*:\s*", "", creq, flags=re.I).strip()
        hdr_hdg = bool(re.match(r"(?i)^(?:clinical/hedged|author-(?:hypothesized|proposed)/hedged|hedged\b)", creq))
        seen_r: set[tuple[str, str, str]] = set()

        def _chk_xfer(cargo: str, sp: str, dp: str, is_hdg: bool = False) -> None:
            k = ("x", _norm_cp_text(sp), _norm_cp_text(dp) + "|" + _norm_cp_text(cargo))
            if k in seen_r: return
            seen_r.add(k)
            fn_, fc_ = _resolve_entities(sp, nodes, groups); tn_, tc_ = _resolve_entities(dp, nodes, groups)
            if not (fn_ or fc_) or not (tn_ or tc_): return
            ct, _ = _entity_tokens(cargo)
            igen = (not ct) or all(t in _GEN_CARGO for t in ct)
            cn_ = set() if igen else _resolve_entities(cargo, nodes, groups)[0]
            p = None
            if not igen and cn_:
                st_ = (cn_ & fc_) or {x for x in cn_ if not fn_ or _find_svg_path(edges, fn_, {x}, mode="flow", max_hops=2)} or cn_
                en_ = tn_ | ({x for x in cn_ if x in tc_} - st_)
                p = _find_svg_path(edges, st_, en_, mode="flow", max_hops=3, require_hedged=is_hdg)
                if p and fn_ and not (st_ & fc_) and not (st_ & fn_) and _find_svg_path(edges, fn_, st_, mode="flow", max_hops=2) is None: p = None
            if p is None: p = _find_svg_path(edges, fn_ or fc_, tn_ or tc_, mode="flow", max_hops=3, cargo_toks=(None if igen else ct), require_hedged=is_hdg)
            if p is not None:
                _rec(idx, req, "transfer", f"{cargo or 'flow'}: {sp} => {dp}", True, "verified via " + " -> ".join(f"#{e['svg_id']}" for e in p), [f"#{e['svg_id']}" for e in p], [s for e in p for s in e.get("sources", [])]); return
            rev = _find_svg_path(edges, tn_ or tc_, cn_ if (not igen and cn_) else (fn_ or fc_), mode="any", max_hops=3)
            why = f"direction reversed for {cargo or 'flow'} ({sp} => {dp}; found reverse #{rev[0]['svg_id']})" if rev else (f"missing transferred entity '{cargo}' and directed edge {sp} => {dp}" if (not igen and not cn_) else f"missing directed transfer {cargo + ' ' if cargo and not igen else ''}from {sp} to {dp} in saved SVG (add edge to ledger.txt & rebuild)")
            _rec(idx, req, "transfer", f"{cargo or 'flow'}: {sp} => {dp}", False, why, [f"#{rev[0]['svg_id']}"] if rev else [], [])

        def _chk_bin(sp: str, vp: str, op_s: str, pol: str, is_hdg: bool = False) -> None:
            sn_, _ = _resolve_entities(sp, nodes, groups); on_, _ = _resolve_entities(op_s, nodes, groups)
            if not sn_ or not on_ or (sn_ & on_): return
            k = (pol, ",".join(sorted(sn_)), ",".join(sorted(on_)))
            if k in seen_r: return
            seen_r.add(k)
            ep = ("neg" if pol == "pos" else "pos") if (_LOF_RE.search(sp) and pol in ("pos", "neg") and all(not _LOF_RE.search(nodes[n]["text"]) for n in sn_)) else pol
            p = _find_svg_path(edges, sn_, on_, mode=ep, max_hops=3, require_hedged=is_hdg)
            if p is None and is_hdg and ep in ("pos", "neg"): p = _find_svg_path(edges, sn_, on_, mode="any", max_hops=3, require_hedged=True)
            if p is not None:
                _rec(idx, req, "relation", f"{sp[:24]} [{ep}] {op_s[:24]}", True, "verified via " + " -> ".join(f"#{e['svg_id']}" for e in p), [f"#{e['svg_id']}" for e in p], [s for e in p for s in e.get("sources", [])]); return
            wp = _find_svg_path(edges, sn_, on_, mode="any", max_hops=3)
            rp = None if wp else _find_svg_path(edges, on_, sn_, mode="any", max_hops=3)
            det = (f"edge {sp[:24]} -> {op_s[:24]} (#{wp[0]['svg_id']}) missing hedged/dashed encoding" if (wp and is_hdg and not any(e["op"] == "..>" or e.get("basis") == "hedged" for e in wp)) else (f"wrong polarity for '{sp[:24]} {vp} {op_s[:24]}' (expected {ep}, found {wp[0]['op']} in #{wp[0]['svg_id']})" if wp else (f"reversed direction for '{sp[:24]} {vp} {op_s[:24]}' (found reverse #{rp[0]['svg_id']})" if rp else f"missing relation '{sp[:26]} {vp} {op_s[:26]}' ({ep}) in saved SVG (add edge to ledger.txt & rebuild)")))
            _rec(idx, req, "relation", f"{sp[:24]} [{ep}] {op_s[:24]}", False, det, [f"#{e['svg_id']}" for e in (wp or rp or [])], [])

        def _p_cl(cl: str) -> tuple[set[str], set[str]]:
            cs = cl.strip(" .;,")
            if not cs: return set(), set()
            mx = _XFER_RE.search(cs)
            if mx:
                hs, cg = [h.strip() for h in re.split(r"(?i)\s+to\s+", mx.group("chain")) if h.strip()], mx.group("cargo").strip()
                chdg = hdr_hdg or bool(_HEDGE_RE.search(cs[:mx.start("chain")]))
                for a, b in zip(hs, hs[1:]): _chk_xfer(cg, a, b, chdg)
                return _resolve_entities(cg, nodes, groups)[0] or _resolve_entities(hs[0], nodes, groups)[0], _resolve_entities(hs[-1], nodes, groups)[0]
            mcx = _CN_XFER_RE.search(cs)
            if mcx:
                _chk_xfer(mcx.group("cargo"), mcx.group("src"), mcx.group("dst"), hdr_hdg or bool(_HEDGE_RE.search(cs)))
                return _resolve_entities(mcx.group("cargo"), nodes, groups)[0], _resolve_entities(mcx.group("dst"), nodes, groups)[0]
            mb = _FROM_TO_RE.search(cs)
            if mb:
                hs = [h.strip() for h in re.split(r"(?i)\s+to\s+", mb.group("chain")) if h.strip()]
                if not any(re.match(r"(?i)^(?:table|fig|figure|data/|loss|p\.)", h) for h in hs):
                    chdg = hdr_hdg or bool(_HEDGE_RE.search(cs[:mb.start("chain")]))
                    for a, b in zip(hs, hs[1:]): _chk_xfer((mb.group("cargo") or "").strip(), a, b, chdg)
                    return _resolve_entities(hs[0], nodes, groups)[0], _resolve_entities(hs[-1], nodes, groups)[0]
            cp = re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", lambda m: m.group(0) if len(m.group(0)) <= 14 and not _LOF_RE.search(m.group(0)) else " ", cs)).strip()
            mb2 = _BIN_RE.match(cp)
            if mb2:
                sb, vf, rst = mb2.group("s").strip(), mb2.group("v").strip(), mb2.group("o").strip()
                pre_hdg = hdr_hdg or bool(_HEDGE_RE.search(cp[:mb2.end("v")]))
                sps = _CONJ_V_RE.split(rst)
                for si, sp in enumerate(sps):
                    if si == 0: vp, os_, chdg = vf, sp.strip(), pre_hdg
                    else:
                        ms = _BIN_RE.match(f"{sb} {sp.strip()}")
                        if not ms: continue
                        vp, os_, chdg = ms.group("v").strip(), ms.group("o").strip(), hdr_hdg or bool(_HEDGE_RE.search(sp[:ms.end("v") - len(sb)]))
                    vl = vp.lower()
                    if " and " in vl and re.search(rf"(?i)^{_BND_V}", vl):
                        _chk_bin(sb, "binds", os_, "bind", chdg); _chk_bin(sb, vl.split(" and ", 1)[1], os_, "pos", chdg)
                    elif re.search(rf"(?i)^(?:{_NEG_V})", vl): _chk_bin(sb, vp, os_, "neg", chdg)
                    elif re.search(rf"(?i)^(?:{_BND_V})", vl): _chk_bin(sb, vp, os_, "bind", chdg)
                    else: _chk_bin(sb, vp, os_, "pos", chdg)
                sn_, _ = _resolve_entities(sb, nodes, groups); on_, _ = _resolve_entities(sps[-1], nodes, groups)
                return sn_ | on_, on_ | sn_
            mcn = _CN_BIN_RE.match(cp)
            if mcn:
                vp = mcn.group("v")
                _chk_bin(mcn.group("s"), vp, mcn.group("o"), "neg" if vp in "抑制阻遏阻断降低减少下调沉默降解削弱" else ("bind" if vp in ("结合", "捕获") else "pos"), hdr_hdg or bool(_HEDGE_RE.search(cp[:mcn.end("v")])))
            en_, _ = _resolve_entities(cs, nodes, groups)
            return en_, en_

        for semi in _split_top(body, r"\s*[;；]\s*"):
            segs = _split_top(semi, r"\s*(?:->|→|=>|⟶)\s*")
            if len(segs) >= 2:
                ios = [_p_cl(sg) for sg in segs]
                for (sa, (_, oa)), (sb, (ib, _)) in zip(zip(segs, ios), zip(segs[1:], ios[1:])):
                    if not oa or not ib or (oa & ib): continue
                    k = ("f", ",".join(sorted(oa)), ",".join(sorted(ib)))
                    if k in seen_r: continue
                    seen_r.add(k)
                    p = _find_svg_path(edges, oa, ib, mode="flow", max_hops=3)
                    if p is not None: _rec(idx, req, "chain", f"{sa[:24]} -> {sb[:24]}", True, "verified via " + " -> ".join(f"#{e['svg_id']}" for e in p), [f"#{e['svg_id']}" for e in p], [s for e in p for s in e.get("sources", [])])
                    else:
                        rev = _find_svg_path(edges, ib, oa, mode="any", max_hops=3)
                        _rec(idx, req, "chain", f"{sa[:24]} -> {sb[:24]}", False, f"reversed chain step '{sa[:24]} -> {sb[:24]}' (found reverse #{rev[0]['svg_id']})" if rev else f"missing chain step '{sa[:24]} -> {sb[:24]}' in saved SVG (add edge to ledger.txt & rebuild)", [f"#{rev[0]['svg_id']}"] if rev else [], [])
            else: _p_cl(semi)
    return rows, fails


def evaluate_completeness_checks(
    *, contract: CaseContract, ledger: Optional[Ledger], layout: Optional[FigureLayout],
    bound_panels: Optional[list[Any]] = None, patched_texts: Optional[list[str]] = None,
    edit_record: Optional[dict[str, Any]] = None, svg_edit_audit: Optional[dict[str, Any]] = None,
    before_after_exists: bool = False, exports_ran: bool = True, has_input_tables: bool = False,
    rendered_mark_count: Optional[int] = None, refined_summary: Optional[dict[str, Any]] = None,
    svg_path: Optional[Path] = None, claim_audit_out: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Evaluate strict CP1-CP6: structured SVG claim read-back, legend/units, panel letters, caption/scale, edits, data panels."""
    checks: list[dict[str, Any]] = []
    wo = contract.workorder or {}
    req_elems = [str(r) for r in (wo.get("required_elements") or []) if str(r).strip()]
    cm = _extract_claim_model(svg_path=svg_path, ledger=ledger, layout=layout, bound_panels=bound_panels, patched_texts=patched_texts, refined_summary=refined_summary)
    drawn_parts = [t for _, _, t in cm["vis_drawn"]] + [f"{nd['id']} {nd.get('aka', '')}" for nd in cm["nodes"].values()] + [gd["id"] for gd in cm["groups"].values()] + [f"{e.get('verb', '')} {e.get('cond', '')}" + (" hedged" if e.get("basis") == "hedged" else "") for e in cm["edges"]]
    prose_parts = [t for _, _, t in cm["vis_prose"]]
    if ledger is not None:
        drawn_parts.extend(f"{g.kind} {g.about} {g.note}" for g in ledger.gaps)
        for ds in ledger.data:
            drawn_parts.append(f"{ds.id} {ds.file} {ds.sheet} {ds.key} {ds.value} {ds.err} {ds.unit} {ds.legend}" + (" sd error bar" if ds.err else ""))
        for p in ledger.panels:
            ex = p.extra or {}
            drawn_parts.append(f"{p.title} {p.x} {p.y} {p.err} {p.unit} {ex.get('xlabel', '')} {ex.get('ylabel', '')}" + (" sd error bar" if p.err else ""))
    for bp in (bound_panels or []):
        tbl = getattr(bp, "table", None)
        if tbl:
            drawn_parts.extend(str(c) for c in (getattr(tbl, "columns", None) or []))
            drawn_parts.extend(str(v) for rw in (getattr(tbl, "rows", None) or [])[:30] if isinstance(rw, dict) for v in rw.values())
    if isinstance(edit_record, dict) and not cm["used_svg"]:
        drawn_parts.extend(f"{ed.get('target', '')} {ed.get('after', '')}" for ed in (edit_record.get("edits") or []) if isinstance(ed, dict))
    dn = _norm_cp_text(" ".join(drawn_parts)); dc = re.sub(r"[\s\-_/()]+", "", dn)
    fn_s = _norm_cp_text(" ".join(drawn_parts + prose_parts)); fc_s = re.sub(r"[\s\-_/()]+", "", fn_s)

    uncovered: list[str] = []; unmet_claims: list[dict[str, Any]] = []
    for idx, req in enumerate(req_elems):
        rl = req.lower()
        if any(k in rl for k in ("data-change propagation", "propagation verification", "updated value")):
            if not (isinstance(edit_record, dict) and ((edit_record.get("mode") == "data_cell_propagation_proof" and edit_record.get("verdict") == "pass") or (isinstance(edit_record.get("data_propagation"), dict) and edit_record["data_propagation"].get("verdict") == "pass"))):
                uncovered.append(f"W:/required_elements/{idx}: {req[:44]} [DT5 propagation not passed]")
            continue
        if ("color mapping" in rl or "colour mapping" in rl) and ("legend" in rl or "data-bound" in rl):
            if not ((bound_panels and all(getattr(bp, "color_map", None) for bp in bound_panels)) or (isinstance(refined_summary, dict) and refined_summary.get("has_legend") and refined_summary.get("rendered_marks", 0) > 0) or (cm["used_svg"] and cm["has_legend"] and (rendered_mark_count or 0) > 0)):
                uncovered.append(f"W:/required_elements/{idx}: {req[:44]} [no bound color map/legend]")
            continue
        up = any(k in rl for k in ("caption", "title", "scale", "not to scale", "legend", "图注", "图例", "比例"))
        hn, hc = (fn_s, fc_s) if up else (dn, dc)
        raw_a: list[str] = []
        for t0 in re.findall(r"[A-Za-z0-9αβγδμκ][A-Za-z0-9αβγδμκ/\-]*", _EXCL_RE.sub("", req)):
            if t0.count("/") >= 2 or ("/" in t0 and all(len(sp) >= 4 and sp.isalpha() for sp in t0.split("/") if sp)):
                raw_a.extend(sp for sp in t0.split("/") if sp)
            else: raw_a.append(t0)
        tech_t, sub_t, cjk_t = [], [], []
        for rt in raw_a:
            nt = _norm_cp_text(rt)
            if len(nt) < 2 or nt in _CP1_STOP: continue
            ist = bool(re.search(r"[A-Z]{2,}", rt) or (re.search(r"[A-Za-z]", rt) and re.search(r"\d", rt)) or ("/" in rt and len(rt) >= 3))
            if ist and nt not in tech_t: tech_t.append(nt)
            if (len(nt) >= 3 or ist) and not nt.isdigit() and nt not in sub_t: sub_t.append(nt)
        for seg in re.findall(r"[\u4e00-\u9fff]{2,}", req):
            for pp in re.split(r"(?:包含|包括|展示|显示|绘制|标注|说明|体现|以及|及其|或者|并且|其中|主要|关键|完整|通过|导致|引起|影响|对比|关系|路径|过程|机制|结构|步骤|要素|元素|与|和|及|的|对|在|中|为|到|从|向|将|被|用|按|以)", seg):
                pp = pp.strip()
                if len(pp) < 2: continue
                for tok_c in ([pp] if len(pp) <= 4 else [pp[bi:bi + 2] for bi in range(len(pp) - 1)]):
                    if tok_c not in cjk_t: cjk_t.append(tok_c)
        _ch = lambda ct: (ct in hn or ct in hc) or any((kz in ct or ct in kz) and any(en in hn or en.replace(" ", "") in hc for en in el) for kz, el in _CJK_EN_ALIASES.items())
        if not tech_t and not sub_t and not cjk_t: continue
        t_ok = (not tech_t) or (sum(1 for t in tech_t if _token_in_drawn(t, hn, hc)) >= max(1, (len(tech_t) + 1) // 2))
        s_ok = (not sub_t) or (sum(1 for t in sub_t if _token_in_drawn(t, hn, hc)) >= (1 if len(sub_t) <= 3 else max(2, int(len(sub_t) * 0.35))))
        c_ok = True if (tech_t or sub_t) else (sum(1 for t in cjk_t if _ch(t)) >= (1 if len(cjk_t) <= 4 else max(2, int(len(cjk_t) * 0.30))))
        if not (t_ok and s_ok and c_ok):
            mt = [t for t in (tech_t or sub_t) if not _token_in_drawn(t, hn, hc)][:4] or [t for t in cjk_t if not _ch(t)][:4]
            uncovered.append(f"W:/required_elements/{idx}: {req[:44]} [missing: {', '.join(mt)}]")
            unmet_claims.append({"source": f"W:/required_elements/{idx}", "quote": req[:100], "kind": "lexical", "detail": f"missing: {', '.join(mt)}", "svg_ids": []})

    crows, cfails = _audit_structured_claims(req_elems, cm) if req_elems else ([], [])
    for cf in cfails:
        uncovered.append(f"{cf['source']} [{cf['kind']}]: {cf['detail']}")
        unmet_claims.append({k: cf[k] for k in ("source", "quote", "kind", "detail", "svg_ids")})
    if claim_audit_out is not None and req_elems:
        try:
            claim_audit_out.parent.mkdir(parents=True, exist_ok=True)
            claim_audit_out.write_text(json.dumps({"svg_readback": cm["used_svg"], "total_requirements": len(req_elems), "total_claims": len(crows), "failed_claims": len(cfails), "claims": crows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception: pass
    n_rel = sum(1 for r in crows if r["kind"] in ("transfer", "relation", "chain"))
    n_num = sum(1 for r in crows if r["kind"] in ("num_shift", "quantity"))
    _rc = lambda cid, tgt, obs, vd, ts="default", met="completeness_audit", exp="": {"id": cid, "target": tgt, "target_source": ts, "method": met, "expected": exp, "observed": obs, "verdict": vd}
    cp1_obs = (f"all covered ({len(req_elems)}/{len(req_elems)}; rel={n_rel} num={n_num} svg={cm['used_svg']})" if req_elems else "all covered") if not uncovered else f"uncovered({len(uncovered)}): {'; '.join(uncovered[:3])}"
    cp1_chk = _rc("CP1", "work order requirements and structured claims verified on saved SVG or declared as gap", cp1_obs, "pass" if not uncovered else "fail", "workorder" if req_elems else "default", "svg_claim_completeness_audit" if cm["used_svg"] else "strict_drawn_requirement_coverage", f"{len(req_elems)}/{len(req_elems)} requirements + structured claims verified" if req_elems else "n/a")
    if unmet_claims: cp1_chk["unmet_claims"] = unmet_claims[:6]
    checks.append(cp1_chk)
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

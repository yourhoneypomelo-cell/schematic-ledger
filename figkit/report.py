"""Structured records, completeness/contract audits, 3-class exceptions, build history,
rework record, and <=150-line REPORT.md generator (AC11, AC12, DF7).

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

from collections import deque
from decimal import Decimal, InvalidOperation
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from xml.etree import ElementTree as ET

from .contract import CaseContract, compute_status, resolve_contract_file_targets
from .layout import FigureLayout
from .ledger import Ledger
from .svgin import extract_svg_element_text

_CP1_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "using", "show", "draw", "include",
    "panel", "figure", "values", "exact", "label", "labels", "must", "required", "edit", "update",
    "verify", "clearly", "keep", "preserve", "direct", "against", "source", "paper", "data", "table",
    "chart", "plot", "schematic", "diagram", "mechanism", "workflow", "structure", "layer", "layers",
    "legend", "grammar", "inside", "above", "below", "across", "between", "under", "over", "each",
    "both", "all", "only", "real", "true", "node", "nodes", "edge", "edges", "group", "groups",
    "arrow", "arrows", "bars", "error", "series", "items", "element", "elements", "mode", "file",
    "files", "path", "unit", "units",
}
_CJK_EN_ALIASES = {
    "细胞核": ("nucleus", "nuclear"), "细胞质": ("cytoplasm", "cytosol"), "线粒体": ("mitochondr",),
    "细胞膜": ("membrane",), "抑制": ("inhibit", "suppress", "repress", "decrease"),
    "激活": ("activat", "promot", "stimulat"), "磷酸化": ("phosphorylat",), "去甲基化": ("demethylat",),
    "转移": ("metastas", "transfer"), "图例": ("legend",), "图注": ("caption", "not to scale"),
    "误差": ("error", "err"), "比例": ("scale",), "未按比例": ("not to scale",), "催化": ("cataly",),
    "选择性": ("selectiv",), "含氧": ("oxygenate",), "柱状图": ("bar",), "折线图": ("line",),
    "流程": ("workflow",), "编辑": ("edit",), "基因": ("gene",), "蛋白": ("protein",),
    "激酶": ("kinase",), "药物": ("drug",), "吸收层": ("absorber",),
    "电子传输": ("electron transport", "etl"), "空穴传输": ("hole transport", "htl"), "钙钛矿": ("perovskite",),
}
_REL_STOP = _CP1_STOP | {
    "of", "to", "in", "on", "at", "by", "as", "an", "be", "is", "are", "was", "were", "or", "may",
    "can", "could", "might", "also", "then", "via", "not", "no", "non", "site", "sites", "surface",
    "interface", "intermediate", "intermediates", "relay", "effect", "effects", "pathway", "axis",
    "clinical", "hedged", "perturbation", "backed", "observation", "findings", "relation", "proposed",
    "hypothesized", "author", "charge", "carrier", "transport", "transfer", "transferred", "level",
    "levels", "activity", "expression", "production", "synthesis", "growth", "progression", "depletion",
    "knockout", "knockdown", "deletion", "loss", "inhibition", "deficiency", "regulation", "negative",
    "positive", "signaling", "signalling", "cascade", "change",
}
_MOD_TOKS = {"excess", "high", "low", "over", "overload", "abnormal", "mutant", "mutated", "hyper", "hypo"}
_GEN_CARGO = {"electron", "electrons", "e-", "hole", "holes", "h+", "proton", "protons", "charge", "carriers", "carrier", "ion", "ions", "energy", "signal", "flow", "电子", "空穴", "质子", "电荷", "能量", "信号"}
_EXCL_RE = re.compile(r"(?i)\b(?:do\s+not|never|avoid|without|must\s+not|not\s+(?:mix|swap|use|draw|show))\b[^.;]*")
_LOF_RE = re.compile(r"(?i)\b(?:depletion|knockout|knockdown|deletion|loss|silencing|ablation|deficiency|ko|kd|sh[a-z0-9]+|si[a-z0-9]+)\b|敲除|敲低|缺失")
_HEDGE_RE = re.compile(r"(?i)\b(?:may|might|could|possibly|potentially|putative|hypothesiz\w*|propos\w*|suggest\w*|hedged|likely|correlat\w*)\b|可能|或许|推测|假设|潜在")
_EDIT_VERB_RE = re.compile(r"(?i)\b(?:change|update|replace|edit|modify|revise|set|correct|rename|relabel)\b|修改|更新|替换|改为|变更为")
_CHART_REQ_RE = re.compile(r"(?i)\b(?:bar|line|scatter|box|violin|heat\s*map|hist\w*)\s*(?:chart|plot|panel|graph)?\b|\b(?:plot|chart|curve|spectrum|spectra|graph|vs\.?|versus)\b|data-bound|误差棒|柱状图|折线图|散点图|热图")
_TARGET_NEG_RE = re.compile(r"(?i)\b(?:reduced|decreased|inhibited|blocked|suppressed|lowered|attenuated|diminished|downregulated|arrest(?:ed)?|loss\s+of|depletion|inhibition|suppression|reduction|impair(?:ed|ment))\b|降低|减少|抑制|下调|阻断|减弱|缺失")
_LEAD_NEG_RE = re.compile(r"(?i)^(?P<v>inhibit|suppress|repress|block|prevent|reduce|decrease|downregulate|degrade|attenuate|abolish|diminish|lower|limit|abrogate|antagonize)(?:s|es|ed|ing)?\b\s+(?P<o>.+)|^(?P<cv>抑制|阻断|阻遏|降低|减少|下调|降解|削弱)\s*(?P<co>.+)")
_REF_PRE_RE = re.compile(r"(?i)(?:fig(?:ure)?|table|panel|step|stage|eq(?:uation)?|ref|page|p\.|s\d*)\s*$")

_NUM_RE = r"[+-−–]?\d+(?:\.\d+)?"
_UNIT_RE = r"(?:mA\s*(?:cm[-−]2|/cm2)|mW\s*(?:cm[-−]2|/cm2)|wt\s*[‰%]|mol\s*%|at\s*%|°\s*C|℃|meV|eV|kV|mV|V|mA|uA|μA|nA|A|nm|um|μm|mm|cm|mM|uM|μM|nM|pM|M|mg|ug|μg|ng|kg|g|ms|min|hrs?|h|s|K|%|‰)"
_QTY_RE = re.compile(rf"(?<![A-Za-z0-9_])(?P<n>{_NUM_RE})\s*(?P<u>{_UNIT_RE})(?![A-Za-z])")
_TR_PATS = (
    re.compile(rf"(?i)\bfrom\s+(?P<n1>{_NUM_RE})\s*(?P<u1>{_UNIT_RE})?(?:\s*\((?P<e1>[^()]{{1,36}})\)|\s+(?:for|of|in|on)\s+(?P<e1b>[A-Za-z0-9_\-−+/]+))?\s+(?:to|->|→)\s+(?P<n2>{_NUM_RE})\s*(?P<u2>{_UNIT_RE})?(?:\s*\((?P<e2>[^()]{{1,36}})\)|\s+(?:for|of|in|on)\s+(?P<e2b>[A-Za-z0-9_\-−+/]+))?"),
    re.compile(rf"(?i)(?:(?P<e1>[A-Za-z][A-Za-z0-9_\-−+/]*)\s+)?(?P<n1>{_NUM_RE})\s*(?P<u1>{_UNIT_RE})?\s*(?:->|→|⟶)\s*(?:(?P<e2>[A-Za-z][A-Za-z0-9_\-−+/]*)\s+)?(?P<n2>{_NUM_RE})\s*(?P<u2>{_UNIT_RE})?"),
    re.compile(rf"从\s*(?:(?P<e1>[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_\-+/]{{0,16}})\s+)?(?P<n1>{_NUM_RE})\s*(?P<u1>{_UNIT_RE})?\s*(?:降低|减少|升高|增加|提升|移动|变化|转变|偏移|调|移)?(?:到|至|为)\s*(?:(?P<e2>[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_\-+/]{{0,16}})\s+)?(?P<n2>{_NUM_RE})\s*(?P<u2>{_UNIT_RE})?"),
)

_POS_V = r"activates?|promotes?|stimulates?|induces?|drives?|triggers?|enhances?|increases?|raises?|elevates?|upregulates?|accelerates?|facilitates?|stabilizes?|recruits?|produces?|generates?|yields?|forms?|converts?\s+to|couples?\s+with"
_NEG_V = r"inhibits?|suppresses?|represses?|blocks?|prevents?|reduces?|decreases?|lowers?|downregulates?|degrades?|attenuates?|abolishes?|diminishes?|limits?|antagonizes?|negatively\s+regulates?|negative\s+regulation\s+of"
_PTM_V = r"phosphorylates?|dephosphorylates?|demethylates?|methylates?|acetylates?|deacetylates?|ubiquitinates?|deubiquitinates?|cleaves?"
_BND_V = r"binds?(?:\s+to)?|captures?|adsorbs?|interacts?\s+with|associates?\s+with|complexes?\s+with"
_ALL_V = rf"(?:{_BND_V})\s+and\s+(?:{_POS_V})|(?:{_PTM_V})(?:\s*/\s*(?:{_NEG_V}|{_POS_V}))?|(?:{_NEG_V})|(?:{_BND_V})|(?:{_POS_V})"
_BIN_RE = re.compile(rf"(?i)^(?P<s>[^,;]+?)\s+(?:(?:may|might|could|can|likely|potentially)\s+)?(?P<v>{_ALL_V})\s+(?P<o>.+)$")
_CONJ_V_RE = re.compile(rf"(?i)\s+(?:and|while|but)\s+(?=(?:(?:may|might|could|can)\s+)?(?:{_NEG_V}|{_BND_V}|{_PTM_V}|{_POS_V})\b)")
_CN_BIN_RE = re.compile(r"^(?P<s>[^，。；,;]+?)\s*(?:可能|或许)?(?P<v>激活|促进|诱导|驱动|增强|升高|增加|上调|磷酸化|去甲基化|抑制|阻遏|阻断|降低|减少|下调|沉默|降解|削弱|结合|捕获)\s*(?P<o>.+)$")
_XFER_RE = re.compile(r"(?i)(?P<cargo>[^,;:()]{1,42}?)\s+(?:is\s+|are\s+)?(?:transferred|migrates?|shuttles?|diffuses?|translocates?|spills?\s+over|flows?|moves?|transports?|transported)\s+from\s+(?P<chain>[^,;()]+?(?:\s+to\s+[^,;()]+?)+)(?=\s*(?:[,;().]|$|->|→|=>))")
_FROM_TO_RE = re.compile(r"(?i)(?P<cargo>[^,;:()]{0,36}?)\s*\bfrom\s+(?P<chain>[A-Za-z0-9_\-−+/*αβγδμκ]+(?:\s+[A-Za-z0-9_\-−+/*αβγδμκ]+){0,2}(?:\s+to\s+[A-Za-z0-9_\-−+/*αβγδμκ]+(?:\s+[A-Za-z0-9_\-−+/*αβγδμκ]+){0,2})+)")
_CN_XFER_RE = re.compile(r"(?P<cargo>[^，。；,;：:()]{1,24}?)\s*从\s*(?P<src>[^，。；,;到至向]+?)\s*(?:转移|迁移|传输|传递|扩散|溢流|流向|移动)(?:到|至|向)?\s*(?P<dst>[^，。；,;()]+)")
_BIND_V_RE = re.compile(rf"(?i)\b(?:{_BND_V}|adsorption|binding|complexation|interaction|association|chelation)\b|结合|捕获")
_PRE_NEG_RE = re.compile(r"(?i)\b(?:fail(?:s|ed)?\s+to|unable\s+to|can(?:not|\s+not|'t)|(?:do|does|did|may|might|will|would|could)(?:\s+not|n't)|never)(?:\s+[a-z]+ly)?\s*$|(?:无法|不能|未能|不再|并未|不)\s*$")
_UNIT_SCALES = {
    "nm": ("m", Decimal("1e-9")), "um": ("m", Decimal("1e-6")), "mm": ("m", Decimal("1e-3")), "cm": ("m", Decimal("1e-2")), "m": ("m", Decimal("1")),
    "pm": ("M", Decimal("1e-12")), "nm_c": ("M", Decimal("1e-9")), "um_c": ("M", Decimal("1e-6")), "mm_c": ("M", Decimal("1e-3")), "M": ("M", Decimal("1")),
    "na": ("A", Decimal("1e-9")), "ua": ("A", Decimal("1e-6")), "ma": ("A", Decimal("1e-3")), "a": ("A", Decimal("1")),
    "mv": ("V", Decimal("1e-3")), "v": ("V", Decimal("1")), "kv": ("V", Decimal("1e3")), "mev": ("eV", Decimal("1e-3")), "ev": ("eV", Decimal("1")),
    "ms": ("s", Decimal("1e-3")), "s": ("s", Decimal("1")), "min": ("s", Decimal("60")), "h": ("s", Decimal("3600")), "hr": ("s", Decimal("3600")), "hrs": ("s", Decimal("3600")),
    "ng": ("g", Decimal("1e-9")), "ug": ("g", Decimal("1e-6")), "mg": ("g", Decimal("1e-3")), "g": ("g", Decimal("1")), "kg": ("g", Decimal("1e3")),
    "macm-2": ("mAcm-2", Decimal("1")), "mwcm-2": ("mWcm-2", Decimal("1")), "%": ("%", Decimal("1")), "wt%": ("wt%", Decimal("1")),
    "wt‰": ("wt‰", Decimal("1")), "‰": ("‰", Decimal("1")), "mol%": ("mol%", Decimal("1")), "at%": ("at%", Decimal("1")), "degc": ("degC", Decimal("1")), "k": ("K", Decimal("1")),
}


def _norm_cp_text(s: str) -> str:
    t = s.lower()
    for a, b in (("α", "a"), ("β", "b"), ("γ", "g"), ("δ", "d"), ("μ", "u"), ("κ", "k"), ("−", "-"), ("–", "-"), ("—", "-"), ("℃", "°c"), ("→", "->"), ("⟶", "->"), ("⇒", "->"), ("=>", "->"), ("↔", "<->"), ("⇄", "<->"), ("⇌", "<->")):
        t = t.replace(a, b)
    return t


def _norm_unit(u: str) -> str:
    s = (u or "").strip().replace("μ", "u").replace("−", "-").replace("–", "-").replace("℃", "°C")
    if not s: return ""
    if s in ("M", "mM", "uM", "nM", "pM"): return {"M": "M", "mM": "mm_c", "uM": "um_c", "nM": "nm_c", "pM": "pm"}[s]
    sl = re.sub(r"\s+", "", s).lower()
    return "degc" if sl in ("°c", "c") else ("macm-2" if sl in ("macm-2", "ma/cm2") else ("mwcm-2" if sl in ("mwcm-2", "mw/cm2") else sl))


def _parse_dec(s: str) -> Optional[Decimal]:
    try: return Decimal((s or "").strip().replace("−", "-").replace("–", "-"))
    except (InvalidOperation, ValueError): return None


def _to_base(val: Decimal, uk: str) -> tuple[str, Decimal]:
    return (_UNIT_SCALES[uk][0], val * _UNIT_SCALES[uk][1]) if uk in _UNIT_SCALES else (uk, val)


def _token_in_drawn(tok: str, dn: str, dc: str) -> bool:
    if tok in dn: return True
    ct = re.sub(r"[\s\-_/]+", "", tok)
    if len(ct) >= 3 and ct in dc: return True
    m = re.match(r"^([a-z]{3,})\d*[a-z]?$", ct)
    return bool(m and len(m.group(1)) >= 4 and m.group(1) in dc)


def _tok_hit(tk: str, hn: str, hc: str) -> bool:
    if not tk: return False
    if re.search(r"[\u4e00-\u9fff]", tk): return tk in hn or tk in hc
    if len(tk) <= 2: return bool(re.search(rf"(?<![a-z0-9]){re.escape(tk)}(?![a-z0-9])", hn))
    if tk in hn: return True
    ct = re.sub(r"[\s\-_/*()]+", "", tk)
    if len(ct) >= 3 and ct in hc: return True
    if tk.startswith("p-") and len(tk) >= 4 and _tok_hit(tk[2:], hn, hc): return True
    m = re.match(r"^([a-z]{3,})\d*[a-z]?$", ct)
    return bool(m and len(m.group(1)) >= 4 and m.group(1) in hc)


def _entity_tokens(phrase: str) -> tuple[list[str], bool]:
    toks: list[str] = []
    for t in re.findall(r"[a-z0-9][a-z0-9\-+/*]*\*?|\*[a-z0-9]+|[\u4e00-\u9fff]{2,}", _norm_cp_text(phrase or "")):
        t = t.strip("-/+")
        if t and t not in _REL_STOP and not (t.isdigit() and len(t) <= 3) and (len(t) >= 2 or re.search(r"[\u4e00-\u9fff]", t)) and t not in toks:
            toks.append(t)
    return toks[:6], any(m in toks for m in _MOD_TOKS)


def _split_top(text: str, sep_re: str) -> list[str]:
    out, depth, buf, i, n, rx = [], 0, [], 0, len(text), re.compile(sep_re)
    while i < n:
        ch = text[i]
        if ch in "([（": depth += 1; buf.append(ch); i += 1
        elif ch in ")]）": depth = max(0, depth - 1); buf.append(ch); i += 1
        elif depth == 0:
            m = rx.match(text, i)
            if m:
                s = "".join(buf).strip()
                if s: out.append(s)
                buf, i = [], m.end(); continue
            buf.append(ch); i += 1
        else: buf.append(ch); i += 1
    if "".join(buf).strip(): out.append("".join(buf).strip())
    return out


def _css_prop(el: ET.Element, name: str) -> str:
    val = el.attrib.get(name, "")
    for decl in el.attrib.get("style", "").split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            if k.strip().lower() == name: val = v.strip()
    return val.strip().lower()


def _is_hidden(el: ET.Element, pm: dict[ET.Element, ET.Element]) -> bool:
    cur, first = el, True
    while cur is not None:
        if cur.tag.split("}")[-1].lower() in ("defs", "style", "metadata", "title", "desc"): return True
        if _css_prop(cur, "display") == "none" or _css_prop(cur, "visibility") in ("hidden", "collapse"): return True
        op = _css_prop(cur, "opacity")
        if op:
            try:
                if float(op) <= 0.0: return True
            except ValueError: pass
        if first:
            mfs = re.match(r"([0-9.]+)", _css_prop(cur, "font-size"))
            if mfs and float(mfs.group(1)) <= 0.0: return True
            if _css_prop(cur, "fill") in ("none", "transparent") and _css_prop(cur, "stroke") in ("", "none", "transparent"): return True
            first = False
        cur = pm.get(cur)
    return False


def _extract_claim_model(*, svg_path: Optional[Path], ledger: Optional[Ledger], layout: Optional[FigureLayout], bound_panels: Optional[list[Any]] = None, patched_texts: Optional[list[str]] = None) -> dict[str, Any]:
    nodes, groups, edges, vis_d, vis_p, tbl_t, used_svg, has_leg = {}, {}, [], [], [], [], False, False
    lg_n = {n.id: n for n in ledger.nodes} if ledger else {}
    lg_e = {e.id: e for e in ledger.edges} if ledger else {}
    if svg_path is not None and svg_path.is_file():
        try:
            root = ET.parse(svg_path).getroot()
            pm = {ch: pr for pr in root.iter() for ch in pr}
            used_svg = True
            _tg = lambda e: e.tag.split("}")[-1].lower()
            _tx = lambda e: " ".join(extract_svg_element_text(t) for t in e.iter() if _tg(t) == "text" and not _is_hidden(t, pm)).strip()
            for el in root.iter():
                tag, eid, dk = _tg(el), el.attrib.get("id", ""), el.attrib.get("data-kind", "")
                if eid == "legend-grammar" or eid.startswith("legend-panel-") or dk == "legend" or "data-legend" in el.attrib.get("class", ""): has_leg = True
                if tag == "g" and not _is_hidden(el, pm):
                    srcs = [s for s in (el.attrib.get("data-sources") or "").split(",") if s]
                    if dk == "group" or eid.startswith("group-"):
                        gid = eid[6:] if eid.startswith("group-") else eid
                        groups[gid] = {"id": gid, "svg_id": eid, "text": _tx(el), "sources": srcs, "members": []}
                    elif dk == "node" or eid.startswith("node-"):
                        nid = eid[5:] if eid.startswith("node-") else eid
                        ln = lg_n.get(nid)
                        nodes[nid] = {"id": nid, "svg_id": eid, "group": el.attrib.get("data-group", "") or (ln.group if ln else ""), "text": _tx(el), "aka": (ln.aka if ln else ""), "sources": srcs or (list(ln.sources) if ln else [])}
                    elif dk == "edge" or eid.startswith("rel-"):
                        rid = eid[4:] if eid.startswith("rel-") else eid
                        le = lg_e.get(rid)
                        op = el.attrib.get("data-op", "") or (le.op if le else "")
                        dashed = any(ch.attrib.get("stroke-dasharray") or "stroke-dasharray" in ch.attrib.get("style", "") for ch in el.iter())
                        edges.append({"id": rid, "svg_id": eid, "src": el.attrib.get("data-from", "") or (le.src if le else ""), "dst": el.attrib.get("data-to", "") or (le.dst if le else ""), "op": op, "basis": "hedged" if (dashed or op == "..>" or (le and le.basis == "hedged")) else (le.basis if le else "direct"), "verb": f"{_tx(el)} {le.verb if le else ''}".strip(), "cond": (le.cond if le else ""), "sources": srcs or (list(le.sources) if le else [])})
            for nid, nd in nodes.items():
                if nd["group"] in groups: groups[nd["group"]]["members"].append(nid)
            for tel in root.iter():
                if _tg(tel) != "text" or _is_hidden(tel, pm): continue
                tx = re.sub(r"\s+", " ", extract_svg_element_text(tel)).strip()
                if not tx: continue
                tid, tcls, oid, osrcs, cur = tel.attrib.get("id", ""), tel.attrib.get("class", ""), tel.attrib.get("id", "") or "svg", [], tel
                while cur is not None:
                    cid = cur.attrib.get("id", "")
                    if cid.startswith(("node-", "group-", "rel-", "panel-")):
                        oid, osrcs = cid, [s for s in (cur.attrib.get("data-sources") or "").split(",") if s]; break
                    cur = pm.get(cur)
                (vis_p if ("caption" in tid.lower() or "caption" in tcls.lower()) else vis_d).append((oid, osrcs, tx))
        except Exception: used_svg = False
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
        vis_d.extend(("patched", [], str(t)) for t in (patched_texts or []))
    for bp in (bound_panels or []):
        tbl = getattr(bp, "table", None)
        if tbl is not None:
            us = getattr(getattr(bp, "data_spec", None), "unit", "") or getattr(getattr(getattr(bp, "panel", None), "spec", None), "unit", "")
            for rw in (getattr(tbl, "rows", None) or [])[:30]:
                if isinstance(rw, dict): tbl_t.append(("panel", [], " ".join(str(v) for v in rw.values()) + (f" {us}" if us else "")))
    gtxt = _norm_cp_text(" ".join(f"{g.about} {g.note}" for g in (ledger.gaps if ledger else []) if g.kind in ("missing", "unreadable", "absent")))
    return {"used_svg": used_svg, "has_ledger": ledger is not None, "has_legend": has_leg, "nodes": nodes, "groups": groups, "edges": edges, "vis_drawn": vis_d, "vis_prose": vis_p, "table_texts": tbl_t, "gap_text": gtxt, "cond_texts": [(e["svg_id"], e["sources"], e["cond"]) for e in edges if e.get("cond")]}


def _resolve_entities(phrase: str, nodes: dict[str, dict[str, Any]], groups: dict[str, dict[str, Any]]) -> tuple[set[str], set[str]]:
    toks, has_mod = _entity_tokens(phrase)
    if not toks: return set(), set()
    sn: list[tuple[float, str]] = []
    for nid, nd in nodes.items():
        raw = nd["text"] or ""
        hn = _norm_cp_text(raw.split("(", 1)[0]); hc = re.sub(r"[\s\-_/*()]+", "", hn)
        fn = _norm_cp_text(f"{raw} {nd.get('aka', '')} {nid.replace('_', ' ')}"); fc = re.sub(r"[\s\-_/*()]+", "", fn)
        hits, hb = 0, 0.0
        for tk in toks:
            if _tok_hit(tk, fn, fc): hits += 1; hb += (1.0 if _tok_hit(tk, hn, hc) else 0.35) + (0.3 if ("*" in tk and tk in fn) else 0.0)
        if hits == 0 or (len(toks) >= 2 and hits < max(1, (len(toks) + 1) // 2) and hb < 1.2): continue
        ntoks = [x for x in re.findall(r"[a-z0-9]+", hn) if x not in _REL_STOP]
        sn.append(((hits / len(toks)) * 3.0 + hb + hits / max(1, len(ntoks) + 1) + (-1.5 if (not has_mod and any(_tok_hit(m, hn, hc) for m in _MOD_TOKS)) else 0.0), nid))
    mx = max((s for s, _ in sn), default=0.0)
    direct = {nid for s, nid in sn if s >= mx - 0.55} if mx > 0.5 else set()
    sg: list[tuple[float, str]] = []
    for gid, gd in groups.items():
        rg = gd["text"] or ""
        hn = _norm_cp_text(rg.split("(", 1)[0]); hc = re.sub(r"[\s\-_/*()]+", "", hn)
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


def _find_svg_path(edges: list[dict[str, Any]], srcs: set[str], dsts: set[str], *, mode: str, max_hops: int = 8, cargo_toks: Optional[list[str]] = None, require_hedged: bool = False) -> Optional[list[dict[str, Any]]]:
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


def _has_unit(txt: str, uk: str) -> bool:
    if not uk: return True
    tl = (txt or "").replace("μ", "u").replace("−", "-").replace("–", "-").replace("℃", "°C")
    if any(_norm_unit(m.group("u")) == uk for m in _QTY_RE.finditer(tl)): return True
    if uk == "degc": return bool(re.search(r"°\s*C\b|(?<=\d)\s*C\b", tl))
    if uk == "macm-2": return bool(re.search(r"(?i)mA\s*(?:cm-2|/cm2)", tl))
    if uk == "%": return "%" in tl
    if uk in ("ev", "mev", "nm", "um", "mm", "cm", "kv", "mv", "ma", "ua", "na", "mg", "ug", "ng", "kg", "min", "ms", "hr", "hrs"):
        return bool(re.search(rf"(?i)(?<![A-Za-z]){re.escape(uk)}(?![A-Za-z])", tl))
    return bool(re.search(rf"(?<![A-Za-z]){re.escape(uk.replace('_c', '').upper() if uk.endswith('_c') else uk)}(?![A-Za-z])", tl))


def _match_qty(val: Decimal, uk: str, primary: list[tuple[str, list[str], str]], ob: dict[str, str], *, extra: Optional[list[tuple[str, list[str], str]]] = None, allow_round: bool = False) -> Optional[tuple[str, list[str]]]:
    want_fam, want_base = _to_base(val, uk)
    for pool in (primary, extra or ()):
        for oid, srcs, txt in pool:
            for m in _QTY_RE.finditer(txt):
                ns = m.group("n").lstrip("-−–") if (m.start() >= 1 and re.search(r"\d\s*[-−–]$", txt[max(0, m.start() - 4):m.start() + 1])) else m.group("n")
                dv = _parse_dec(ns)
                if dv is None: continue
                fu = _norm_unit(m.group("u"))
                ffam, fbase = _to_base(dv, fu)
                if not uk or ffam == want_fam:
                    if fbase == want_base: return oid, srcs
                    if allow_round and "." in ns and fu == uk and abs(dv - val) <= Decimal("0.5") * (Decimal(10) ** (-len(ns.split(".", 1)[1]))): return oid, srcs
            if _has_unit(txt, uk) or _has_unit(ob.get(oid, ""), uk):
                for mn in re.finditer(r"(?<![A-Za-z0-9_.])([+-−–]?\d+(?:\.\d+)?)", txt or ""):
                    ns2 = mn.group(1).lstrip("-−–") if (mn.start() >= 1 and re.search(r"\d\s*[-−–]$", (txt or "")[max(0, mn.start() - 4):mn.start() + 1])) else mn.group(1)
                    mu2 = re.match(rf"\s*(?P<u>{_UNIT_RE})(?![A-Za-z])", (txt or "")[mn.end():])
                    if mu2 and uk and _norm_unit(mu2.group("u")) != uk: continue
                    dv = _parse_dec(ns2)
                    if dv is None: continue
                    if dv == val: return oid, srcs
                    if allow_round and "." in ns2 and abs(dv - val) <= Decimal("0.5") * (Decimal(10) ** (-len(ns2.split(".", 1)[1]))): return oid, srcs
    return None


def _ent_vis_ok(ent: str, other: str, vn: str, vc: str) -> bool:
    et, ot = _norm_cp_text((ent or "").strip(" :;,()[]")), _norm_cp_text((other or "").strip(" :;,()[]"))
    if not et or len(et) < 2 or et in _REL_STOP or et.isdigit(): return True
    return _tok_hit(et, vn, vc) if (et == ot or et not in ot) else bool(re.search(rf"(?<![a-z0-9]){re.escape(et)}(?![a-z0-9\-/])", vn))


def _audit_structured_claims(req_elems: list[str], model: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nodes, groups, edges = model["nodes"], model["groups"], model["edges"]
    vis_d, vis_p, conds, tbls, gtxt, has_lg = model["vis_drawn"], model["vis_prose"], model["cond_texts"], model["table_texts"], model["gap_text"], bool(model.get("has_ledger", True))
    fix_hint = "edit work/ledger.txt & fig.py build" if has_lg else "edit work/patch.txt & fig.py patch"
    ob: dict[str, str] = {}
    for oid, _, tx in vis_d: ob[oid] = (ob.get(oid, "") + " " + tx).strip()
    vn = _norm_cp_text(" ".join(t for _, _, t in vis_d)); vc = re.sub(r"[\s\-_/*()]+", "", vn)
    rows, fails = [], []

    def _rec(idx: int, req: str, kind: str, clm: str, ok: bool, det: str, sids: list[str], srcs: list[str], *, warn_only: bool = False) -> None:
        r = {"source": f"W:/required_elements/{idx}", "quote": req[:120], "kind": kind, "claim": clm[:96], "verdict": "pass" if ok else ("warn" if warn_only else "fail"), "detail": det[:150], "svg_ids": sorted(dict.fromkeys(sids))[:6], "evidence_sources": sorted(dict.fromkeys(srcs))[:6]}
        rows.append(r)
        if not ok and not warn_only: fails.append(r)

    for idx, req in enumerate(req_elems):
        rl = req.lower()
        if any(k in rl for k in ("data-change propagation", "propagation verification", "updated value", "in a copy", "locked-layout v2 edit", "caption", "scale note", "not to scale", "图注", "比例")): continue
        if ("color mapping" in rl or "colour mapping" in rl) and ("legend" in rl or "data-bound" in rl): continue
        creq = _EXCL_RE.sub("", req).strip()
        is_ch, is_edit = bool(_CHART_REQ_RE.search(rl)), (not has_lg) or bool(_EDIT_VERB_RE.search(creq))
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
                if d1 is None or d2 is None or (not u2r and not ("." in gd["n1"] and "." in gd["n2"])): continue
                spans.append((m.start(), m.end()))
                e1, e2 = (gd.get("e1") or gd.get("e1b") or "").strip(), (gd.get("e2") or gd.get("e2b") or "").strip()
                ex_tr = None if (is_edit or e1 or e2) else (conds + vis_p + tbls)
                h2 = _match_qty(d2, _norm_unit(u2r), vis_d, ob, extra=ex_tr, allow_round=(not is_edit))
                if is_edit:
                    if not is_ch:
                        _rec(idx, req, "num_shift", m.group(0).strip(), h2 is not None, f"updated value visible in #{h2[0]}" if h2 else f"missing updated {gd['n2']} {u2r} in visible SVG ({fix_hint})".strip(), [f"#{h2[0]}"] if h2 else [], h2[1] if h2 else [])
                    continue
                h1 = _match_qty(d1, _norm_unit(u1r), vis_d, ob, extra=ex_tr, allow_round=True)
                mp = ([f"start {gd['n1']} {u1r}".strip()] if not h1 else []) + ([f"end {gd['n2']} {u2r}".strip()] if not h2 else []) + ([f"start entity '{e1}'"] if not _ent_vis_ok(e1, e2, vn, vc) else []) + ([f"end entity '{e2}'"] if not _ent_vis_ok(e2, e1, vn, vc) else [])
                _rec(idx, req, "num_shift", m.group(0).strip(), not mp, "both endpoints visible in SVG" if not mp else f"missing {', '.join(mp)} in visible SVG text ({fix_hint})", ([f"#{h1[0]}"] if h1 else []) + ([f"#{h2[0]}"] if h2 else []), (h1[1] if h1 else []) + (h2[1] if h2 else []))

        if not is_ch and not is_edit:
            extra_q = conds + vis_p + tbls
            for m in _QTY_RE.finditer(creq):
                if any(a <= m.start() < b for a, b in spans) or _REF_PRE_RE.search(creq[max(0, m.start() - 16):m.start()]): continue
                if m.start() >= 1 and re.search(r"\d\s*[-−–]$", creq[max(0, m.start() - 4):m.start() + 1]): continue
                ns = m.group("n")
                ur, dv = m.group("u").strip(), _parse_dec(ns)
                if dv is None: continue
                uk_q = _norm_unit(ur)
                ctx_q = creq[max(0, m.start() - 24):min(len(creq), m.end() + 24)].lower()
                if uk_q in ("mm", "cm") or (uk_q == "%" and re.search(r"vector|svg|transparen|opacit|ci\b|confiden|width|height|scale|editable", ctx_q)): continue
                hit = _match_qty(dv, uk_q, vis_d, ob, extra=extra_q, allow_round=True)
                _rec(idx, req, "quantity", f"{ns} {ur}", hit is not None, f"visible in #{hit[0]}" if hit else f"prose quantity {ns} {ur} not found in visible SVG/cond/caption ({fix_hint})", [f"#{hit[0]}"] if hit else [], hit[1] if hit else [], warn_only=True)

        if not nodes or is_ch: continue
        body = re.sub(r"^(?:Panel\s+[a-z]\s+schematic|Relay\s+mechanism\s+panel|Charge\s+carrier\s+transport|Clinical/hedged\s+relation|Direct/experimental\s+observation|Perturbation(?:-backed)?\s+(?:experimental\s+observation|findings))\s*:\s*", "", creq, flags=re.I).strip()
        hdr_hdg = bool(re.match(r"(?i)^(?:clinical/hedged|author-(?:hypothesized|proposed)/hedged|hedged\b)", creq))
        seen_r: set[tuple[str, str, str]] = set()

        def _chk_xfer(cargo: str, sp: str, dp: str, is_hdg: bool = False, allow_neg: bool = False) -> None:
            fn_, fc_ = _resolve_entities(sp, nodes, groups); tn_, tc_ = _resolve_entities(dp, nodes, groups)
            f_all, t_all = fn_ or fc_, tn_ or tc_
            if not f_all or not t_all or (f_all & t_all): return
            k = ("x", _norm_cp_text(sp), _norm_cp_text(dp) + "|" + _norm_cp_text(cargo))
            if k in seen_r: return
            seen_r.add(k)
            ct, _ = _entity_tokens(cargo)
            igen = (not ct) or all(t in _GEN_CARGO for t in ct)
            xm = "any" if (allow_neg and igen) else "flow"
            cn_ = set() if igen else _resolve_entities(cargo, nodes, groups)[0]
            p = None
            if not igen and cn_:
                st_ = (cn_ & fc_) or {x for x in cn_ if not fn_ or _find_svg_path(edges, fn_, {x}, mode="flow", max_hops=4)} or cn_
                en_ = tn_ | ({x for x in cn_ if x in tc_} - st_)
                p = _find_svg_path(edges, st_, en_, mode="flow", max_hops=8, require_hedged=is_hdg)
                if p and fn_ and not (st_ & fc_) and not (st_ & fn_) and _find_svg_path(edges, fn_, st_, mode="flow", max_hops=4) is None: p = None
            if p is None: p = _find_svg_path(edges, f_all, t_all, mode=xm, max_hops=8, cargo_toks=(None if igen else ct), require_hedged=is_hdg)
            if p is not None:
                _rec(idx, req, "transfer", f"{cargo or 'flow'}: {sp} => {dp}", True, "verified via " + " -> ".join(f"#{e['svg_id']}" for e in p), [f"#{e['svg_id']}" for e in p], [s for e in p for s in e.get("sources", [])]); return
            rev = _find_svg_path(edges, t_all, cn_ if (not igen and cn_) else f_all, mode="any", max_hops=8)
            why = f"direction reversed for {cargo or 'flow'} ({sp} => {dp}; found reverse #{rev[0]['svg_id']})" if rev else (f"missing transferred entity '{cargo}' and directed edge {sp} => {dp}" if (not igen and not cn_) else f"missing directed transfer {cargo + ' ' if cargo and not igen else ''}from {sp} to {dp} in saved SVG ({fix_hint})")
            _rec(idx, req, "transfer", f"{cargo or 'flow'}: {sp} => {dp}", False, why, [f"#{rev[0]['svg_id']}"] if rev else [], [])

        def _chk_bin(sp: str, vp: str, op_s: str, pol: str, is_hdg: bool = False) -> None:
            sn_, sc_ = _resolve_entities(sp, nodes, groups); on_, oc_ = _resolve_entities(op_s, nodes, groups)
            s_all, o_all = sn_ or sc_, on_ or oc_
            if not s_all or not o_all or (s_all & o_all): return
            k = (pol, ",".join(sorted(s_all)), ",".join(sorted(o_all)))
            if k in seen_r: return
            seen_r.add(k)
            ep = ("neg" if pol == "pos" else "pos") if (_LOF_RE.search(sp) and pol in ("pos", "neg") and all(not _LOF_RE.search(nodes[n]["text"]) for n in s_all)) else pol
            p = _find_svg_path(edges, s_all, o_all, mode=ep, max_hops=8, require_hedged=is_hdg)
            if p is None and ep == "neg":
                p_eq = _find_svg_path(edges, s_all, o_all, mode="pos", max_hops=8, require_hedged=is_hdg)
                if p_eq is not None and _TARGET_NEG_RE.search(nodes.get(p_eq[-1]["dst"], {}).get("text", "")): p = p_eq
            if p is None and is_hdg and ep in ("pos", "neg"): p = _find_svg_path(edges, s_all, o_all, mode="any", max_hops=8, require_hedged=True)
            if p is not None:
                _rec(idx, req, "relation", f"{sp[:24]} [{ep}] {op_s[:24]}", True, "verified via " + " -> ".join(f"#{e['svg_id']}" for e in p), [f"#{e['svg_id']}" for e in p], [s for e in p for s in e.get("sources", [])]); return
            wp = _find_svg_path(edges, s_all, o_all, mode="any", max_hops=8)
            rp = None if wp else _find_svg_path(edges, o_all, s_all, mode="any", max_hops=8)
            det = (f"edge {sp[:24]} -> {op_s[:24]} (#{wp[0]['svg_id']}) missing hedged/dashed encoding" if (wp and is_hdg and not any(e["op"] == "..>" or e.get("basis") == "hedged" for e in wp)) else (f"wrong polarity for '{sp[:24]} {vp} {op_s[:24]}' (expected {ep}, found {wp[0]['op']} in #{wp[0]['svg_id']})" if wp else (f"reversed direction for '{sp[:24]} {vp} {op_s[:24]}' (found reverse #{rp[0]['svg_id']})" if rp else f"missing relation '{sp[:26]} {vp} {op_s[:26]}' ({ep}) in saved SVG ({fix_hint})")))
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
                    cg_ft = (mb.group("cargo") or "").strip()
                    is_tx = bool(re.search(r"(?i)\b(?:transfer|diffusion|transport|migration|flux|spillover|shuttle|flow|influx|efflux|injection|conduction)\b", cg_ft))
                    if cg_ft and not (_resolve_entities(cg_ft, nodes, groups)[0] or re.search(r"(?<=[A-Za-z0-9])[*+−-](?![A-Za-z0-9])|(?<!-)\b(?:[A-Z][a-z]?){1,2}\d+(?:[A-Z][a-z]?\d*)*(?![A-Za-z-])", cg_ft)):
                        cg_ft = ""
                    for a, b in zip(hs, hs[1:]): _chk_xfer(cg_ft, a, b, chdg, allow_neg=(not is_tx))
                    return _resolve_entities(hs[0], nodes, groups)[0], _resolve_entities(hs[-1], nodes, groups)[0]
            cp = re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", lambda m: m.group(0) if len(m.group(0)) <= 14 and not _LOF_RE.search(m.group(0)) else " ", cs)).strip()
            mb2 = _BIN_RE.match(cp)
            if mb2:
                sb, vf, rst = mb2.group("s").strip(), mb2.group("v").strip(), mb2.group("o").strip()
                if _PRE_NEG_RE.search(sb):
                    en_, ec_ = _resolve_entities(cs, nodes, groups); ea = en_ or ec_
                    return ea, ea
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
                    elif re.search(rf"(?i)(?:^|/\s*)(?:{_NEG_V})", vl): _chk_bin(sb, vp, os_, "neg", chdg)
                    elif re.search(rf"(?i)^(?:{_PTM_V})", vl): _chk_bin(sb, vp, os_, "any", chdg)
                    elif re.search(rf"(?i)^(?:{_BND_V})", vl): _chk_bin(sb, vp, os_, "bind", chdg)
                    else: _chk_bin(sb, vp, os_, "pos", chdg)
                sn_, _ = _resolve_entities(sb, nodes, groups); on_, _ = _resolve_entities(sps[-1], nodes, groups)
                return sn_ | on_, on_ | sn_
            mcn = _CN_BIN_RE.match(cp)
            if mcn and not _PRE_NEG_RE.search(mcn.group("s")):
                vp = mcn.group("v")
                pol_cn = "neg" if vp in "抑制阻遏阻断降低减少下调沉默降解削弱" else ("any" if vp in ("磷酸化", "去甲基化") else ("bind" if vp in ("结合", "捕获") else "pos"))
                _chk_bin(mcn.group("s"), vp, mcn.group("o"), pol_cn, hdr_hdg or bool(_HEDGE_RE.search(cp[:mcn.end("v")])))
            en_, ec_ = _resolve_entities(cs, nodes, groups); ea = en_ or ec_
            return ea, ea

        for semi in _split_top(body, r"\s*[;；]\s*"):
            segs = _split_top(semi, r"\s*(?:->|→|=>|⟶)\s*")
            if len(segs) >= 2:
                ios = [_p_cl(sg) for sg in segs]
                for (sa, (_, oa)), (sb, (ib, _)) in zip(zip(segs, ios), zip(segs[1:], ios[1:])):
                    mln = _LEAD_NEG_RE.match(sb.strip())
                    if mln:
                        _chk_bin(sa, (mln.group("v") or mln.group("cv") or "").strip(), (mln.group("o") or mln.group("co") or "").strip(), "neg", hdr_hdg or bool(_HEDGE_RE.search(sb)))
                        continue
                    if not oa or not ib or (oa & ib): continue
                    k = ("f", ",".join(sorted(oa)), ",".join(sorted(ib)))
                    if k in seen_r: continue
                    seen_r.add(k)
                    p = _find_svg_path(edges, oa, ib, mode="any", max_hops=8)
                    if p is not None: _rec(idx, req, "chain", f"{sa[:24]} -> {sb[:24]}", True, "verified via " + " -> ".join(f"#{e['svg_id']}" for e in p), [f"#{e['svg_id']}" for e in p], [s for e in p for s in e.get("sources", [])])
                    else:
                        rev = _find_svg_path(edges, ib, oa, mode="any", max_hops=8)
                        _rec(idx, req, "chain", f"{sa[:24]} -> {sb[:24]}", False, f"reversed chain step '{sa[:24]} -> {sb[:24]}' (found reverse #{rev[0]['svg_id']})" if rev else f"missing chain step '{sa[:24]} -> {sb[:24]}' in saved SVG ({fix_hint})", [f"#{rev[0]['svg_id']}"] if rev else [], [], warn_only=(rev is None))
            else: _p_cl(semi)
    return rows, fails


def evaluate_completeness_checks(
    *, contract: CaseContract, ledger: Optional[Ledger], layout: Optional[FigureLayout],
    bound_panels: Optional[list[Any]] = None, patched_texts: Optional[list[str]] = None,
    edit_record: Optional[dict[str, Any]] = None, svg_edit_audit: Optional[dict[str, Any]] = None,
    before_after_exists: bool = False, exports_ran: bool = True, has_input_tables: bool = False,
    rendered_mark_count: Optional[int] = None, svg_path: Optional[Path] = None, claim_audit_out: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Evaluate strict CP1-CP6: structured SVG claim read-back, legend/units, panel letters, caption/scale, edits, data panels."""
    checks: list[dict[str, Any]] = []
    wo = contract.workorder or {}
    req_elems = [str(r) for r in (wo.get("required_elements") or []) if str(r).strip()]
    cm = _extract_claim_model(svg_path=svg_path, ledger=ledger, layout=layout, bound_panels=bound_panels, patched_texts=patched_texts)
    drawn_parts = [t for _, _, t in cm["vis_drawn"]] + [f"{nd['id']} {nd.get('aka', '')}" for nd in cm["nodes"].values()] + [gd["id"] for gd in cm["groups"].values()] + [f"{e.get('verb', '')} {e.get('cond', '')}" + (" hedged" if e.get("basis") == "hedged" else "") for e in cm["edges"]]
    prose_parts = [t for _, _, t in cm["vis_prose"]]
    if ledger is not None:
        drawn_parts.extend(f"{g.kind} {g.about} {g.note}" for g in ledger.gaps)
        for ds in ledger.data: drawn_parts.append(f"{ds.id} {ds.file} {ds.sheet} {ds.key} {ds.value} {ds.err} {ds.unit} {ds.legend}" + (" sd error bar" if ds.err else ""))
        for p in ledger.panels:
            ex = p.extra or {}
            drawn_parts.append(f"{p.title} {p.x} {p.y} {p.err} {p.unit} {ex.get('xlabel', '')} {ex.get('ylabel', '')}" + (" sd error bar" if p.err else ""))
    for bp in (bound_panels or []):
        tbl = getattr(bp, "table", None)
        if tbl is not None:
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
            if not ((bound_panels and all(getattr(bp, "color_map", None) for bp in bound_panels)) or (cm["used_svg"] and cm["has_legend"] and (rendered_mark_count or 0) > 0)):
                uncovered.append(f"W:/required_elements/{idx}: {req[:44]} [no bound color map/legend]")
            continue
        up = any(k in rl for k in ("caption", "title", "scale", "not to scale", "legend", "图注", "图例", "比例"))
        hn, hc = (fn_s, fc_s) if up else (dn, dc)
        raw_a: list[str] = []
        for t0 in re.findall(r"[A-Za-z0-9αβγδμκ][A-Za-z0-9αβγδμκ/\-]*", _EXCL_RE.sub("", req)):
            if t0.count("/") >= 2 or ("/" in t0 and all(len(sp) >= 4 and sp.isalpha() for sp in t0.split("/") if sp)): raw_a.extend(sp for sp in t0.split("/") if sp)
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
                for tc in ([pp] if len(pp) <= 4 else [pp[bi:bi + 2] for bi in range(len(pp) - 1)]):
                    if tc not in cjk_t: cjk_t.append(tc)
        _ch = lambda ct: (ct in hn or ct in hc) or any((kz in ct or ct in kz) and any(en in hn or en.replace(" ", "") in hc for en in el) for kz, el in _CJK_EN_ALIASES.items())
        if not tech_t and not sub_t and not cjk_t: continue
        t_ok = (not tech_t) or (sum(1 for t in tech_t if _token_in_drawn(t, hn, hc)) >= max(1, (len(tech_t) + 1) // 2))
        s_ok = (not sub_t) or (sum(1 for t in sub_t if _token_in_drawn(t, hn, hc)) >= (1 if len(sub_t) <= 3 else max(2, int(len(sub_t) * 0.35))))
        c_ok = True if (tech_t or sub_t) else (sum(1 for t in cjk_t if _ch(t)) >= (1 if len(cjk_t) <= 4 else max(2, int(len(cjk_t) * 0.30))))
        if not (t_ok and s_ok and c_ok):
            mt = [t for t in tech_t if not _token_in_drawn(t, hn, hc)][:4] or [t for t in sub_t if not _token_in_drawn(t, hn, hc)][:4] or [t for t in cjk_t if not _ch(t)][:4]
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
    cwarns = [r for r in crows if r.get("verdict") == "warn" and r.get("kind") == "chain"]
    if uncovered:
        cp1_obs, cp1_v = f"uncovered({len(uncovered)}): {'; '.join(uncovered[:3])}", "fail"
    elif cwarns:
        cp1_obs, cp1_v = f"chain_warn({len(cwarns)}): {'; '.join(r['detail'] for r in cwarns[:2])}", "warn"
    else:
        cp1_obs, cp1_v = (f"all covered ({len(req_elems)}/{len(req_elems)}; rel={n_rel} num={n_num} svg={cm['used_svg']})" if req_elems else "all covered"), "pass"
    cp1_chk: dict[str, Any] = {
        "id": "CP1", "target": "work order requirements and structured claims verified on saved SVG or declared as gap",
        "target_source": "workorder" if req_elems else "default", "method": "svg_claim_completeness_audit" if cm["used_svg"] else "strict_drawn_requirement_coverage",
        "expected": f"{len(req_elems)}/{len(req_elems)} requirements + structured claims verified" if req_elems else "n/a",
        "observed": cp1_obs,
        "verdict": cp1_v,
    }
    if unmet_claims: cp1_chk["unmet_claims"] = unmet_claims[:6]
    checks.append(cp1_chk)
    _rc = lambda cid, tgt, obs, vd, ts="default", met="completeness_audit", exp="": {"id": cid, "target": tgt, "target_source": ts, "method": met, "expected": exp, "observed": obs, "verdict": vd}
    if layout is not None:
        needs_legend = len(layout.edges) > 0
        has_legend = (layout.legend_rect is not None and len(layout.legend_items) > 0)
        data_units_ok = all(bool(bp.panel.spec.unit or bp.data_spec.unit or bp.panel.spec.y) for bp in (bound_panels or []))
        cp2_ok = ((not needs_legend) or has_legend) and data_units_ok
        obs2 = f"legend_items={len(layout.legend_items)} data_units_ok={data_units_ok}"
        checks.append(_rc("CP2", "visual grammar legend and data units present where needed", obs2, "pass" if cp2_ok else "fail", exp="legend + axis units present"))
    else:
        checks.append(_rc("CP2", "legend and units preserved in provided SVG", "provided SVG patched in place", "pass", exp="preserved"))
    if layout is not None and layout.panels:
        has_sch = bool(layout.nodes or layout.groups)
        letters = ([layout.schematic_letter] if has_sch else []) + [p.letter for p in layout.panels]
        checks.append(_rc("CP3", "panel letters present on multi-panel figure", f"letters={letters}", "pass" if (len(letters) <= 1 or all(bool(lt.strip()) for lt in letters)) else "fail", exp="letters a, b, ..."))
    else:
        checks.append(_rc("CP3", "panel letters present when multi-panel", "single-panel figure", "pass", exp="single panel or lettered panels"))
    if layout is not None:
        authored_cap = (ledger.caption_text().strip() if ledger is not None else " ".join(layout.caption_lines).strip())
        needs_nts = (ledger is not None and ledger.figure.scale == "none" and bool(layout.nodes or layout.groups))
        has_sn = (not needs_nts) or ("not to scale" in authored_cap.lower() or any(k in authored_cap for k in ("未按比例", "非按比例", "不按比例")))
        strict_cp4 = bool(wo) or (ledger is not None and ledger.figure.kind == "structure")
        checks.append(_rc("CP4", "authored caption present with honest scale note", f"svg_caption_len={len(authored_cap)} scale_note_ok={has_sn}", "pass" if (bool(authored_cap) and has_sn) else ("fail" if strict_cp4 else "warn"), "workorder" if wo else "default", "completeness_audit", "non-empty authored caption with 'not to scale' when scale=none"))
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

    wo_blob = (json.dumps(wo, ensure_ascii=False) + " " + (contract.task_text or "")).lower()
    asks_chart = bool(re.search(r"(?:\b(?:bar\s*chart|line\s*chart|scatter\s*plot|box\s*plot|hbar|stacked\s*bar|data\s*panel|panel\s*[bc]|selectivity\s*ratio|error\s*bar|source\s*data|plot\b|plotted\s+from)\b|柱状图|折线图|散点图|箱线图|条形图|数据面板|数据子图|图表子图|误差棒|误差线|绘制.*(?:图表|曲线|柱图|折线))", wo_blob))
    if has_input_tables and asks_chart and layout is not None:
        n_bp = len(bound_panels or [])
        n_mk = rendered_mark_count if rendered_mark_count is not None else sum(len(getattr(getattr(bp, "table", None), "rows", None) or []) for bp in (bound_panels or []))
        checks.append(_rc("CP6", "data-table chart panel bound and rendered when required by workorder", f"bound_panels={n_bp} rendered_marks={n_mk}", "pass" if (n_bp >= 1 and n_mk >= 1) else "fail", "workorder", "data_panel_fulfillment_audit", ">=1 bound data panel with >=1 rendered marks"))
    return checks


def check_font_availability(requested_font: str, tools_path: Path) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Check whether requested font exists in probed tools.json; record fallback honestly if missing (AC11)."""
    req = (requested_font or "Arial").strip()
    _fn = lambda ts, obs, vd: {"id": "FN1", "target": f"requested font '{req}' available", "target_source": ts, "method": "font_probe", "expected": req, "observed": obs, "verdict": vd}
    if not tools_path.is_file():
        return _fn("default", "tools.json absent (fallback stack used)", "not_run"), None
    fonts_info: dict[str, Any] = {}; avail: list[str] = []; req_l = req.lower()
    try:
        tools = json.loads(tools_path.read_text(encoding="utf-8"))
        fonts_info = tools.get("fonts") if isinstance(tools.get("fonts"), dict) else tools
        avail = [str(f).lower() for f in (fonts_info.get("fonts_sample") or fonts_info.get("sample") or [])]
        found = bool((req_l == "arial" and fonts_info.get("has_arial")) or (req_l == "helvetica" and (fonts_info.get("has_helvetica") or fonts_info.get("has_arial"))) or (req_l == "dejavu sans" and fonts_info.get("has_dejavu_sans")) or (req_l == "liberation sans" and fonts_info.get("has_liberation_sans")) or any(req_l in f for f in avail))
    except Exception:
        found = False
    if found:
        return _fn("workorder", f"{req} present", "pass"), None
    if req_l in ("arial", "helvetica"):
        compat = "Liberation Sans" if (isinstance(fonts_info, dict) and fonts_info.get("has_liberation_sans")) else next((f for f in avail if any(k in f.lower() for k in ("liberation sans", "nimbus sans"))), "")
        if compat:
            return _fn("workorder", f"metric-compatible '{compat}' active for '{req}'", "pass"), None
    fb = "DejaVu Sans / sans-serif"
    return _fn("workorder", f"missing '{req}'; substituted with '{fb}'", "warn"), {"element_id": "figure-font", "reason": f"font_substitution: requested '{req}' not found; fell back to '{fb}'"}


def evaluate_contract_checks(result_obj: dict[str, Any], contract: CaseContract, out_dir: Path) -> list[dict[str, Any]]:
    """Audit result.json against case contract (CT1 fields, CT2 files exist, CT3 status consistency)."""
    mf = [k for k in contract.required_fields if k not in result_obj or result_obj[k] is None]
    ct1 = {"id": "CT1", "target": "every contract field present in result.json", "method": "contract_audit", "expected": ", ".join(contract.required_fields), "observed": "all present" if not mf else f"missing={mf}", "verdict": "pass" if not mf else "fail"}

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
    mm_list = (exc_raw.get("missing_material") or []) if isinstance(exc_raw, dict) else ([x for x in exc_raw if isinstance(x, dict) and x.get("class") == "missing_material"] if isinstance(exc_raw, list) else [])
    mdel = [str(rf.get("format", "export")) for rf in run_fails if isinstance(rf, dict) and rf.get("kind") == "export_failed"]
    exp_st = compute_status(has_figure=bool(es_path and Path(es_path).is_file()), compliance_checks=checks_in, missing_deliverables=mdel, missing_material=mm_list, stage="build")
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
        else: cn, rd = total_elements, True
    else: cn, rd = 0, False
    dt5 = next((c for c in (dt_checks or []) if c.get("id") == "DT5"), None)
    rcmd = "python3 /skills/weekly-skill/fig.py " + ("patch" if stage == "patch" else "build")
    return {"human_confirmation_count": len(human_confirmation), "edit_scope": {"elements_changed": cn, "total_elements": total_elements, "redrawn": rd}, "one_command_rebuild": rcmd, "data_propagation_verified": (dt5["verdict"] == "pass") if dt5 else None}


def render_verification_matrix_lines(all_checks: list[dict[str, Any]]) -> list[str]:
    """Render machine-measured Verification Matrix rows (shared by build/patch/package and check)."""
    fams = (("Provenance (`PR1-PR5`, `WO1`)", ("PR", "WO")), ("Relation Judgement (`JD1-JD6`)", ("JD",)), ("Geometry Read-back (`RL1-RL7`, `LG1`)", ("RL", "LG")), ("Layout & Typography (`LY1-LY10`, `ED1-ED4`, `SC1`)", ("LY", "ED", "SC")), ("Data Binding (`DT1-DT6`)", ("DT",)), ("Source-Preserving Edits (`VE1-VE6`, `PA0`)", ("VE", "PA")), ("Completeness (`CP1-CP6`)", ("CP",)), ("Export & Font (`EX1-EX7`, `EX4b`, `FN1`)", ("EX", "FN")), ("Contract Audit (`CT1-CT3`)", ("CT",)))
    out = ["### Verification Matrix (Machine-Measured)", "| Dimension | Pass | Warn | Fail | Not Run |", "| --- | ---: | ---: | ---: | ---: |"]
    for lbl, pfs in fams:
        sub = [c for c in all_checks if any(str(c.get("id", "")).startswith(pf) for pf in pfs)]
        if sub: out.append(f"| {lbl} | {sum(1 for c in sub if c.get('verdict') == 'pass')} | {sum(1 for c in sub if c.get('verdict') == 'warn')} | {sum(1 for c in sub if c.get('verdict') == 'fail')} | {sum(1 for c in sub if c.get('verdict') == 'not_run')} |")
    return out


def write_report_md(report_path: Path, *, contract: CaseContract, status: str, stage: str, layout: Optional[FigureLayout], ledger: Optional[Ledger], unit_map: dict[str, Any], format_paths: dict[str, Path], export_summary: str, all_checks: list[dict[str, Any]], exceptions: dict[str, Any], human_confirmation: list[dict[str, Any]], resolved_decisions: list[dict[str, Any]], edit_record: Optional[dict[str, Any]], build_history: list[dict[str, Any]], rework_record: dict[str, Any]) -> Path:
    wo = contract.workorder or {}
    cnt = lambda v: sum(1 for c in all_checks if c.get("verdict") == v)
    req_lines = [f"- Req: {str(req)[:140]}" for req in (wo.get("required_elements") or [])[:10]]
    if not req_lines:
        if wo.get("required_edits"):
            req_lines.append(f"- Required edits: {len(wo['required_edits'])} item(s) in work order")
        if wo.get("edit_request"):
            req_lines.append(f"- Edit request: {str(wo['edit_request'])[:140]}")
        elif contract.task_text.strip():
            first_t = next((ln.strip() for ln in contract.task_text.splitlines() if ln.strip()), "")
            if first_t: req_lines.append(f"- Task: {first_t[:140]}")
    lines = [
        f"# Scientific Figure Report: {contract.case_id}", "",
        f"- **Status**: `{status}` (`stage={stage}`, attempt #{len(build_history)})",
        "- **Deliverables**: " + ", ".join(f"`{k}` ({v.name})" for k, v in sorted(format_paths.items())),
        f"- **Export routes**: {export_summary}",
        f"- **Checks**: pass={cnt('pass')}, warn={cnt('warn')}, fail={cnt('fail')}, not_run={cnt('not_run')}", "",
        "## 1. Request & Scope",
        f"- Title: {wo.get('title') or (layout.ledger.figure.title if layout else contract.case_id)}",
    ] + req_lines
    lines.extend(["", "## 2. Drawn Elements & Relations"])
    if layout is not None:
        p_lbl = "1 data panel" if len(layout.panels) == 1 else f"{len(layout.panels)} data panels"
        lines.append(f"- Geometry: {layout.width_mm:.1f} x {layout.height_mm:.1f} mm | {len(layout.nodes)} nodes, {len(layout.groups)} groups, {len(layout.edges)} relations, {p_lbl}")
        especs = [e.spec for e in layout.edges]
    elif stage == "package":
        lines.append("- Mode: Verified custom vector package (`fig.py package`, single-pass export & DOM audit).")
        especs = list(ledger.edges) if ledger is not None else []
    else:
        lines.append("- Mode: Byte-preserving patch of provided SVG (original untouched)."); especs = []
    if especs:
        lines.extend(["", "| Relation | Verb | Basis | Condition | Source | Evidence |", "| --- | --- | --- | --- | --- | --- |"])
        for es in especs[:18]:
            sid = es.sources[0] if es.sources else "-"; u = unit_map.get(sid)
            snip = (u.text[:160].replace("|", "/") + ("..." if len(u.text) > 160 else "")) if u else "-"
            lines.append(f"| `{es.src} {es.op} {es.dst}` | {es.verb} | {es.basis} | {(es.cond or '-').replace('|', '/')[:48]} | `{sid}` | {snip} |")
    dt_obs = [c for c in all_checks if str(c.get("id", "")).startswith("DT") and c.get("verdict") != "not_run"]
    if dt_obs and layout is not None:
        lines.append("- Quantitative Source-to-SVG Read-Back: " + " | ".join(f"`{c['id']}`={c['verdict']} ({str(c['observed'])[:70]})" for c in dt_obs[:6]))
    ve6_c = next((c for c in all_checks if c.get("id") == "VE6"), None)
    if ve6_c:
        lines.append(f"- DOM Geometry & Port Audit (`VE6`): `{ve6_c['verdict']}` ({str(ve6_c.get('observed', ''))[:110]})")
    lines.extend(["", "## 3. Traceable Decisions & Edits"])
    lines.extend(f"- `{rd['check_id']}` `{rd['element_id']}` ({rd['override']}): {rd['why'][:120]}" for rd in resolved_decisions[:6])
    if edit_record:
        if edit_record.get("rebuilt_from_raster"):
            orig_rn = Path(str(edit_record.get("original_raster") or edit_record.get("original_file") or "raster")).name
            lines.append(f"- Raster rebuild notice: `rebuilt_from_raster=True` | `original_preserved=False` (source=`{orig_rn}`)")
        lines.append(f"- Edit mode: `{edit_record.get('mode')}` | changed={rework_record['edit_scope']['elements_changed']}/{rework_record['edit_scope']['total_elements']} | redrawn={rework_record['edit_scope']['redrawn']}")
        pch = edit_record.get("protected_c14n_hashes")
        if isinstance(pch, dict) and pch:
            lines.append(f"- Protected c14n SHA-256: {sum(1 for v in pch.values() if isinstance(v, dict) and v.get('unchanged'))}/{len(pch)} unchanged")
        pd = edit_record.get("pixel_diff")
        if isinstance(pd, dict) and pd.get("ok"):
            lines.append(f"- Pixel diff (`difference.png`): changed_frac={pd.get('changed_frac')} bounds={pd.get('changed_pixel_bounds')}")
        ed_all = edit_record.get("edits") or edit_record.get("applied") or []
        for ed in ed_all[:8]:
            if isinstance(ed, dict) and "row_key" in ed:
                ep = f" (err {ed.get('before_error')} -> {ed.get('after_error')})" if (ed.get("err_mutated") or ed.get("before_error") != ed.get("after_error")) else ""
                lines.append(f"  - `{ed.get('row_key')}.{ed.get('column')}`: {ed.get('before_value')} -> {ed.get('after_value')}{ep}")
            elif isinstance(ed, dict):
                rsn = str(ed.get("reason", "")).strip()
                rsn_s = f" ({rsn[:80]})" if rsn else ""
                lines.append(f"  - `{ed.get('target') or ed.get('id')}`: {str(ed.get('before'))[:80]!r} -> {str(ed.get('after'))[:80]!r}{rsn_s}")
        if len(ed_all) > 8:
            lines.append(f"  - *(+{len(ed_all) - 8} more in `edit_record.json`)*")
    if not resolved_decisions and not edit_record: lines.append("- No overrides or post-build edits required.")
    lines.extend(["", "## 4. Completeness & Compliance"])
    cpc = [c for c in all_checks if str(c.get("id", "")).startswith("CP")]
    if cpc:
        lines.extend(["| Check | Target | Observed | Verdict |", "| --- | --- | --- | --- |"] + [f"| `{c['id']}` | {c['target']} | {str(c['observed'])[:130].replace('|', '/')} | `{c['verdict']}` |" for c in cpc])
    np_ = [c for c in all_checks if c.get("verdict") != "pass" and not str(c.get("id", "")).startswith("CP")]
    if np_: lines.extend(["", "Non-pass compliance checks:"] + [f"- `{c['id']}` [{c['verdict']}]: {c['target']} -> {str(c['observed'])[:120]}" for c in np_[:10]])
    lines.extend([""] + render_verification_matrix_lines(all_checks))
    tl = ["", "## 5. Exceptions & Human Confirmation"] + [f"- `{cls}` ({len(exceptions.get(cls) or [])}): " + ("; ".join(str(it.get("note") or it.get("reason") or it.get("about", ""))[:70] for it in (exceptions.get(cls) or [])[:3]) if (exceptions.get(cls) or []) else "none") for cls in ("missing_material", "undecidable", "run_failure")]
    if human_confirmation: tl.extend([f"- Human confirmation ({len(human_confirmation)}):"] + [f"  - `{hc.get('element_id', '-')}`: {str(hc.get('reason', ''))[:100]}" for hc in human_confirmation[:6]])
    else: tl.append("- Human confirmation: none.")
    tl.extend(["", "## 6. Build History & Re-Export"] + [f"- Attempt #{h['attempt']} ({h['stage']}): status={h['status']} pass={h['pass_count']} warn={h['warn_count']} fail={h['fail_count']}" + (f" caught->fixed={h['fixed_since_prev']}" if h.get("fixed_since_prev") else "") for h in build_history[-4:]] + [f"- To edit and re-export all formats: update `/app/work/ledger.txt` (or `patch.txt`) and run `{rework_record['one_command_rebuild']}`."])
    fh = [ln.replace("\r\n", " ").replace("\r", " ").replace("\n", " ") for ln in lines]
    ft = [ln.replace("\r\n", " ").replace("\r", " ").replace("\n", " ") for ln in tl]
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(("\n".join(fh[:max(1, 149 - len(ft))] + ft) + "\n").encode("utf-8"))
    return report_path

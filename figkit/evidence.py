"""Provenance verification (PR1-PR4), judgement checks (JD1-JD6, RL1-RL2), ranked search (`find`),
and evidence recall computation (W3 / T14, AC4, AC5, DF1-DF3).

Pure Python standard library (Python 3.8+).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import EDGE_OPERATORS
from .ingest import EvidenceUnit
from .ledger import EdgeSpec, GroupSpec, Ledger, NodeSpec

_PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"

_GREEK_MAP = {
    "α": "alpha",
    "β": "beta",
    "γ": "gamma",
    "δ": "delta",
    "ε": "epsilon",
    "ɛ": "epsilon",
    "μ": "u",
    "µ": "u",
    "χ": "chi",
    "κ": "kappa",
    "λ": "lambda",
    "ω": "omega",
    "‰": "per mille",
    "°": "",
    "−": "-",
    "–": "-",
    "—": "-",
    "×": "x",
    "²": "2",
    "³": "3",
    "¹": "1",
    "⁻": "-",
}

# Benign structural/connector words allowed inside formatted schematic labels without requiring verbatim match
_BENIGN_LABEL_WORDS = {
    "and", "or", "of", "in", "on", "to", "at", "by", "for", "with", "from", "the", "a", "an",
    "as", "vs", "via", "per", "not", "then", "before", "after", "max", "min", "opt", "mark",
    "site", "sites", "layer", "layers", "stack", "contact", "front", "back", "device", "cell", "cells", "surface",
    "additive", "catalyst", "intermediate", "feedstock", "repressive", "patient", "patients", "clinical",
    "workflow", "pathway", "pathways", "signaling", "signalling", "process", "processes",
    "stage", "stages", "group", "panel", "figure", "schematic", "overview", "mechanism", "architecture",
    "full", "serial", "automated", "sample", "samples", "prep", "label", "labels", "free", "pre",
    "multi", "omic", "profiling", "enrichments", "enrichment", "combine", "digest", "labeling",
    "repressor", "demethylase", "interface", "coverage", "excessive", "growth", "factors",
    "gene", "genes", "protein", "proteins", "kinase", "enzyme", "drug", "ligand", "receptor", "chromatin", "promoter",
    "input", "inputs", "output", "outputs", "step", "steps", "module", "upstream", "downstream", "signal", "signals",
    "target", "targets", "complex", "adapter", "transcription", "factor", "effect", "effects", "entity", "unit", "node",
    "outcome", "outcomes", "phenotype", "phenotypes", "response", "responses", "cascade", "axis", "network", "system",
    "state", "status", "phase", "condition", "conditions", "treatment", "treatments", "therapy", "stimulus", "stimuli",
    "control", "regulation", "regulatory", "activation", "inhibition", "repression", "suppression", "expression",
    "activity", "function", "level", "levels", "change", "changes", "event", "events", "progression", "development",
    "formation", "production", "synthesis", "degradation", "transport", "transfer", "binding", "interaction", "interactions",
    "observation", "observations", "result", "results", "summary", "data", "chart", "plot", "bar", "line", "ratio", "ratios",
    "value", "values", "metric", "metrics", "performance", "efficiency", "selectivity", "stability", "yield", "rate", "flux",
    "energy", "charge", "carrier", "electron", "hole", "ion", "species", "product", "products", "reactant", "substrate",
    "material", "materials", "component", "components", "structure", "structures", "region", "domain", "zone", "compartment",
    "extracellular", "intracellular", "biological", "molecular", "cellular", "chemical", "physical", "experimental",
    "analytical", "computational", "model", "method", "protocol", "pipeline", "assay", "tissue", "tissues", "cohort",
    "primary", "secondary", "final", "initial", "total", "net", "relative", "absolute", "direct", "indirect",
    "positive", "negative", "high", "low", "increased", "decreased", "elevated", "reduced", "enhanced", "suppressed",
    "active", "inactive", "bound", "unbound", "core", "key", "main", "major", "minor", "putative", "proposed",
    "predicted", "measured", "observed", "verified", "edited", "updated", "original", "reference", "baseline",
    "source", "sink", "hub", "bridge", "relay", "cycle", "loop", "branch",
}

# Domain-agnostic >=2-char Chinese structural framing words allowed inside compound labels
# (strictly NO domain-entity nouns like 蛋白/基因/酶/受体/药物/细胞/临床/患者/治疗/材料)
_BENIGN_CJK_WORDS: frozenset[str] = frozenset({
    "机制", "通路", "途径", "过程", "阶段", "步骤", "模块", "系统", "网络", "作用", "效应", "功能",
    "活性", "水平", "表达", "变化", "调控", "调节", "信号", "靶点", "复合物",
    "结构", "区域", "表面", "界面", "位点", "样品", "样本", "数据", "结果", "方法",
    "模型", "流程", "分析", "检测", "验证", "评估", "预测", "输出", "输入", "条件", "状态",
    "表型", "响应", "反应", "激活", "抑制", "促进", "诱导", "降低", "升高", "增强", "减弱",
    "结合", "互作", "转化", "转移", "转运", "降解", "合成", "形成", "产生", "积累", "释放",
    "清除", "损伤", "保护", "介导", "参与", "相关", "依赖", "主要", "核心", "关键", "潜在",
    "可能", "显著", "直接", "间接", "示意图", "总览", "概览", "图示",
    "分组", "对照", "处理", "通过", "驱动", "导致", "引起", "触发",
})
_BENIGN_CJK_CONNECTORS: frozenset[str] = frozenset({"与", "及", "和", "或", "的", "由", "被", "对", "至"})
_ALL_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_CJK_ISO_RE = re.compile(r"^[a-z]?[\u4e00-\u9fff]{2,}[a-z0-9]?$")


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _is_standalone_2char_cjk(sub: str, hay_norm: str) -> bool:
    """True if 2-char CJK span `sub` occurs in `hay_norm` bounded on both sides by non-CJK."""
    start = 0
    while True:
        idx = hay_norm.find(sub, start)
        if idx < 0:
            return False
        left_ok = idx == 0 or not _is_cjk_char(hay_norm[idx - 1])
        right_idx = idx + len(sub)
        right_ok = right_idx >= len(hay_norm) or not _is_cjk_char(hay_norm[right_idx])
        if left_ok and right_ok:
            return True
        start = idx + 1


def _is_all_benign_cjk(term: str) -> bool:
    """True iff `term` is purely CJK and partitions into _BENIGN_CJK_WORDS (+ interior connectors)."""
    if not term or not _ALL_CJK_RE.fullmatch(term):
        return False
    if term in _BENIGN_CJK_WORDS:
        return True
    n = len(term)
    dp_w = [False] * (n + 1)
    dp_c = [False] * (n + 1)
    dp_w[0] = True
    for i in range(n):
        if dp_w[i] and i > 0 and i + 1 < n and term[i] in _BENIGN_CJK_CONNECTORS:
            dp_c[i + 1] = True
        if dp_w[i] or dp_c[i]:
            for j in range(i + 2, min(n, i + 4) + 1):
                if term[i:j] in _BENIGN_CJK_WORDS:
                    dp_w[j] = True
    return dp_w[n]


def _cjk_compound_in_text(term_norm: str, hay_norm: str) -> bool:
    """Exact 100% DP span cover for unspaced Chinese compound phrases with anti-boundary-noise guards."""
    if len(term_norm) < 3 or not _CJK_ISO_RE.fullmatch(term_norm):
        return False
    n = len(term_norm)
    states_w: list[dict[tuple[int, bool], int]] = [{} for _ in range(n + 1)]
    states_c: list[dict[tuple[int, bool], int]] = [{} for _ in range(n + 1)]
    states_w[0][(0, False)] = 0

    def _push(bucket: dict[tuple[int, bool], int], nc: int, strong: bool, gc: int) -> None:
        key = (nc, strong)
        prev = bucket.get(key)
        if prev is None or gc > prev:
            bucket[key] = gc

    for i in range(n):
        if states_w[i] and i > 0 and i + 1 < n and term_norm[i] in _BENIGN_CJK_CONNECTORS:
            for (nc, strong), gc in states_w[i].items():
                _push(states_c[i + 1], nc, strong, gc)
        merged_i: dict[tuple[int, bool], int] = dict(states_w[i])
        for k_s, gc in states_c[i].items():
            _push(merged_i, k_s[0], k_s[1], gc)
        if not merged_i:
            continue
        for j in range(i + 2, n + 1):
            sub = term_norm[i:j]
            slen = j - i
            is_bn = slen <= 4 and sub in _BENIGN_CJK_WORDS
            is_g = (sub in hay_norm) and not is_bn
            if not (is_g or is_bn):
                continue
            strong_sub = is_g and (slen >= 3 or _is_standalone_2char_cjk(sub, hay_norm))
            for (nc, strong), gc in merged_i.items():
                if is_g:
                    new_gc = gc + slen
                    _push(states_w[j], nc + slen, strong or strong_sub, new_gc)
                if is_bn:
                    _push(states_w[j], nc + slen, strong, gc)

    for (nc, strong), gc in states_w[n].items():
        if gc >= 2 and strong and nc > 0 and (gc * 5 >= nc * 2):
            return True
    return False

_UNIT_RE = re.compile(
    r"(?<!\w)(?:\d+(?:\.\d+)?\s*)?(nm|μm|um|mm|cm-2|cm-3|m-2|min-1|s-1|ng/ml|μg/ml|ug/ml|mg/ml|mg/kg|"
    r"mM|μM|uM|nM|pM|eV|keV|MeV|mA|kDa|fxn|sccm|wt‰|wt%|°C|mg|μg|ug|ng|ml|mL|μL|uL|K|h|hr|min|sec|%)(?!\w)",
    re.IGNORECASE,
)

_NUM_RE = re.compile(r"(?<![A-Za-z])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?![A-Za-z](?!(?:\b|-fold))|[A-Za-z]{2})")


@dataclass
class AttentionItem:
    check_id: str  # PR1..PR4, JD1..JD6, RL1, RL2
    line_no: int
    element_id: str
    severity: str  # "fail" | "warn" | "resolved"
    message: str
    sentence: str = ""
    resolution: str = ""
    decision: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "line_no": self.line_no,
            "element_id": self.element_id,
            "severity": self.severity,
            "message": self.message,
            "sentence": self.sentence[:240],
            "resolution": self.resolution,
            "decision": self.decision,
        }


@dataclass
class EvidenceAudit:
    element_strength: dict[str, str] = field(default_factory=dict)  # element_id -> "strong"|"weak"|"none"
    dropped_node_ids: set[str] = field(default_factory=set)
    dropped_group_ids: set[str] = field(default_factory=set)
    dropped_edge_ids: set[str] = field(default_factory=set)
    attention: list[AttentionItem] = field(default_factory=list)
    human_confirmation: list[dict[str, Any]] = field(default_factory=list)
    resolved_decisions: list[dict[str, Any]] = field(default_factory=list)
    compliance_checks: list[dict[str, Any]] = field(default_factory=list)
    uncertainty: list[dict[str, Any]] = field(default_factory=list)

    def has_failures(self) -> bool:
        return any(a.severity == "fail" for a in self.attention)


def load_lexicon(path: Optional[Path] = None) -> dict[str, Any]:
    p = path or (_PRESETS_DIR / "lexicon.json")
    return json.loads(p.read_text(encoding="utf-8"))


def normalize_text(text: str) -> str:
    """Normalize case, ligatures, hyphens, Greek letters, superscripts and whitespace."""
    if not text:
        return ""
    t = (
        text.replace("\u00ad", "")
        .replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\ufb00", "ff")
        .replace("\u00a0", " ")
        .replace("\u2009", " ")
    )
    for k, v in _GREEK_MAP.items():
        t = t.replace(k, v)
    t = t.lower()
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _strip_num_commas(s: str) -> str:
    return re.sub(r"(\d),(\d{3})\b", r"\1\2", s)


def _expand_source_ids(sources: list[str], unit_map: dict[str, EvidenceUnit]) -> tuple[list[str], list[str]]:
    """Expand range citations like B:r1-r5; return (found_ids, missing_ids)."""
    found: list[str] = []
    missing: list[str] = []
    for src in sources:
        m = re.match(r"^([A-Za-z0-9]+):r(\d+)-r(\d+)$", src)
        if m:
            pref, r1, r2 = m.group(1), int(m.group(2)), int(m.group(3))
            for r in range(r1, r2 + 1):
                uid = f"{pref}:r{r}"
                if uid in unit_map:
                    found.append(uid)
                else:
                    missing.append(uid)
        else:
            if src in unit_map:
                found.append(src)
            else:
                missing.append(src)
    return found, missing


def _neighbor_units(uid: str, unit_map: dict[str, EvidenceUnit]) -> list[EvidenceUnit]:
    """Return immediate page-adjacent sentence neighbors (s-1, s+1) for strong-evidence window."""
    m = re.match(r"^([A-Za-z0-9]+:p\d+\.s)(\d+)$", uid)
    if not m:
        return []
    pref, idx = m.group(1), int(m.group(2))
    out: list[EvidenceUnit] = []
    for delta in (-1, 1):
        nb = unit_map.get(f"{pref}{idx + delta}")
        if nb is not None:
            out.append(nb)
    return out


def _is_technical_id_token(raw_tok: str) -> bool:
    """True for acronyms, gene/protein/chemical IDs, alphanumeric codes (e.g. PHF2, FAKEGENE99, H3K9me2, Ti3C2)."""
    t = raw_tok.strip("-/+*.,;:()")
    if not t:
        return False
    # Contains digits alongside letters (gene/chemical/site codes)
    if any(ch.isdigit() for ch in t) and any(ch.isalpha() for ch in t):
        return True
    # Uppercase acronym or mixed internal caps (e.g. AMPK, CDH1, pHLA, UbFast, Ti3C2, FAKEGENE)
    ups = sum(1 for ch in t if "A" <= ch <= "Z")
    if ups >= 2:
        return True
    if len(t) >= 2 and t[0].islower() and any("A" <= ch <= "Z" for ch in t[1:]):
        return True
    return False


def _extract_label_entities_typed(label: str, aka: str = "") -> list[tuple[str, bool]]:
    """Extract (normalized_token, is_technical_id) pairs for substantive scientific tokens."""
    combined = f"{label} {aka}".strip()
    # Strip explicit markup _{} ^{} and fold multipliers like 2.84x / 2.84-fold (audited by PR3)
    combined = re.sub(r"[_^]\{([^}]+)\}", r"\1", combined)
    combined = re.sub(r"(?<![A-Za-z])\d+(?:\.\d+)?(?:x|×|-fold)\b", " ", combined, flags=re.IGNORECASE)
    tokens = re.findall(r"[A-Za-z0-9αβγδεμχ\u4e00-\u9fff][A-Za-z0-9αβγδεμχ\u4e00-\u9fff\-/+*]*", combined)
    ents: list[tuple[str, bool]] = []
    seen: dict[str, int] = {}
    for tok in tokens:
        t_clean = tok.strip("-/+*.,;:()")
        if len(t_clean) < 2:
            continue
        if re.match(r"^[\d.,/%]+$", t_clean):
            continue
        norm = normalize_text(t_clean)
        if norm in _BENIGN_LABEL_WORDS or _is_all_benign_cjk(norm):
            continue
        if _UNIT_RE.fullmatch(t_clean) or norm in (
            "nm", "mm", "cm", "cm-2", "ev", "ma", "mg", "ng", "ml", "ng/ml", "mg/kg", "ug/ml",
            "hr", "hrs", "fxn", "wt", "wtper mille", "wt per mille", "k", "c", "h", "min",
        ):
            continue
        is_tech = _is_technical_id_token(t_clean)
        if norm not in seen:
            seen[norm] = len(ents)
            ents.append((norm, is_tech))
        elif is_tech:
            ents[seen[norm]] = (norm, True)
    return ents


def _extract_label_entities(label: str, aka: str = "") -> list[str]:
    """Extract substantive scientific entity tokens (genes, compounds, acronyms, technical words)."""
    return [norm for norm, _ in _extract_label_entities_typed(label, aka)]


def _term_in_text(term_norm: str, hay_norm: str, *, allow_stem: bool = True) -> bool:
    """Check normalized term occurrence with hyphen/space-insensitive and morphological stem fallback."""
    if not term_norm:
        return True
    if term_norm in hay_norm:
        return True
    compact_t = re.sub(r"[\s\-_/]+", "", term_norm)
    compact_h = re.sub(r"[\s\-_/]+", "", hay_norm)
    if len(compact_t) >= 3 and compact_t in compact_h:
        return True
    # Sub-parts for slash/hyphen compounds (e.g. "sno2-ti3c2", "tgf-beta", "pre-tmt")
    raw_parts = [p for p in re.split(r"[\-/+]", term_norm) if p]
    if len(raw_parts) >= 2:
        parts = [p for p in raw_parts if len(p) >= 2 and p not in _BENIGN_LABEL_WORDS]
        if parts and all(_term_in_text(p, hay_norm, allow_stem=allow_stem) for p in parts):
            return True
    # Morphological stem fallback for alphabetic English prose words (e.g. phosphorylation <-> phosphorylated)
    if allow_stem and term_norm.isascii() and term_norm.isalpha() and len(term_norm) >= 6:
        root = _stem_root(term_norm)
        if len(root) >= 5 and re.search(rf"(?<![a-z]){re.escape(root)}[a-z]{{0,6}}(?![a-z])", hay_norm):
            return True
    # Unspaced Chinese compound DP span cover (e.g. "钙钛矿吸收层" from "钙钛矿" + "吸收层")
    if any(_is_cjk_char(ch) for ch in term_norm) and _cjk_compound_in_text(term_norm, hay_norm):
        return True
    return False


def _extract_numbers(text: str) -> list[str]:
    """Extract standalone quantitative numbers (ignoring embedded formula/gene digits like CH3, H3K9, S655, Fig. 1)."""
    # Strip citations like Fig. 1, Table 1, p3, S655, H3K9me2, CH3NH3PbI3, Ti3C2, AMPKα2, CDH1, PHF2
    cleaned = re.sub(r"\b(?:Fig\.?|Figs\.?|Figure|Table|Panel|Step)\s*\d+[a-z]?\b", " ", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"[A-Za-zαβγμ][A-Za-z0-9αβγμ]*\d+[A-Za-z0-9]*", " ", cleaned)
    cleaned = re.sub(r"\bcm\s*[-−]?\s*[23]\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:min|s|h|L|m)\s*[-−]\s*1\b", " ", cleaned, flags=re.IGNORECASE)
    # Normalize fold-change suffixes (2.84x -> 2.84) so PR3 audits the numeric value
    cleaned = re.sub(r"(?<![A-Za-z])(\d+(?:\.\d+)?)(?:x|×|-fold)\b", r"\1 ", cleaned, flags=re.IGNORECASE)
    nums: list[str] = []
    for m in _NUM_RE.finditer(cleaned):
        raw = m.group(1).replace(",", "")
        if raw not in nums:
            nums.append(raw)
    return nums


def _number_in_text(num_str: str, hay_raw: str) -> bool:
    hay_nc = _strip_num_commas(hay_raw)
    if re.search(rf"(?<!\d){re.escape(num_str)}(?!\d)", hay_nc):
        return True
    # Allow integer vs .0 match or 1-decimal rounding match for exact same number
    try:
        fv = float(num_str)
        if abs(fv - round(fv)) < 1e-6:
            iv = str(int(round(fv)))
            if re.search(rf"(?<!\d){re.escape(iv)}(?!\d)", hay_nc):
                return True
        # Match truncated integer when prose rounds a table value
        if "." in num_str and num_str in hay_nc:
            return True
    except ValueError:
        pass
    return False


def _extract_units(text: str) -> list[str]:
    norm_t = re.sub(r"[_^]\{([^}]+)\}", r"\1", text)
    for k, v in (("⁻", "-"), ("−", "-"), ("–", "-"), ("²", "2"), ("³", "3"), ("¹", "1")):
        norm_t = norm_t.replace(k, v)
    found: list[str] = []
    for m in _UNIT_RE.finditer(norm_t):
        u = m.group(1)
        # Skip bare single-letter 'K' or 'h' unless preceded by a digit (avoid matching vitamin K / pH)
        if len(u) == 1 and u.isalpha():
            prefix = norm_t[max(0, m.start() - 4) : m.start()]
            if not re.search(r"\d\s*$", prefix):
                continue
        un = normalize_text(u)
        if un not in found:
            found.append(un)
    return found


def _unit_in_text(unit_norm: str, hay_norm: str) -> bool:
    if unit_norm in hay_norm:
        return True
    compact = unit_norm.replace(" ", "").replace("-", "")
    if compact in hay_norm.replace(" ", "").replace("-", ""):
        return True
    if unit_norm == "wtper mille" and ("wt‰" in hay_norm or "wt per mille" in hay_norm or "per mille" in hay_norm):
        return True
    if unit_norm in ("c", "°c") and ("°c" in hay_norm or " c" in hay_norm or "celsius" in hay_norm):
        return True
    return False


# ---------------------------------------------------------------------------
# Trigger-word stem matching & polarity classification (DF2 / JD1-JD6)
# ---------------------------------------------------------------------------

def _stem_root(word: str) -> str:
    w = normalize_text(word)
    if len(w) <= 4:
        return w
    for suf in (
        "ations", "ation", "itions", "ition", "ising", "izing", "ating", "ated", "ates",
        "ments", "ment", "ness", "ical", "etic", "atic", "ions", "ion", "ing", "ied", "ies", "ed", "es", "s",
    ):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def verb_matches_sentence(verb: str, sentence: str, lexicon: dict[str, Any]) -> tuple[bool, str]:
    """Check if `verb` matches `sentence` verbatim OR via morphological stem/lemma family (JD1)."""
    if not verb.strip():
        return False, ""
    vn = normalize_text(verb)
    sn = normalize_text(sentence)

    # 1. Verbatim substring match
    if vn in sn:
        return True, vn

    # 2. Stem / morphological root match on each word of verb phrase (e.g. "activates" <-> "activation")
    v_words = [w for w in re.findall(r"[a-z0-9\u4e00-\u9fff]+", vn) if len(w) >= 3 and w not in ("the", "and", "may", "can")]
    if v_words:
        all_hit = True
        matched_parts: list[str] = []
        for vw in v_words:
            root = _stem_root(vw)
            if vw in sn or (len(root) >= 4 and root in sn):
                matched_parts.append(root)
            else:
                # Check if verb & sentence share a polarity stem family (e.g. "inhibits" vs "inhibited")
                found_stem = False
                for stems in lexicon.get("polarity_stems", {}).values():
                    for st in stems:
                        if len(st) >= 4 and vw.startswith(st) and st in sn:
                            matched_parts.append(st)
                            found_stem = True
                            break
                    if found_stem:
                        break
                if not found_stem:
                    all_hit = False
                    break
        if all_hit and matched_parts:
            return True, " ".join(matched_parts)

    return False, ""


def classify_verb_polarity(verb: str, lexicon: dict[str, Any]) -> set[str]:
    """Return matching polarity classes from lexicon ('positive','negative','binding','conversion','containment')."""
    vn = normalize_text(verb)
    if not vn:
        return set()
    classes: set[str] = set()
    for cls, stems in lexicon.get("polarity_stems", {}).items():
        for st in stems:
            stn = normalize_text(st)
            if not stn:
                continue
            if " " in stn:
                if stn in vn:
                    classes.add(cls)
                    break
            else:
                if any(w.startswith(stn) or w == stn for w in re.findall(r"[a-z0-9\u4e00-\u9fff\-]+", vn)):
                    classes.add(cls)
                    break
    return classes


def _has_ok(edge: EdgeSpec, tag: str) -> bool:
    """Return True if `tag` is listed in `edge.ok` (supports single or comma/space-separated tags)."""
    raw = (edge.ok or "").strip().lower()
    if not raw:
        return False
    return tag.lower() in {t.strip() for t in re.split(r"[,;\s/|]+", raw) if t.strip()}


_RNAI_CTRL_STEMS = {
    "scr", "scramble", "scrambled", "ctrl", "control", "nt", "nc", "neg",
    "gfp", "egfp", "rfp", "luc", "lacz", "con", "veh", "mock", "ns", "empty", "vec", "vector", "rna", "rnas",
}
_RNAI_ENGLISH_SKIP = {
    "signal", "signals", "signaling", "signalling", "similar", "similarly", "single", "simple", "simply",
    "sites", "site", "shift", "shifts", "shifted", "short", "shorter", "shortest", "shown", "shows", "show",
    "showing", "showed", "shuttle", "share", "shared", "sharp", "shape", "shaped", "sheet", "sheets",
    "shell", "shells", "shock", "should", "shallow", "shield", "shed", "shunt", "shear", "shake", "shine",
    "shoot", "shot", "shut", "sham", "silencing", "silence", "silenced", "size", "sizes", "side", "sides",
    "since", "sixth", "six", "sink", "sieve", "significant", "significantly", "sigma", "simultaneous",
    "simultaneously", "silico", "silicate", "silicon", "silicone", "silica", "silver", "silac", "sialic",
    "silane", "silk", "silt", "sibling", "sick", "siderophore", "signature", "signatures", "simulate",
    "simulated", "simulation", "situation", "situ", "sine", "sin", "sirt", "sirt1", "sirt2", "sirt3",
    "sirt6", "shp1", "shp2", "shh", "sh2", "sh3", "sio2",
}
_RNAI_ENGLISH_SUFFIX_RE = re.compile(r"(?:ly|ing|ed|tion|sion|ment|ness|ity|ous|ive|able|ible|est|ate|ize|ise)$")
_RNAI_CTRL_PREFIXES = ("scr", "ctrl", "control", "nt", "nc", "neg", "gfp", "luc", "con", "veh", "mock")
_RNAI_GENERIC_RE = re.compile(r"^rna(?:[-_]?(?:\d+|ctrl|nc|scr\w*|nt|neg|con\w*|gfp|luc|mock|veh\w*))?$")
_CASE_RNAI_RE = re.compile(r"(?<![A-Za-z0-9])(?:sh|si)[-_]?([A-Z0-9][A-Za-z0-9αβγδ\-_/]{1,15})(?![A-Za-z0-9])")
_LOWER_RNAI_RE = re.compile(r"(?<![a-z0-9])(?:sh|si)[-_]?([a-z0-9αβγδ\-_/]{2,16})(?![a-z0-9])")


def _is_rnai_ctrl_stem(stem_l: str) -> bool:
    if stem_l in _RNAI_CTRL_STEMS or _RNAI_GENERIC_RE.match(stem_l):
        return True
    if stem_l.startswith(("scramb", "control", "mock", "vehic")):
        return True
    for p in _RNAI_CTRL_PREFIXES:
        if stem_l.startswith(p) and (len(stem_l) == len(p) or not stem_l[len(p)].isalpha()):
            return True
    return False


def _find_rnai_matches(text_norm: str, text_raw: Optional[str] = None) -> list[tuple[int, str, str]]:
    """Find genuine sh<Gene>/si<Gene> RNAi shorthands without false-firing on SILAC/SIRT1/SHP2/showed/shCtrl-1."""
    out: list[tuple[int, str, str]] = []
    use_case_sensitive = bool(text_raw and any("A" <= ch <= "Z" for ch in text_raw))
    if use_case_sensitive and text_raw is not None:
        norm_s = text_norm or ""
        for m in _CASE_RNAI_RE.finditer(text_raw):
            full_l = m.group(0).lower()
            stem_l = m.group(1).lower()
            if full_l in _RNAI_ENGLISH_SKIP or _is_rnai_ctrl_stem(stem_l):
                continue
            n_pos = norm_s.find(normalize_text(full_l)) if norm_s else -1
            out.append((n_pos if n_pos >= 0 else m.start(), full_l, stem_l))
        return out
    src = text_norm or ""
    for m in _LOWER_RNAI_RE.finditer(src):
        full_l = m.group(0)
        stem_l = m.group(1)
        if full_l in _RNAI_ENGLISH_SKIP or _is_rnai_ctrl_stem(stem_l):
            continue
        has_digit = any(ch.isdigit() for ch in stem_l)
        if not has_digit and (_RNAI_ENGLISH_SUFFIX_RE.search(full_l) or len(full_l) >= 7):
            continue
        out.append((m.start(), full_l, stem_l))
    return out


def _detect_perturbation_kind(
    sentence_norm: str,
    lexicon: dict[str, Any],
    src_node: Optional[NodeSpec] = None,
    sentence_raw: Optional[str] = None,
) -> Optional[str]:
    """Return 'loss', 'gain', or None using word-boundary cue matching & nearest cue distance to `src_node`."""
    src_tokens: list[str] = []
    if src_node is not None:
        primary_label = re.sub(r"\([^)]*\)", " ", src_node.label).strip() or src_node.label
        src_tokens = _extract_label_entities(primary_label, src_node.aka)[:2]
    src_positions: list[int] = []
    for tok in src_tokens:
        start = 0
        while True:
            idx = sentence_norm.find(tok, start)
            if idx < 0:
                break
            src_positions.append(idx)
            start = idx + max(1, len(tok))

    def _nearest_cue_dist(cue_norm: str) -> Optional[int]:
        if not cue_norm:
            return None
        if cue_norm == "crispr":
            hits = [m.start() for m in re.finditer(r"(?<![a-z0-9])crispr(?:i|[- /]?cas9)?(?![a-z0-9])", sentence_norm)]
        elif cue_norm.isascii():
            # Word-boundary guarded match (trailing '-' prefixes require start boundary; singular nouns allow plural 's')
            if cue_norm.endswith("-"):
                hits = [m.start() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(cue_norm)}", sentence_norm)]
            else:
                pl = "" if (cue_norm == "null" or cue_norm.endswith(("s", "of", "ed", "ing"))) else "s?"
                hits = [m.start() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(cue_norm)}{pl}(?![a-z0-9])", sentence_norm)]
        else:
            hits = []
            pos = sentence_norm.find(cue_norm)
            while pos >= 0:
                hits.append(pos)
                pos = sentence_norm.find(cue_norm, pos + max(1, len(cue_norm)))
        if not hits:
            return None
        if not src_positions:
            return min(hits)
        dists = [abs(pos - sp) for pos in hits for sp in src_positions if abs(pos - sp) <= 85]
        return min(dists) if dists else None

    loss_dists: list[int] = []
    for cue in lexicon.get("perturbation_loss_cues", []):
        d = _nearest_cue_dist(normalize_text(cue))
        if d is not None:
            loss_dists.append(d)
    for pos_r, _full_r, stem_r in _find_rnai_matches(sentence_norm, sentence_raw):
        if not src_positions:
            loss_dists.append(pos_r)
        elif any(stem_r == t or t in stem_r or stem_r in t for t in src_tokens):
            loss_dists.append(0)
        else:
            ds = [abs(pos_r - sp) for sp in src_positions if abs(pos_r - sp) <= 85]
            if ds:
                loss_dists.append(min(ds))

    gain_dists: list[int] = []
    for cue in lexicon.get("perturbation_gain_cues", []):
        d = _nearest_cue_dist(normalize_text(cue))
        if d is not None:
            gain_dists.append(d)

    if loss_dists and gain_dists:
        return "loss" if min(loss_dists) <= min(gain_dists) else "gain"
    if loss_dists:
        return "loss"
    if gain_dists:
        return "gain"
    return None


def _detect_negation_near_verb(sentence_norm: str, verb_norm: str, lexicon: dict[str, Any]) -> Optional[str]:
    """Check if a negation cue stands within ~60 chars of the trigger word in sentence_norm."""
    pos = sentence_norm.find(_stem_root(verb_norm)) if verb_norm else -1
    window = sentence_norm[max(0, pos - 60) : pos + 60] if pos >= 0 else sentence_norm
    for cue in lexicon.get("negation_cues", []):
        cn = normalize_text(cue)
        if re.search(rf"(?<!\w){re.escape(cn)}(?!\w)" if cn.isascii() else re.escape(cn), window):
            return cue
    return None


def _detect_hedge(sentence_norm: str, lexicon: dict[str, Any], verb_norm: str = "") -> Optional[str]:
    """Detect epistemic hedge cues near the trigger verb (75-char window when verb located)."""
    pos = sentence_norm.find(_stem_root(verb_norm)) if verb_norm else -1
    window = sentence_norm[max(0, pos - 75) : pos + 75] if pos >= 0 else sentence_norm
    for cue in lexicon.get("hedge_cues", []):
        cn = normalize_text(cue)
        if not cn:
            continue
        if cn.isascii():
            if re.search(rf"(?<!\w){re.escape(cn)}", window):
                return cue.strip()
        elif cn in window:
            return cue.strip()
    return None


def _entity_pos_in_sentence(node: Optional[NodeSpec], sentence_norm: str) -> int:
    if node is None:
        return -1
    cands = _extract_label_entities(node.label, node.aka)
    # Prefer the primary short identifier (first token, e.g. "ampk", "phf2", "cdh1")
    positions = []
    for c in cands[:3]:
        p = sentence_norm.find(c)
        if p >= 0:
            positions.append(p)
    return min(positions) if positions else -1


def _detect_direction_conflict(
    edge: EdgeSpec,
    src_node: Optional[NodeSpec],
    dst_node: Optional[NodeSpec],
    sentence_norm: str,
    lexicon: dict[str, Any],
) -> Optional[str]:
    """Check passive voice & '-induced'/'by <agent>' order contradictions within a single sentence (JD3)."""
    if edge.op in ("--", "<->"):
        return None
    s_pos = _entity_pos_in_sentence(src_node, sentence_norm)
    d_pos = _entity_pos_in_sentence(dst_node, sentence_norm)
    if s_pos < 0 or d_pos < 0 or s_pos == d_pos:
        return None

    clause_break = re.compile(r"(?:;|\.\s|\bwhile\b|\bwhereas\b|\balthough\b|\bhowever\b)")

    # 1. Explicit passive construction ("X is inhibited/activated/phosphorylated by Y"):
    #    SUBJECT (before cue) is TARGET and AGENT (shortly after 'by') is SOURCE within the same clause.
    for pat in lexicon.get("passive_patterns", []):
        for m in re.finditer(pat, sentence_norm):
            cue_pos = m.start()
            if s_pos < cue_pos < d_pos:
                between_sd = sentence_norm[s_pos:d_pos]
                if clause_break.search(between_sd):
                    continue
                if (cue_pos - s_pos) <= 95 and (d_pos - m.end()) <= 55:
                    return f"passive voice '{m.group(0)}' places source '{edge.src}' as passive target of '{edge.dst}'"

    # 2. Hyphenated agent modifier ("Y-induced X", "Y-mediated X"):
    #    AGENT (immediately before '-induced') is SOURCE and HEAD (after) is TARGET.
    for pat in lexicon.get("agent_modifier_patterns", []):
        for m in re.finditer(pat, sentence_norm):
            cue_pos = m.start()
            # If drawn dst appears immediately before '-induced' and drawn src appears after it,
            # the sentence says `dst-induced src` -> true direction is dst -> src!
            if d_pos < cue_pos < s_pos and (cue_pos - d_pos) <= 24:
                return f"agent modifier '{m.group(0)}' places '{edge.dst}' as agent acting on '{edge.src}'"

    # 3. Simple active-voice subject-verb-object reversal ("<dst> <verb> <src>" without passive auxiliary, 'by', or 'from'):
    if edge.verb.strip() and edge.basis not in ("perturbation", "figure", "workorder"):
        v_root = _stem_root(edge.verb.strip().split()[0])
        if len(v_root) >= 4:
            for vm in re.finditer(rf"(?<![a-z]){re.escape(v_root)}[a-z]{{0,7}}(?![a-z])", sentence_norm):
                v_pos = vm.start()
                if d_pos < v_pos < s_pos and (s_pos - d_pos) <= 95:
                    between_ds = sentence_norm[d_pos:s_pos]
                    if clause_break.search(between_ds):
                        continue
                    before_v = sentence_norm[d_pos:v_pos]
                    after_v = sentence_norm[vm.end() : s_pos]
                    # Skip passive voice ("<dst> is <verb> by <src>") or extraction/flow ("<dst> extracts/receives X from <src>")
                    if re.search(r"\b(?:is|are|was|were|be|been|being)\b", before_v):
                        continue
                    if re.search(r"\b(?:by|from)\b", after_v):
                        continue
                    # Ensure active verb form (not bare past participle preceded by preposition)
                    v_word = vm.group(0)
                    if not re.search(r"(?:of|for|in|at|with)\s+$", before_v):
                        return (
                            f"active voice '{v_word}' places '{edge.dst}' as subject acting on '{edge.src}' (reversed direction)"
                        )
    return None


# ---------------------------------------------------------------------------
# Full ledger provenance + judgement audit
# ---------------------------------------------------------------------------

def _check_claim_cooccurrence(
    claim_text: str,
    cited_units: list[EvidenceUnit],
    all_units: list[EvidenceUnit],
    unit_map: dict[str, EvidenceUnit],
    calc_nums: set[str],
) -> Optional[str]:
    """Verify PR5: quantitative values + conditions inside one claim clause co-occur in the same single evidence record."""
    if not claim_text:
        return None
    def _all_in_text(nums: list[str], txt: str) -> bool:
        return all(_number_in_text(n, txt) for n in nums)

    for clause in re.split(r"[;；]", claim_text):
        clause_s = clause.strip()
        if not clause_s:
            continue
        raw_nums = _extract_numbers(clause_s)
        # Keep unique non-calc quantitative tokens inside one clause
        uniq_nums: list[str] = []
        for n in raw_nums:
            if n in calc_nums:
                continue
            if n not in uniq_nums:
                uniq_nums.append(n)
        if len(uniq_nums) < 2:
            continue

        # 1. Check each cited single unit (sentence, table row, or workorder item — never concatenate adjacent sentences)
        if any(_all_in_text(uniq_nums, u.text) for u in cited_units):
            continue

        # 2. Check all single units (sentences / table rows / JSON fields) in the material corpus
        found_anywhere = False
        for u in all_units:
            if u.kind == "table_cell":
                continue
            if _all_in_text(uniq_nums, u.text):
                found_anywhere = True
                break
        if found_anywhere:
            continue

        # 3. No single sentence or table row pairs these values -> build exact diagnostic naming actual peers!
        anchor = uniq_nums[0]
        peers_seen: list[str] = []
        anchor_uid = ""
        for u in all_units:
            if u.kind == "table_cell":
                continue
            if _number_in_text(anchor, u.text):
                if not anchor_uid:
                    anchor_uid = u.id
                for other_n in _extract_numbers(u.text):
                    if other_n != anchor and other_n not in peers_seen:
                        peers_seen.append(other_n)
                if len(peers_seen) >= 5:
                    break
        hint = f" ({anchor} co-occurs with {peers_seen[:4]} in {anchor_uid})" if anchor_uid and peers_seen else ""
        return f"condition/value mismatch: {uniq_nums} in {clause_s!r} do not co-occur in any single sentence or table row{hint}"
    return None


def audit_ledger_evidence(
    ledger: Ledger,
    units: list[EvidenceUnit],
    lexicon: Optional[dict[str, Any]] = None,
    verified_calc_numbers: Optional[set[str]] = None,
) -> EvidenceAudit:
    """Run PR1-PR5, JD1-JD6, and RL1-RL2 across every group, node, and edge in `ledger`."""
    lex = lexicon or load_lexicon()
    calc_nums = set(verified_calc_numbers or set())
    unit_map = {u.id: u for u in units}
    all_raw_text = "\n".join(u.text for u in units)
    all_norm_text = normalize_text(all_raw_text)
    nmap = ledger.node_map()

    audit = EvidenceAudit()
    pr_fails: dict[str, list[str]] = {"PR1": [], "PR2": [], "PR3": [], "PR4": [], "PR5": []}
    jd_fails: dict[str, list[str]] = {f"JD{i}": [] for i in range(1, 7)}
    jd_warns: dict[str, list[str]] = {f"JD{i}": [] for i in range(1, 7)}
    rl_fails: dict[str, list[str]] = {"RL1": [], "RL2": []}

    def check_entity_provenance(
        elem_id: str,
        label: str,
        aka: str,
        sources: list[str],
        line_no: int,
        is_group: bool = False,
    ) -> str:
        if not sources:
            audit.attention.append(AttentionItem(
                "PR1", line_no, elem_id, "fail",
                f"{elem_id} has no @source citation",
                resolution="Add @<unit_id> from brief.md or remove line",
            ))
            pr_fails["PR1"].append(f"L{line_no} {elem_id}: missing citation")
            return "none"

        found_ids, missing_ids = _expand_source_ids(sources, unit_map)
        if missing_ids:
            audit.attention.append(AttentionItem(
                "PR1", line_no, elem_id, "fail",
                f"{elem_id} cites nonexistent unit id(s): {', '.join(missing_ids)}",
                resolution="Replace with valid unit id from brief.md or `fig.py find`",
            ))
            pr_fails["PR1"].append(f"L{line_no} {elem_id}: missing id {missing_ids}")
            return "none"

        cited_units = [unit_map[uid] for uid in found_ids]
        expanded_units = list(cited_units)
        for uid in found_ids:
            expanded_units.extend(_neighbor_units(uid, unit_map))
        cited_raw = " ".join(u.text for u in expanded_units)
        cited_norm = normalize_text(cited_raw)

        # PR2: names in materials (strict fail on fabricated technical IDs or fully ungrounded labels;
        # soft weak+confirmation when at least one substantive term IS grounded and only a prose gloss differs)
        typed_ents = _extract_label_entities_typed(label, aka)
        ents = [e for e, _ in typed_ents]
        matched_ents = [(e, is_tech) for e, is_tech in typed_ents if _term_in_text(e, all_norm_text, allow_stem=(not is_tech))]
        missing_ents = [(e, is_tech) for e, is_tech in typed_ents if not _term_in_text(e, all_norm_text, allow_stem=(not is_tech))]
        missing_tech = [e for e, is_tech in missing_ents if is_tech]
        missing_prose = [e for e, is_tech in missing_ents if not is_tech]
        has_grounded_anchor = bool(matched_ents)
        soft_gloss_warn = False

        if missing_tech or (missing_prose and not has_grounded_anchor):
            missing_names = [e for e, _ in missing_ents]
            audit.attention.append(AttentionItem(
                "PR2", line_no, elem_id, "fail",
                f"{elem_id} label contains term(s) absent from all materials: {', '.join(missing_names)}",
                sentence=cited_units[0].text,
                resolution="Use exact term from materials or delete out-of-material claim",
            ))
            pr_fails["PR2"].append(f"L{line_no} {elem_id}: {missing_names}")
            return "none"
        elif missing_prose and has_grounded_anchor:
            soft_gloss_warn = True
            audit.human_confirmation.append({
                "element_id": elem_id,
                "line_no": line_no,
                "reason": f"PR2 gloss review: primary ID grounded, non-verbatim gloss word(s) {missing_prose}",
                "sources": found_ids,
            })

        # PR3: numbers in materials (or DT6-verified derived calc values)
        nums = _extract_numbers(label)
        missing_nums = [n for n in nums if (n not in calc_nums and not _number_in_text(n, all_raw_text))]
        if missing_nums:
            audit.attention.append(AttentionItem(
                "PR3", line_no, elem_id, "fail",
                f"{elem_id} label contains number(s) absent from all materials: {', '.join(missing_nums)}",
                sentence=cited_units[0].text,
                resolution="Verify number against source PDF/CSV/XLSX or declare verified `calc` line",
            ))
            pr_fails["PR3"].append(f"L{line_no} {elem_id}: {missing_nums}")
            return "none"

        # PR4: units in materials
        u_toks = _extract_units(label)
        missing_units = [ut for ut in u_toks if not _unit_in_text(ut, all_norm_text)]
        if missing_units:
            audit.attention.append(AttentionItem(
                "PR4", line_no, elem_id, "fail",
                f"{elem_id} label contains unit(s) absent from all materials: {', '.join(missing_units)}",
                sentence=cited_units[0].text,
                resolution="Use exact unit from source materials",
            ))
            pr_fails["PR4"].append(f"L{line_no} {elem_id}: {missing_units}")
            return "none"

        # PR5: claim-level number & condition co-occurrence (prevents swapped-condition false claims)
        co_err = _check_claim_cooccurrence(label, cited_units, units, unit_map, calc_nums)
        if co_err:
            audit.attention.append(AttentionItem(
                "PR5", line_no, elem_id, "fail",
                f"{elem_id}: {co_err}",
                sentence=cited_units[0].text,
                resolution="Match value, unit, and operating condition from the SAME source sentence or table row",
            ))
            pr_fails["PR5"].append(f"L{line_no} {elem_id}: {co_err}")
            return "none"

        if soft_gloss_warn:
            return "weak"

        # Grade strong vs weak: strong if primary entity appears in cited unit (or neighbor)
        if not ents or any(_term_in_text(e, cited_norm) for e in ents):
            return "strong"
        audit.human_confirmation.append({
            "element_id": elem_id,
            "line_no": line_no,
            "reason": "weak_evidence: label terms exist in materials but not in the cited unit",
            "sources": found_ids,
        })
        return "weak"

    # 1. Audit groups
    for g in ledger.groups:
        strength = check_entity_provenance(g.id, g.label, "", g.sources, g.line_no, is_group=True)
        audit.element_strength[g.id] = strength
        if strength == "none":
            audit.dropped_group_ids.add(g.id)

    # 2. Audit nodes
    for n in ledger.nodes:
        strength = check_entity_provenance(n.id, n.label, n.aka, n.sources, n.line_no, is_group=False)
        audit.element_strength[n.id] = strength
        if strength == "none":
            audit.dropped_node_ids.add(n.id)

    # 3. Audit edges: PR1-PR4 + RL1-RL2 + JD1-JD6
    for e in ledger.edges:
        if e.op not in EDGE_OPERATORS:
            rl_fails["RL1"].append(f"L{e.line_no} {e.id}: invalid operator {e.op!r}")
            audit.dropped_edge_ids.add(e.id)
            continue

        if not e.sources:
            audit.attention.append(AttentionItem(
                "PR1", e.line_no, e.id, "fail",
                f"Edge {e.src} {e.op} {e.dst} has no @source citation",
                resolution="Cite sentence id(s) after @ or convert to `gap missing`",
            ))
            pr_fails["PR1"].append(f"L{e.line_no} {e.id}: missing citation")
            audit.element_strength[e.id] = "none"
            audit.dropped_edge_ids.add(e.id)
            continue

        found_ids, missing_ids = _expand_source_ids(e.sources, unit_map)
        if missing_ids:
            audit.attention.append(AttentionItem(
                "PR1", e.line_no, e.id, "fail",
                f"Edge {e.src} {e.op} {e.dst} cites nonexistent unit id(s): {', '.join(missing_ids)}",
                resolution="Replace with valid unit id from brief.md",
            ))
            pr_fails["PR1"].append(f"L{e.line_no} {e.id}: missing id {missing_ids}")
            audit.element_strength[e.id] = "none"
            audit.dropped_edge_ids.add(e.id)
            continue

        cited_units = [unit_map[uid] for uid in found_ids]
        expanded_units = list(cited_units)
        for uid in found_ids:
            expanded_units.extend(_neighbor_units(uid, unit_map))
        cited_raw = " ".join(u.text for u in cited_units)
        expanded_raw = " ".join(u.text for u in expanded_units)
        expanded_norm = normalize_text(expanded_raw)
        cited_norm = normalize_text(cited_raw)

        # Check cond= numbers and units against materials (PR3, PR4)
        if e.cond:
            bad_c_nums = [n for n in _extract_numbers(e.cond) if not _number_in_text(n, all_raw_text)]
            if bad_c_nums:
                audit.attention.append(AttentionItem(
                    "PR3", e.line_no, e.id, "fail",
                    f"Edge {e.id} cond={e.cond!r} contains out-of-material number(s): {bad_c_nums}",
                    sentence=cited_raw,
                    resolution="Use exact condition numbers from materials",
                ))
                pr_fails["PR3"].append(f"L{e.line_no} {e.id} cond: {bad_c_nums}")
                audit.element_strength[e.id] = "none"
                audit.dropped_edge_ids.add(e.id)
                continue
            bad_c_units = [ut for ut in _extract_units(e.cond) if not _unit_in_text(ut, all_norm_text)]
            if bad_c_units:
                audit.attention.append(AttentionItem(
                    "PR4", e.line_no, e.id, "fail",
                    f"Edge {e.id} cond={e.cond!r} contains out-of-material unit(s): {bad_c_units}",
                    sentence=cited_raw,
                    resolution="Use exact condition units from materials",
                ))
                pr_fails["PR4"].append(f"L{e.line_no} {e.id} cond: {bad_c_units}")
                audit.element_strength[e.id] = "none"
                audit.dropped_edge_ids.add(e.id)
                continue
            co_c_err = _check_claim_cooccurrence(e.cond, cited_units, units, unit_map, calc_nums)
            if co_c_err:
                audit.attention.append(AttentionItem(
                    "PR5", e.line_no, e.id, "fail",
                    f"Edge {e.id} cond={e.cond!r}: {co_c_err}",
                    sentence=cited_raw,
                    resolution="Pair value and condition from the SAME source sentence or table row",
                ))
                pr_fails["PR5"].append(f"L{e.line_no} {e.id} cond: {co_c_err}")
                audit.element_strength[e.id] = "none"
                audit.dropped_edge_ids.add(e.id)
                continue

        # RL2: containment must NEVER be drawn as an edge
        pols = classify_verb_polarity(e.verb, lex)
        if "containment" in pols:
            msg = f"Edge {e.src} {e.op} {e.dst} uses containment verb {e.verb!r}; containment must use `in=<group>`"
            audit.attention.append(AttentionItem(
                "RL2", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                resolution="Remove edge and nest member via `in=<group_id>` with membership source",
            ))
            rl_fails["RL2"].append(f"L{e.line_no} {e.id}: {e.verb!r}")
            audit.dropped_edge_ids.add(e.id)
            continue

        # Record uncertainty for hedged & perturbation relations (design.md Reading protocol)
        if e.basis == "hedged" or e.op == "..>":
            audit.uncertainty.append({
                "element_id": e.id,
                "kind": "hedged",
                "relation": f"{e.src} {e.op} {e.dst}",
                "note": e.why or f"Hedged relation (verb={e.verb!r})",
                "sources": found_ids,
            })
        elif e.basis == "perturbation":
            audit.uncertainty.append({
                "element_id": e.id,
                "kind": "perturbation_inferred",
                "relation": f"{e.src} {e.op} {e.dst}",
                "note": e.why or "Inferred from perturbation experiment",
                "sources": found_ids,
            })

        # JD1: Trigger word present in cited sentence (verbatim or stem/lemma family)
        verb_ok, _ = verb_matches_sentence(e.verb, cited_raw, lex)
        if not verb_ok and e.basis not in ("figure", "workorder"):
            # Try expanded neighbor window before failing
            verb_nb_ok, _ = verb_matches_sentence(e.verb, " ".join(u.text for u in expanded_units), lex)
            if not verb_nb_ok:
                msg = (
                    f"Edge {e.src} {e.op} {e.dst}: missing verb="
                    if not e.verb.strip()
                    else f"Edge {e.src} {e.op} {e.dst}: trigger verb {e.verb!r} not found in cited sentence(s)"
                )
                audit.attention.append(AttentionItem(
                    "JD1", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Set verb=\"<word>\" copied from cited sentence",
                ))
                jd_fails["JD1"].append(f"L{e.line_no} {e.id}: verb={e.verb!r}")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD1: {msg}"})

        # JD2: Sign / polarity vs operator across ->, -|, =>, -- (with perturbation loss reversal!)
        pert_kind = _detect_perturbation_kind(cited_norm, lex, src_node=nmap.get(e.src), sentence_raw=cited_raw)
        if e.op in ("->", "-|", "=>", "--") and e.verb.strip():
            if not pols:
                if e.op in ("->", "-|"):
                    msg = f"Edge {e.src} {e.op} {e.dst}: verb {e.verb!r} not in relation lexicon; sign unverified"
                    audit.attention.append(AttentionItem(
                        "JD2", e.line_no, e.id, "warn", msg, sentence=cited_raw,
                        resolution="Confirm sign or use a standard trigger word from sentence",
                    ))
                    jd_warns["JD2"].append(f"L{e.line_no} {e.id}: unknown verb {e.verb!r}")
                    audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD2 warn: {msg}"})
            else:
                expected_op: Optional[str] = None
                if e.op in ("->", "-|"):
                    if "positive" in pols and "negative" not in pols:
                        expected_op = "-|" if (e.basis == "perturbation" and pert_kind == "loss") else "->"
                    elif "negative" in pols and "positive" not in pols:
                        expected_op = "->" if (e.basis == "perturbation" and pert_kind == "loss") else "-|"
                    elif "binding" in pols and "positive" not in pols and "negative" not in pols and "conversion" not in pols:
                        expected_op = "--"
                elif e.op == "=>":
                    if "negative" in pols and "conversion" not in pols and "positive" not in pols:
                        expected_op = "-|"
                elif e.op == "--":
                    if "binding" not in pols and "positive" in pols and "negative" not in pols:
                        expected_op = "->"
                    elif "binding" not in pols and "negative" in pols and "positive" not in pols:
                        expected_op = "-|"

                if e.op in ("->", "-|") and "positive" in pols and "negative" in pols:
                    msg = f"Edge {e.src} {e.op} {e.dst}: verb {e.verb!r} has ambiguous polarity; sign unverified"
                    audit.attention.append(AttentionItem(
                        "JD2", e.line_no, e.id, "warn", msg, sentence=cited_raw,
                        resolution="Use a specific trigger word or add ok=sign with why=\"...\"",
                    ))
                    jd_warns["JD2"].append(f"L{e.line_no} {e.id}: ambiguous verb {e.verb!r}")
                    audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD2 warn: {msg}"})
                elif expected_op is not None and e.op != expected_op:
                    if _has_ok(e, "sign") and e.why.strip():
                        audit.attention.append(AttentionItem(
                            "JD2", e.line_no, e.id, "resolved",
                            f"Sign override accepted for {e.src} {e.op} {e.dst} (verb={e.verb!r})",
                            sentence=cited_raw, decision=e.why,
                        ))
                        audit.resolved_decisions.append({
                            "check_id": "JD2", "element_id": e.id, "line_no": e.line_no,
                            "override": "ok=sign", "why": e.why, "sentence": cited_raw[:200],
                        })
                        audit.human_confirmation.append({
                            "element_id": e.id, "line_no": e.line_no,
                            "reason": f"JD2 overridden with ok=sign: {e.why}",
                        })
                    else:
                        hint = (
                            " (for basis=perturbation, set verb= to the OBSERVED change word in the sentence e.g. 'promotes'/'enhanced'/'raised', NOT the inferred verb; or use basis=direct)"
                            if (e.basis == "perturbation" and pert_kind == "loss")
                            else ""
                        )
                        msg = (
                            f"Edge {e.src} {e.op} {e.dst}: verb {e.verb!r} (basis={e.basis}, pert={pert_kind}) "
                            f"expects '{expected_op}' instead of '{e.op}'{hint}"
                        )
                        audit.attention.append(AttentionItem(
                            "JD2", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                            resolution=f"Change operator to '{expected_op}' or add ok=sign with why=\"...\"",
                        ))
                        jd_fails["JD2"].append(f"L{e.line_no} {e.id}: {msg}")
                        audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD2: {msg}"})

        # JD3: Direction / passive voice conflict (evaluate per cited sentence, never across sentence boundaries)
        dir_conflict = None
        for cu in cited_units:
            dir_conflict = _detect_direction_conflict(e, nmap.get(e.src), nmap.get(e.dst), normalize_text(cu.text), lex)
            if dir_conflict:
                break
        if dir_conflict:
            if _has_ok(e, "direction") and e.why.strip():
                audit.attention.append(AttentionItem(
                    "JD3", e.line_no, e.id, "resolved",
                    f"Direction override accepted for {e.src} {e.op} {e.dst}",
                    sentence=cited_raw, decision=e.why,
                ))
                audit.resolved_decisions.append({
                    "check_id": "JD3", "element_id": e.id, "line_no": e.line_no,
                    "override": "ok=direction", "why": e.why, "sentence": cited_raw[:200],
                })
                audit.human_confirmation.append({
                    "element_id": e.id, "line_no": e.line_no,
                    "reason": f"JD3 overridden with ok=direction: {e.why}",
                })
            else:
                audit.attention.append(AttentionItem(
                    "JD3", e.line_no, e.id, "fail", dir_conflict, sentence=cited_raw,
                    resolution=f"Swap endpoints to `{e.dst} {e.op} {e.src}` or add ok=direction with why=\"...\"",
                ))
                jd_fails["JD3"].append(f"L{e.line_no} {e.id}: {dir_conflict}")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD3: {dir_conflict}"})

        # JD4: Negation near trigger word
        neg_cue = _detect_negation_near_verb(cited_norm, e.verb, lex)
        if neg_cue:
            if _has_ok(e, "negation") and e.why.strip():
                audit.attention.append(AttentionItem(
                    "JD4", e.line_no, e.id, "resolved",
                    f"Negation override accepted for {e.id} (cue={neg_cue!r})",
                    sentence=cited_raw, decision=e.why,
                ))
                audit.resolved_decisions.append({
                    "check_id": "JD4", "element_id": e.id, "line_no": e.line_no,
                    "override": "ok=negation", "why": e.why, "sentence": cited_raw[:200],
                })
                audit.human_confirmation.append({
                    "element_id": e.id, "line_no": e.line_no,
                    "reason": f"JD4 overridden with ok=negation: {e.why}",
                })
            else:
                msg = f"Edge {e.src} {e.op} {e.dst}: negation cue {neg_cue!r} stands near verb {e.verb!r}"
                audit.attention.append(AttentionItem(
                    "JD4", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Remove negated relation or add ok=negation with why=\"...\"",
                ))
                jd_fails["JD4"].append(f"L{e.line_no} {e.id}: {neg_cue!r}")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD4: {msg}"})

        # JD5: Hedge word present near trigger verb when basis != hedged
        hedge_cue = _detect_hedge(cited_norm, lex, verb_norm=e.verb)
        if hedge_cue and e.basis != "hedged" and e.op != "..>":
            if _has_ok(e, "hedge") and e.why.strip():
                audit.attention.append(AttentionItem(
                    "JD5", e.line_no, e.id, "resolved",
                    f"Hedge override accepted for {e.id} (cue={hedge_cue!r})",
                    sentence=cited_raw, decision=e.why,
                ))
                audit.resolved_decisions.append({
                    "check_id": "JD5", "element_id": e.id, "line_no": e.line_no,
                    "override": "ok=hedge", "why": e.why, "sentence": cited_raw[:200],
                })
            else:
                msg = f"Edge {e.src} {e.op} {e.dst}: hedge cue {hedge_cue!r} found but basis={e.basis!r} (not hedged)"
                audit.attention.append(AttentionItem(
                    "JD5", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Set basis=hedged (and operator ..>) or add ok=hedge with why=\"...\"",
                ))
                jd_fails["JD5"].append(f"L{e.line_no} {e.id}: {hedge_cue!r}")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD5: {msg}"})

        # JD6: Perturbation cue with basis=direct, or basis=perturbation without naming what was perturbed & measured outcome
        if e.basis == "perturbation":
            why_norm = normalize_text(e.why)
            pert_cues_all = [normalize_text(c) for c in (lex.get("perturbation_loss_cues", []) + lex.get("perturbation_gain_cues", []))]
            src_ents_p = _extract_label_entities(nmap[e.src].label, nmap[e.src].aka) if e.src in nmap else []
            dst_ents_p = _extract_label_entities(nmap[e.dst].label, nmap[e.dst].aka) if e.dst in nmap else []
            names_perturbed = bool(
                any(c in why_norm for c in pert_cues_all)
                or any(t in why_norm for t in src_ents_p)
                or any(w in why_norm for w in ("loss", "deplet", "delet", "knock", "inhibit", "overexpress", "mutant", "treat", "敲除", "敲低", "缺失", "过表达", "扰动"))
            )
            names_outcome = bool(
                any(t in why_norm for t in dst_ents_p)
                or any(
                    w in why_norm
                    for w in (
                        "rais", "increas", "elevat", "enhanc", "promot", "aggravat", "induc",
                        "reduc", "decreas", "suppress", "inhibit", "abolish", "lower", "block", "restrain",
                        "level", "express", "activit", "product", "format", "metast",
                        "升高", "提高", "增加", "增强", "降低", "减少", "抑制", "表达", "活性",
                    )
                )
            )
            if len(why_norm) < 12 or not (names_perturbed and names_outcome):
                msg = (
                    f"Edge {e.src} {e.op} {e.dst}: basis=perturbation requires substantive why=\"...\" "
                    "naming both what was perturbed and what outcome was measured"
                )
                audit.attention.append(AttentionItem(
                    "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Set why=\"<what was perturbed> -> <measured outcome and direction>\"",
                ))
                jd_fails["JD6"].append(f"L{e.line_no} {e.id}: incomplete perturbation why")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})
            elif pert_kind is None and _detect_perturbation_kind(expanded_norm, lex, src_node=None, sentence_raw=expanded_raw) is None and not _has_ok(e, "perturbation"):
                msg = (
                    f"Edge {e.src} {e.op} {e.dst}: basis=perturbation declared but no perturbation cue found in cited sentence window"
                )
                audit.attention.append(AttentionItem(
                    "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Cite the actual perturbation experiment sentence or change basis=direct",
                ))
                jd_fails["JD6"].append(f"L{e.line_no} {e.id}: ungrounded basis=perturbation")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})
        elif pert_kind == "loss" and e.basis == "direct" and e.op in ("->", "-|"):
            # Only flag when source node is near a loss-of-function cue (avoid flagging e.g. "agonist" direct activation)
            if _has_ok(e, "perturbation") and e.why.strip():
                audit.attention.append(AttentionItem(
                    "JD6", e.line_no, e.id, "resolved",
                    f"Perturbation override accepted for {e.id}",
                    sentence=cited_raw, decision=e.why,
                ))
            else:
                msg = f"Edge {e.src} {e.op} {e.dst}: loss-of-function perturbation cue present but basis=direct"
                audit.attention.append(AttentionItem(
                    "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Set basis=perturbation with why=\"...\" and verify reversed sign",
                ))
                jd_fails["JD6"].append(f"L{e.line_no} {e.id}: loss cue with basis=direct")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})

        # Grade edge evidence strength (strong if both ends occur in expanded cited window; FAIL if neither endpoint appears!)
        src_ents = _extract_label_entities(nmap[e.src].label, nmap[e.src].aka) if e.src in nmap else []
        dst_ents = _extract_label_entities(nmap[e.dst].label, nmap[e.dst].aka) if e.dst in nmap else []
        src_hit = (not src_ents) or any(_term_in_text(t, expanded_norm) for t in src_ents)
        dst_hit = (not dst_ents) or any(_term_in_text(t, expanded_norm) for t in dst_ents)
        if src_hit and dst_hit:
            audit.element_strength[e.id] = "strong"
        elif (not src_hit) and (not dst_hit) and e.basis not in ("figure", "workorder"):
            msg = f"Edge {e.src} {e.op} {e.dst}: neither source nor target participant appears in cited sentence window"
            audit.attention.append(AttentionItem(
                "JD1", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                resolution="Cite the sentence that actually describes this relation between both participants",
            ))
            jd_fails["JD1"].append(f"L{e.line_no} {e.id}: participants absent from cited window")
            audit.element_strength[e.id] = "none"
        else:
            audit.element_strength[e.id] = "weak"
            audit.human_confirmation.append({
                "element_id": e.id,
                "line_no": e.line_no,
                "reason": "weak_evidence: cited sentence window holds only one endpoint of the relation",
                "sources": found_ids,
            })

    # Record ledger gaps in uncertainty too
    for gap in ledger.gaps:
        audit.uncertainty.append({
            "element_id": gap.about or f"gap-L{gap.line_no}",
            "kind": f"gap_{gap.kind}",
            "note": gap.note,
            "sources": list(gap.sources),
        })

    # Build structured compliance_checks for PR1-PR5, JD1-JD6, RL1-RL2
    for cid, target in (
        ("PR1", "cited sentence ids exist"),
        ("PR2", "label names found in materials"),
        ("PR3", "label and condition numbers found in materials"),
        ("PR4", "label and condition units found in materials"),
        ("PR5", "paired numbers and conditions co-occur in the same source record"),
    ):
        fails = pr_fails[cid]
        audit.compliance_checks.append({
            "id": cid, "target": target, "method": "evidence_unit_lookup",
            "expected": "0 violations",
            "observed": "ok" if not fails else "; ".join(fails[:5]),
            "verdict": "pass" if not fails else "fail",
        })

    for cid, target in (
        ("JD1", "trigger word present in cited sentence"),
        ("JD2", "relation polarity agrees with operator"),
        ("JD3", "direction agrees with sentence voice"),
        ("JD4", "no unresolved negation near trigger word"),
        ("JD5", "hedged statements marked basis=hedged"),
        ("JD6", "perturbation relations marked with why="),
    ):
        fails = jd_fails[cid]
        warns = jd_warns[cid]
        verdict = "fail" if fails else ("warn" if warns else "pass")
        obs = "; ".join(fails[:4]) if fails else ("; ".join(warns[:4]) if warns else "ok")
        audit.compliance_checks.append({
            "id": cid, "target": target, "method": "lexicon_judgement_check",
            "expected": "0 unresolved conflicts",
            "observed": obs,
            "verdict": verdict,
        })

    for cid, target in (
        ("RL1", "valid visual grammar operator"),
        ("RL2", "containment drawn as nesting not edge"),
    ):
        fails = rl_fails[cid]
        audit.compliance_checks.append({
            "id": cid, "target": target, "method": "relation_grammar_check",
            "expected": "0 violations",
            "observed": "ok" if not fails else "; ".join(fails[:4]),
            "verdict": "pass" if not fails else "fail",
        })

    return audit


def filter_drawable_ledger(ledger: Ledger, audit: EvidenceAudit) -> Ledger:
    """Return a copy of `ledger` with failed (`strength == 'none'` / RL2) items omitted (AC4)."""
    import copy

    out = copy.deepcopy(ledger)
    out.groups = [g for g in out.groups if g.id not in audit.dropped_group_ids]
    valid_gids = {g.id for g in out.groups}
    out.nodes = [n for n in out.nodes if n.id not in audit.dropped_node_ids]
    for n in out.nodes:
        if n.group and n.group not in valid_gids:
            n.group = None
    valid_nids = {n.id for n in out.nodes} | valid_gids
    out.edges = [
        e for e in out.edges
        if e.id not in audit.dropped_edge_ids and e.src in valid_nids and e.dst in valid_nids
    ]
    return out


# ---------------------------------------------------------------------------
# Ranked search (`fig.py find TERMS`) & evidence recall helper
# ---------------------------------------------------------------------------

def load_evidence_units(path: Path) -> list[EvidenceUnit]:
    """Load EvidenceUnit list from `/app/work/evidence_units.json`."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: list[EvidenceUnit] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("id"):
            out.append(EvidenceUnit(
                id=str(item["id"]),
                source_file=str(item.get("source_file", "")),
                kind=str(item.get("kind", "text")),
                locator=str(item.get("locator", "")),
                text=str(item.get("text", "")),
                page=int(item.get("page", 0) or 0),
                is_caption=bool(item.get("is_caption", False)),
                fig_ref=str(item.get("fig_ref", "")),
            ))
    return out


def find_units(units: list[EvidenceUnit], terms: list[str], limit: int = 15) -> list[tuple[float, EvidenceUnit]]:
    norm_terms = [normalize_text(t) for t in terms if t.strip()]
    if not norm_terms:
        return []
    scored: list[tuple[float, int, str, EvidenceUnit]] = []
    for u in units:
        un = normalize_text(u.text)
        hits = sum(1 for t in norm_terms if _term_in_text(t, un))
        if hits == 0:
            continue
        sc = hits * 10.0 + (3.0 if u.is_caption else 0.0) + (2.0 if u.page and u.page <= 5 else 0.0)
        if len(u.text) <= 280:
            sc += 2.0
        scored.append((sc, u.page, u.id, u))
    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    return [(sc, u) for sc, _, _, u in scored[:limit]]


def compute_evidence_recall(ranked_units: list[EvidenceUnit], gold_ledger: Ledger) -> float:
    ranked_ids = {u.id for u in ranked_units}
    total = 0
    hits = 0
    for e in gold_ledger.edges:
        doc_srcs = [s for s in e.sources if not s.startswith(("W:", "S:", "B:"))]
        if not doc_srcs:
            continue
        total += 1
        if any(s in ranked_ids for s in doc_srcs):
            hits += 1
    return (hits / total) if total > 0 else 1.0

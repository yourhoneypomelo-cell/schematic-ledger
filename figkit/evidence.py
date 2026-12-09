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
    "过滤", "筛选", "剔除", "标签", "迁移", "插补", "降维", "聚类", "特征", "对齐", "整合",
    "映射", "编码", "解码", "训练", "推理", "分类", "回归", "头基", "尾链", "试剂", "通道",
    "权重", "排序", "融合", "重建", "拼接", "聚合",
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
        m = re.match(r"^([A-Za-z0-9_-]+):r(\d+)-r(\d+)$", src)
        if m:
            pref, r1, r2 = m.group(1), int(m.group(2)), int(m.group(3))
            if r1 > r2:
                missing.append(src)
                continue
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
    # Contains digits alongside ASCII letters (gene/chemical/site codes; never CJK prose like 过滤1/阶段2)
    if any(ch.isdigit() for ch in t) and any(ch.isascii() and ch.isalpha() for ch in t):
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


def has_exact_numeric_token(num_str: str, hay_raw: str) -> bool:
    s = (num_str or "").strip().replace(",", "").replace("−", "-").replace("–", "-")
    if not s or not hay_raw: return False
    h = _strip_num_commas(hay_raw).replace("−", "-").replace("–", "-")
    p = rf"(?<![A-Za-z0-9.])-{re.escape(s[1:])}" if s.startswith("-") else rf"(?<![A-Za-z0-9.\-]){re.escape(s)}"
    u_sfx = r"(?:x|pp|nm|um|μm|mm|cm|mA|uA|μA|mV|kV|eV|meV|ms|min|hrs?|kg|mg|ug|μg|ng|mol|wt|at|[sVKgLMh])(?![A-Za-z0-9])"
    return bool(re.search(p + rf"(?![0-9]|\.\d|[eE][+-]?\d|(?!{u_sfx})[A-Za-z])", h, flags=re.I))


def _number_in_text(num_str: str, hay_raw: str) -> bool:
    if has_exact_numeric_token(num_str, hay_raw):
        return True
    hay_nc = _strip_num_commas(hay_raw)
    if re.search(rf"(?<!\d){re.escape(num_str)}(?!\d)", hay_nc):
        return True
    # Allow integer vs .0 match or 1-decimal rounding match for exact same number
    try:
        fv = float(num_str)
        if abs(fv - round(fv)) < 1e-6:
            iv = str(int(round(fv)))
            if has_exact_numeric_token(iv, hay_nc):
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

    # 2. Stem / morphological root match on each word of verb phrase (e.g. "activates" <-> "activation", CJK "磷酸化修饰" <-> "磷酸化")
    v_words = [w for w in re.findall(r"[a-z0-9\u4e00-\u9fff]+", vn) if (len(w) >= 3 or (len(w) >= 2 and re.search(r"[\u4e00-\u9fff]", w))) and w not in ("the", "and", "may", "can")]
    if v_words:
        all_hit = True
        matched_parts: list[str] = []
        for vw in v_words:
            root = _stem_root(vw)
            is_cjk = bool(re.search(r"[\u4e00-\u9fff]", vw))
            if vw in sn or (len(root) >= 4 and root in sn) or (is_cjk and len(vw) >= 3 and any(vw[:k] in sn for k in range(min(4, len(vw)), 1, -1))):
                matched_parts.append(root)
            else:
                # Check if verb & sentence share a polarity stem family (e.g. "inhibits" vs "inhibited")
                found_stem = False
                for stems in lexicon.get("polarity_stems", {}).values():
                    for st in stems:
                        min_l = 2 if re.search(r"[\u4e00-\u9fff]", st) else 4
                        if len(st) >= min_l and (vw.startswith(st) or (is_cjk and st in vw)) and st in sn:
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


_LOSS_PERT_NODE_RE = re.compile(
    r"(?:(?<![a-z0-9])(?:loss[- ]of[- ]function|lof|deplet\w*|knockout|knock-?out|knockdown|knock-?down|"
    r"dko|tko|ko|kd|deletion|deleted|inhibit(?:or|ion)|antagonist|blocker|deficien\w*|silenc\w*|"
    r"ablat\w*|blockade|loss\s+of|shrna|sirna|crispr\w*|null|dominant[- ]negative)(?![a-z0-9])|"
    r"(?<![a-z0-9])dn-|(?:-/-|−/−)(?![a-z0-9])|敲除|敲低|缺失|抑制剂|阻断剂|失活|耗竭)",
    re.I,
)
_INTRINSIC_WT_ACTION_RE = re.compile(
    r"(?:scaveng|detoxif|neutraliz|sanitiz|cleav|consum|catalyz|sequester|buffer|"
    r"清除|淬灭|中和|解毒)",
    re.I,
)
_DIRECT_MECH_VERB_RE = re.compile(
    r"(?:phosphorylat|dephosphorylat|ubiquitinat|acetylat|methylat|demethylat|sumoylat|glycosylat|"
    r"cleav|bind|bound|interact|associat|complex|recruit|translocat|transport|catalyz|convert|oxidiz|"
    r"scaveng|detoxif|neutraliz|sequester|磷酸化|去磷酸化|泛素化|乙酰化|甲基化|去甲基化|结合|互作|催化|清除)",
    re.I,
)
_STRONG_GENETIC_LOF_RE = re.compile(
    r"(?:(?<![a-z0-9])(?:loss[- ]of[- ]function|knockout|knock-?out|knockdown|knock-?down|"
    r"deletion|deleted|deficiency|deficient|depletion|depleted|ablation|ablated|dko|tko|crispr\w*|"
    r"shrna|sirna|genetic\s+deletion|genetic\s+silencing|gene\s+silencing|null|loss\s+of)(?![a-z0-9])|"
    r"(?:-/-|−/−)(?![a-z0-9])|敲除|敲低|缺失|耗竭|基因沉默|失活突变)",
    re.I,
)
_PERT_TARGET_STOP = {
    "the", "a", "an", "this", "that", "these", "those", "its", "their", "our", "both",
    "gene", "genes", "protein", "proteins", "cell", "cells", "mice", "mouse", "murine", "human",
    "genetic", "pharmacological", "functional", "specific", "selective", "complete",
    "partial", "total", "dual", "double", "triple", "chronic", "acute", "sustained",
    "transient", "induced", "mediated", "driven", "dependent", "regulated", "endogenous",
    "cellular", "nuclear", "mitochondrial", "cytosolic", "tumor", "cancer", "tissue",
    "expression", "activity", "function", "signaling", "pathway", "levels", "level",
    "conditional", "inducible", "constitutive", "catalytic", "enzymatic", "systemic", "global",
    "hepatic", "renal", "cardiac", "neural", "neuronal", "myeloid", "endothelial", "epithelial",
    "mutant", "wild-type", "wt", "of", "in", "by", "to", "on", "at", "for", "with", "from", "no", "or", "and",
}
_AGENT_MODIFIER_SUFFIXES = ("-mediated", "-induced", "-driven", "-dependent", "-regulated")
_CN_CLAUSE_TAIL_RE = re.compile(
    r"(?:导致|促进|抑制|引起|引发|促使|使|后|可|能|显著|明显|增强|降低|升高|减少|增加|阻断|改善|加重|诱导|削弱|上调|下调|产生|的).*$"
)
_CN_CLAUSE_HEAD_RE = re.compile(r"^(?:在|对|通过|经|由|使|令|将|把|由于|因|当|若|且|并|和|与|及|的)+")
_DN_PROCESS_RE = re.compile(
    r"\b(?:degrad\w*|ubiquitin\w*|proteasom\w*|cleav\w*|decay|inactivat\w*|repression|"
    r"apoptos\w*|cell\s+death|senesc\w*|exhaust\w*|ferroptos\w*)\b",
    re.I,
)
_REDOX_METRIC_RE = re.compile(
    r"\b(?:overpotential|barrier|resistance|impedance|efficiency|loss|cost|level|levels|"
    r"concentration|production|yield|accumulation|damage|stress|toxicity)\b",
    re.I,
)


def _norm_greek(s: str) -> str:
    t = s.lower()
    t = re.sub(r"(?:alpha|α)", "a", t)
    t = re.sub(r"(?:beta|β)", "b", t)
    t = re.sub(r"(?:gamma|γ)", "g", t)
    t = re.sub(r"(?:delta|δ)", "d", t)
    t = re.sub(r"(?:kappa|κ)", "k", t)
    t = re.sub(r"(?:μ|(?<![a-z])mu(?![a-z]))", "u", t)
    return t


def _src_node_is_drug_inhibitor(src_node: Optional[NodeSpec], cited_norm: str = "") -> bool:
    """True when the source node itself is explicitly a pharmacological drug/inhibitor (not its WT target)."""
    if src_node is None:
        return False
    nt = (src_node.ntype or "").strip().lower()
    if nt in ("drug", "inhibitor"):
        return True
    if cited_norm:
        src_ents = _extract_label_entities(src_node.label, src_node.aka)[:2]
        for tok in src_ents:
            if len(tok) < 3:
                continue
            pat_eq = (
                rf"(?<![a-z0-9]){re.escape(tok)}"
                rf"(?:\s*,\s*(?:an?\s+)?|\s+is\s+an?\s+|\s*\(\s*(?:an?\s+)?)(?:[a-z0-9-]+\s+){{0,3}}"
                rf"(?:inhibitor|antagonist|blocker)(?![a-z0-9])"
            )
            pat_pre = rf"\b(?:inhibitor|antagonist|blocker)\s+{re.escape(tok)}(?![a-z0-9])"
            if re.search(pat_eq, cited_norm) or re.search(pat_pre, cited_norm):
                return True
    return False


def _src_node_is_loss_perturbation(src_node: Optional[NodeSpec], cited_norm: str = "") -> bool:
    """True when the source node itself represents a LOF perturbation, RNAi, or pharmacological inhibitor."""
    if src_node is None:
        return False
    if _src_node_is_drug_inhibitor(src_node, cited_norm):
        return True
    combined_raw = f"{src_node.label} {src_node.aka}".strip()
    combined_norm = normalize_text(combined_raw)
    if _LOSS_PERT_NODE_RE.search(combined_norm) or _find_rnai_matches(combined_norm, combined_raw):
        return True
    return False


def _extract_perturbed_targets(sentence_norm: str, sentence_raw: Optional[str] = None) -> list[str]:
    """Extract explicitly perturbed entity tokens from a cited sentence (with agent-modifier anti-FP guard)."""
    targets: list[str] = []

    def _add(tok: str) -> None:
        t = tok.strip(".,;:()[]{}\"' \t\n").lower()
        if not t or len(t) < 2 or t in _PERT_TARGET_STOP:
            return
        if any(t.endswith(suf) for suf in _AGENT_MODIFIER_SUFFIXES):
            return
        if t.isdigit():
            return
        if t not in targets:
            targets.append(t)

    _mod_adj = (
        r"(?:(?:conditional|inducible|constitutive|catalytic|enzymatic|hepatic|renal|cardiac|"
        r"neural|neuronal|myeloid|endothelial|epithelial|murine|mouse|human|systemic|global|"
        r"specific|selective|endogenous|nuclear|cytosolic|mitochondrial|tumor|cancer|genetic|"
        r"pharmacological|functional|mutant|wild-?type|wt)\s+){0,2}"
    )
    _post_cues = (
        r"(?:loss|loss-of-function|deletion|knockout|knock-?out|knockdown|knock-?down|"
        r"depletion|ablation|deficiency|inactivation|absence|silencing|inhibition|blockade|overexpression)"
    )
    # 1a. Nested property: "loss of catalytic activity of PHF2 [and X]"
    for m in re.finditer(
        rf"(?<![a-z0-9]){_post_cues}\s+of\s+(?:the\s+)?(?:[a-z]+\s+){{0,2}}"
        rf"(?:activity|expression|function|levels?|signaling)\s+of\s+(?:the\s+)?{_mod_adj}"
        r"([a-z0-9α-ωμ][a-z0-9α-ωμ_/-]{1,28})(?:\s+(?:and|or)\s+([a-z0-9α-ωμ][a-z0-9α-ωμ_/-]{1,28}))?(?![a-z0-9])",
        sentence_norm,
    ):
        _add(m.group(1))
        if m.group(2):
            _add(m.group(2))

    # 1b. Post-nominal: "loss/deletion/knockout/... of [modifier] X [and Y]"
    for m in re.finditer(
        rf"(?<![a-z0-9]){_post_cues}\s+of\s+(?:the\s+)?{_mod_adj}"
        r"([a-z0-9α-ωμ][a-z0-9α-ωμ_/-]{1,28})(?:\s+(?:and|or)\s+([a-z0-9α-ωμ][a-z0-9α-ωμ_/-]{1,28}))?(?![a-z0-9])",
        sentence_norm,
    ):
        _add(m.group(1))
        if m.group(2):
            _add(m.group(2))

    # 2. Pre-nominal: "X knockout / knockdown / deletion / deficiency / mutation / overexpression"
    for m in re.finditer(
        r"(?<![a-z0-9])([a-z0-9α-ωμ][a-z0-9α-ωμ_/-]{1,28})\s+"
        r"(?:ko|kd|dko|tko|knockout|knock-?out|knockdown|knock-?down|deletion|deleted|deficiency|"
        r"deficient|depletion|depleted|ablation|ablated|silencing|silenced|inactivation|null|"
        r"mutant|mutation|loss-of-function|overexpression|overexpressed|inhibitor|antagonist|blocker)(?![a-z0-9])",
        sentence_norm,
    ):
        _add(m.group(1))

    # 3. Hyphenated pre-nominal: "X-KO / X-KD / X-null / X-deficient / X-S655A / X-/-"
    for m in re.finditer(
        r"(?<![a-z0-9])([a-z0-9α-ωμ][a-z0-9α-ωμ_-]{1,24})(?:-(?:ko|kd|dko|tko|null|deficient|depleted|deleted|"
        r"knockout|knockdown|mutant|s\d+[a-z])|(?:-/-|−/−))(?![a-z0-9])",
        sentence_norm,
    ):
        _add(m.group(1))

    # 4. RNAi shorthands & dominant-negative prefixes: sh<Gene> / si<Gene> / dn-<Gene>
    for _pos, _full, stem in _find_rnai_matches(sentence_norm, sentence_raw):
        _add(stem)
    for m in re.finditer(r"(?<![a-z0-9])dn-([a-z0-9α-ωμ][a-z0-9α-ωμ_-]{1,24})(?![a-z0-9])", sentence_norm):
        _add(m.group(1))
        _add(f"dn-{m.group(1)}")

    # 5. Passive perturbation: "X was/were depleted/knocked out/deleted/silenced"
    for m in re.finditer(
        r"(?<![a-z0-9])([a-z0-9α-ωμ][a-z0-9α-ωμ_/-]{1,24})\s+(?:was|were|is|are)\s+"
        r"(?:depleted|deleted|knocked\s+out|knocked\s+down|ablated|silenced|inactivated|overexpressed)(?![a-z0-9])",
        sentence_norm,
    ):
        _add(m.group(1))

    # 6. Chinese pre/post-nominal perturbation (with clause-boundary clipping so outcomes aren't captured)
    for m in re.finditer(r"(?:敲除|敲低|缺失|耗竭|沉默|失活|过表达)\s*([a-z0-9α-ωμ\u4e00-\u9fff_-]{2,16})", sentence_norm):
        cand_cn = _CN_CLAUSE_TAIL_RE.sub("", m.group(1)).strip()
        if cand_cn:
            _add(cand_cn)
    for m in re.finditer(r"([a-z0-9α-ωμ\u4e00-\u9fff_-]{2,16})\s*(?:敲除|敲低|缺失|耗竭|基因沉默|失活|过表达)", sentence_norm):
        cand_cn = _CN_CLAUSE_HEAD_RE.sub("", m.group(1)).strip()
        if cand_cn:
            _add(cand_cn)

    return targets


def _entity_matches_perturbed(src_id: str, src_ents: list[str], perturbed_targets: list[str]) -> bool:
    """Return True if the edge source entity matches any extracted perturbed target (boundary-safe)."""
    if not perturbed_targets:
        return True
    cands = [_norm_greek(t) for t in src_ents if t]
    sid_clean = _norm_greek(re.sub(r"^(?:n_|node_)", "", src_id or "", flags=re.I))
    if len(sid_clean) >= 2 and sid_clean not in cands:
        cands.append(sid_clean)
    pts = [_norm_greek(p) for p in perturbed_targets if p]
    for c in cands:
        c_alnum = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", c)
        for p in pts:
            if c == p:
                return True
            p_alnum = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", p)
            if len(c_alnum) >= 2 and c_alnum == p_alnum:
                return True
            short, long_s = (c, p) if len(c) <= len(p) else (p, c)
            if len(short) >= 3:
                if short.isascii():
                    if re.search(rf"(?<![a-z0-9]){re.escape(short)}(?![a-z0-9])", long_s):
                        return True
                elif short in long_s:
                    return True
    return False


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
        elif cue_norm in ("-/-", "−/−"):
            hits = [m.start() for m in re.finditer(r"(?:-/-|−/−)(?![a-z0-9])", sentence_norm)]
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


_EPISTEMIC_INFER_RE = re.compile(
    r"(?:(?<![a-z])(?:we|authors?|this|these|results?|data|findings?|thus|hence|therefore|could|can|may|might)\s+(?:also\s+)?infer(?:s|red|ring)?(?![a-z])(?!\s+(?:the\s+|a\s+|an\s+)?(?:cell|cluster|trajector|network|grn|copy|cnv|expression|state|pseudotime|embedding|latent|model|parameter|branch|lineage|differentiation|subpopulation|score|count|matrix|feature|regulon))"
    r"|(?<![a-z])infer(?:s|red|ring)?\s+(?:that|to)(?![a-z])"
    r"|(?<![a-z])(?:is|are|was|were|be|been)\s+inferred(?![a-z])"
    r"|(?<![a-z])inferred\s+(?:from|mechanism|pathway|relation|interaction|edge)(?![a-z])"
    r"|\(\s*inferred\s*\))",
    re.I,
)
_SINK_TARGET_RE = re.compile(
    r"(?:degrad|proteasom|ubiquitin|lysosom|clear|apoptos|death|sink|product|output|catabol|eliminat|降解|清除|凋亡|产物)",
    re.I,
)
_SINK_VERB_RE = re.compile(r"(?:degrad|clear|eliminat|catabol|ubiquitin|proteasom|lysosom|apoptos|降解|清除|凋亡)", re.I)


def _detect_hedge(sentence_norm: str, lexicon: dict[str, Any], verb_norm: str = "") -> Optional[str]:
    """Detect epistemic hedge cues near the trigger verb (75-char window when verb located)."""
    pos = sentence_norm.find(_stem_root(verb_norm)) if verb_norm else -1
    window = sentence_norm[max(0, pos - 75) : pos + 75] if pos >= 0 else sentence_norm
    for cue in lexicon.get("hedge_cues", []):
        cn = normalize_text(cue)
        if not cn:
            continue
        if cn in ("infer", "inferred", "inferring"):
            if _EPISTEMIC_INFER_RE.search(window):
                return cue.strip()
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

    clause_break = re.compile(r"(?:;|\.\s|[，；：。]|\bwhile\b|\bwhereas\b|\balthough\b|\bhowever\b|而|但|然而)")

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
        v_raw0 = edge.verb.strip().split()[0]
        v_root = _stem_root(v_raw0)
        is_cjk_v = bool(re.search(r"[\u4e00-\u9fff]", v_root))
        if (is_cjk_v and len(v_root) >= 2) or len(v_root) >= 4:
            v_pat = re.escape(v_root[:4] if (is_cjk_v and len(v_root) > 4) else v_root) if is_cjk_v else rf"(?<![a-z]){re.escape(v_root)}[a-z]{{0,7}}(?![a-z])"
            for vm in re.finditer(v_pat, sentence_norm):
                v_pos = vm.start()
                if d_pos < v_pos < s_pos and (s_pos - d_pos) <= 95:
                    between_ds = sentence_norm[d_pos:s_pos]
                    if clause_break.search(between_ds):
                        continue
                    before_v = sentence_norm[d_pos:v_pos]
                    after_v = sentence_norm[vm.end() : s_pos]
                    # Skip passive voice ("<dst> is <verb> by <src>" / "<dst>被<src>抑制") or extraction/flow ("<dst> receives X from <src>")
                    if re.search(r"\b(?:is|are|was|were|be|been|being)\b|被|由", before_v):
                        continue
                    if re.search(r"\b(?:by|from)\b|由", after_v):
                        continue
                    # Ensure active verb form (not nominalization or past participle preceded by preposition)
                    v_word = vm.group(0)
                    _active_nom_stems = {
                        "enhance", "influence", "silence", "augment", "augments", "fragment", "fragments",
                        "advance", "balance", "supplement", "supplements", "partition", "partitions",
                        "position", "positions", "condition", "conditions",
                    }
                    if not is_cjk_v and v_word not in _active_nom_stems and v_word.endswith(("tion", "tions", "sion", "sions", "ment", "ments", "sis", "ity", "ance", "ence")):
                        continue
                    if is_cjk_v or not re.search(r"(?:of|for|in|at|with)\s+$", before_v):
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

        # JD1: Trigger word present in cited sentence (verbatim, stem/lemma family, or same-polarity synonym / workflow verb)
        verb_ok, _ = verb_matches_sentence(e.verb, cited_raw, lex)
        if not verb_ok and e.basis not in ("figure", "workorder"):
            # Try expanded neighbor window before failing
            exp_text = " ".join(u.text for u in expanded_units)
            verb_nb_ok, _ = verb_matches_sentence(e.verb, exp_text, lex)
            if not verb_nb_ok:
                _wf = {"builds", "selects", "ranks", "predicts", "sorts", "trains", "evaluates", "filters", "initializes", "feeds", "maps", "outputs", "generates", "produces", "screens", "validates", "synthesizes", "pretrains", "finetunes", "fine-tunes"}
                if ((pols & classify_verb_polarity(exp_text, lex)) & {"positive", "negative", "conversion", "binding", "neutral"}) or (ledger.figure.kind == "workflow" and e.op == "=>" and (any(w in _wf for w in normalize_text(e.verb).split()) or "conversion" in pols)):
                    audit.attention.append(AttentionItem("JD1", e.line_no, e.id, "warn", f"Edge {e.src} {e.op} {e.dst}: verb {e.verb!r} matched by polarity/workflow synonym", sentence=cited_raw, resolution="Optionally copy exact verb from cited sentence"))
                    jd_warns["JD1"].append(f"L{e.line_no} {e.id}: verb={e.verb!r}")
                else:
                    msg = f"Edge {e.src} {e.op} {e.dst}: " + ("missing verb=" if not e.verb.strip() else f"trigger verb {e.verb!r} not found in cited sentence(s)")
                    audit.attention.append(AttentionItem("JD1", e.line_no, e.id, "fail", msg, sentence=cited_raw, resolution='Set verb="<word>" copied from cited sentence'))
                    jd_fails["JD1"].append(f"L{e.line_no} {e.id}: verb={e.verb!r}")
                    audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD1: {msg}"})

        # JD2: Sign / polarity vs operator across ->, -|, =>, -- (with LOF double-negation & neutral modification guards!)
        src_node_obj = nmap.get(e.src)
        dst_node_obj = nmap.get(e.dst)
        src_is_drug_inh = _src_node_is_drug_inhibitor(src_node_obj, cited_norm)
        src_is_loss_node = _src_node_is_loss_perturbation(src_node_obj, cited_norm)
        pert_kind_text = _detect_perturbation_kind(cited_norm, lex, src_node=src_node_obj, sentence_raw=cited_raw)
        if e.basis == "perturbation" and pert_kind_text is None:
            pert_kind_text = _detect_perturbation_kind(cited_norm, lex, src_node=None, sentence_raw=cited_raw)
        expanded_pert_kind = pert_kind_text
        if e.basis == "perturbation" and expanded_pert_kind is None:
            expanded_pert_kind = _detect_perturbation_kind(expanded_norm, lex, src_node=None, sentence_raw=expanded_raw)
        pert_kind = pert_kind_text if pert_kind_text is not None else expanded_pert_kind
        invert_loss = (
            e.basis == "perturbation"
            and pert_kind == "loss"
            and not src_is_loss_node
            and not bool(_INTRINSIC_WT_ACTION_RE.search(e.verb or ""))
        )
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
                verb_l = normalize_text(e.verb)
                dst_norm = normalize_text(f"{dst_node_obj.label} {dst_node_obj.aka}") if dst_node_obj else ""
                ctx_redox = f"{cited_norm} {normalize_text(src_node_obj.label if src_node_obj else '')} {dst_norm}"
                is_redox_reduction = (
                    e.op in ("->", "=>")
                    and ("reduc" in verb_l or "还原" in verb_l)
                    and not bool(_REDOX_METRIC_RE.search(dst_norm))
                    and not bool(re.search(
                        r"\breduc\w*\s+(?:[a-z0-9-]+\s+){0,2}"
                        r"(?:overpotential|barrier|resistance|impedance|efficiency|loss|cost|level|levels|"
                        r"concentration|production|yield|accumulation|damage|stress|toxicity)\b",
                        cited_norm,
                    ))
                    and bool(re.search(
                        r"(?<![a-z0-9])(?:co2|co2rr|no3|no2|n2|o2|h2o|fe2\+|fe3\+|cu\+|cathod\w*|electrocatal\w*|"
                        r"electrochem\w*|redox|formate|ethylene|c2h4|ch4|nh3|h2o2|nad\+|nadh|fad)(?![a-z0-9])|"
                        r"电催化|还原产物|阴极",
                        ctx_redox,
                    ))
                )
                is_double_neg_stabilize = False
                if e.op == "->" and any(
                    w in verb_l for w in ("delay", "prevent", "protect", "avert", "block", "inhibit", "suppress", "mitigat", "ameliorat", "limit")
                ) and not bool(_DN_PROCESS_RE.search(dst_norm)):
                    v_pos_dn = cited_norm.find(_stem_root(verb_l)) if verb_l else -1
                    dn_win = cited_norm[v_pos_dn : v_pos_dn + 60] if v_pos_dn >= 0 else cited_norm
                    if _DN_PROCESS_RE.search(dn_win):
                        is_double_neg_stabilize = True
                is_neutral_only = (
                    ("neutral_modification" in pols or "neutral_relation" in pols)
                    and "positive" not in pols
                    and "negative" not in pols
                )
                expected_op: Optional[str] = None
                if not is_neutral_only and not is_redox_reduction and not is_double_neg_stabilize:
                    if e.op in ("->", "-|"):
                        if "positive" in pols and "negative" not in pols:
                            expected_op = "-|" if invert_loss else "->"
                        elif "negative" in pols and "positive" not in pols:
                            expected_op = "->" if invert_loss else "-|"
                        elif "binding" in pols and "positive" not in pols and "negative" not in pols and "conversion" not in pols:
                            expected_op = "--"
                    elif e.op == "=>":
                        dst_n = nmap.get(e.dst)
                        dst_txt = f"{e.dst} {dst_n.label if dst_n else ''}"
                        if "negative" in pols and "conversion" not in pols and "positive" not in pols and not (_SINK_TARGET_RE.search(dst_txt) and _SINK_VERB_RE.search(verb_l)):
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
                            if invert_loss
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
                        "accumul", "stabiliz", "degrad", "protect", "surviv", "death", "apoptos",
                        "proliferat", "tumor", "stem", "migrat", "invas", "ubiq", "rescu", "restor",
                        "升高", "提高", "增加", "增强", "降低", "减少", "抑制", "表达", "活性",
                        "稳定", "积累", "降解", "增殖", "凋亡", "保护", "恢复",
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
            elif pert_kind_text is None and expanded_pert_kind is None and not _has_ok(e, "perturbation"):
                msg = (
                    f"Edge {e.src} {e.op} {e.dst}: basis=perturbation declared but no perturbation cue found in cited sentence window"
                )
                audit.attention.append(AttentionItem(
                    "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                    resolution="Cite the actual perturbation experiment sentence or change basis=direct",
                ))
                jd_fails["JD6"].append(f"L{e.line_no} {e.id}: ungrounded basis=perturbation")
                audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})
            else:
                pert_targets = _extract_perturbed_targets(cited_norm, sentence_raw=cited_raw)
                drug_in_sentence = src_is_drug_inh and any(_term_in_text(t, cited_norm) for t in src_ents_p)
                if pert_targets and e.src in nmap and not drug_in_sentence and not _entity_matches_perturbed(e.src, src_ents_p, pert_targets):
                    if _has_ok(e, "perturbation") and e.why.strip():
                        audit.attention.append(AttentionItem(
                            "JD6", e.line_no, e.id, "resolved",
                            f"Indirect perturbation-scope override accepted for {e.src} {e.op} {e.dst} (perturbed={pert_targets[:3]})",
                            sentence=cited_raw, decision=e.why,
                        ))
                        audit.resolved_decisions.append({
                            "check_id": "JD6", "element_id": e.id, "line_no": e.line_no,
                            "override": "ok=perturbation", "why": e.why, "sentence": cited_raw[:200],
                        })
                        audit.uncertainty.append({
                            "element_id": e.id,
                            "kind": "indirect_perturbation_scope",
                            "relation": f"{e.src} {e.op} {e.dst}",
                            "note": f"Perturbed target {pert_targets[:3]} differs from edge source {e.src}: {e.why}",
                            "sources": found_ids,
                        })
                    else:
                        msg = (
                            f"Edge {e.src} {e.op} {e.dst}: perturbation-target mismatch "
                            f"(cited sentence perturbs {pert_targets[:3]}, not source '{e.src}')"
                        )
                        audit.attention.append(AttentionItem(
                            "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                            resolution="Cite a sentence perturbing this source, re-anchor the edge to the perturbed entity, or add ok=perturbation with why=\"...\"",
                        ))
                        jd_fails["JD6"].append(f"L{e.line_no} {e.id}: perturbation-target mismatch ({pert_targets[:2]})")
                        audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})
        elif pert_kind == "loss" and e.basis == "direct" and e.op in ("->", "-|") and not src_is_loss_node:
            src_ents_d = _extract_label_entities(nmap[e.src].label, nmap[e.src].aka) if e.src in nmap else []
            pert_targets_dir = _extract_perturbed_targets(cited_norm, sentence_raw=cited_raw)
            has_strong_lof = bool(_STRONG_GENETIC_LOF_RE.search(cited_norm) or _find_rnai_matches(cited_norm, cited_raw))
            direct_mech_only_inhib = (not has_strong_lof) and bool(_DIRECT_MECH_VERB_RE.search(e.verb or ""))
            non_genetic_condition_src = bool(src_node_obj and (src_node_obj.ntype or "").lower() in ("condition", "material", "catalyst", "surface", "site", "process")) and not has_strong_lof
            loss_applies_to_other_entity = bool(pert_targets_dir) and e.src in nmap and not _entity_matches_perturbed(e.src, src_ents_d, pert_targets_dir)
            if direct_mech_only_inhib or non_genetic_condition_src or loss_applies_to_other_entity:
                pass
            elif _has_ok(e, "perturbation") and e.why.strip():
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

    # P1-6: Audit explicit @citations on caption, panel, gap, and edit directives too (never allow @FAKE:p99.s99)
    tbl_file_prefs: dict[str, set[str]] = {}
    tbl_sh_prefs: dict[tuple[str, str], set[str]] = {}
    for uk, uu in unit_map.items():
        if ":r" in uk:
            sf = str(getattr(uu, "source_file", "") or "").replace("\\", "/").lower()
            if sf:
                up_, sfb = uk.split(":", 1)[0], sf.rsplit("/", 1)[-1]
                tbl_file_prefs.setdefault(sf, set()).add(up_)
                tbl_file_prefs.setdefault(sfb, set()).add(up_)
                loc_u = str(getattr(uu, "locator", "") or "")
                if "!" in loc_u:
                    sh_u = loc_u.split("!", 1)[0].strip().lower()
                    tbl_sh_prefs.setdefault((sf, sh_u), set()).add(up_)
                    tbl_sh_prefs.setdefault((sfb, sh_u), set()).add(up_)
    did_prefs: dict[str, set[str]] = {}
    for ds in ledger.data:
        if ds.id and ds.file:
            raw_f, h_sh = (ds.file.split("#", 1) + [""])[:2]
            df, sh_k = raw_f.replace("\\", "/").lower(), (ds.sheet or h_sh).strip().lower()
            dfb = df.rsplit("/", 1)[-1]
            ps = (tbl_sh_prefs.get((df, sh_k)) or tbl_sh_prefs.get((dfb, sh_k))) if sh_k else (tbl_file_prefs.get(df) or tbl_file_prefs.get(dfb))
            if ps: did_prefs[ds.id] = ps
    for kind_d, did, srcs_d, lno_d in (
        [("caption", f"caption-L{c.line_no}", list(c.sources), c.line_no) for c in ledger.captions if c.sources]
        + [("panel", f"panel-{p.id}", list(p.sources), p.line_no) for p in ledger.panels if p.sources]
        + [("gap", g.about or f"gap-L{g.line_no}", list(g.sources), g.line_no) for g in ledger.gaps if g.sources]
        + [("edit", ed.target or f"edit-L{ed.line_no}", list(ed.sources), ed.line_no) for ed in ledger.edits if ed.sources]
    ):
        _, miss_d = _expand_source_ids(srcs_d, unit_map)
        if miss_d and did_prefs:
            miss_d = [
                m for m in miss_d
                if not (":" in m and m.split(":", 1)[0] in did_prefs and re.fullmatch(r"r\d+", m.split(":", 1)[1]) and any(f"{rp}:{m.split(':', 1)[1]}" in unit_map for rp in did_prefs[m.split(":", 1)[0]]))
            ]
        if miss_d:
            audit.attention.append(AttentionItem("PR1", lno_d, did, "fail", f"{kind_d} {did} cites nonexistent unit id(s): {', '.join(miss_d)}", resolution="Replace with valid unit id from brief.md"))
            pr_fails["PR1"].append(f"L{lno_d} {did}: missing id {miss_d}")

    # Record ledger gaps in uncertainty too
    for gap in ledger.gaps:
        audit.uncertainty.append({
            "element_id": gap.about or f"gap-L{gap.line_no}",
            "kind": f"gap_{gap.kind}",
            "note": gap.note,
            "sources": list(gap.sources),
        })

    # Build structured compliance_checks for PR1-PR5, JD1-JD6, RL1-RL2
    n_elems = len(ledger.groups) + len(ledger.nodes) + len(ledger.edges)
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
            "observed": f"0 violations across {n_elems} element(s)" if not fails else "; ".join(fails[:5]),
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
        obs = (
            "; ".join(fails[:4])
            if fails
            else ("; ".join(warns[:4]) if warns else f"0 conflicts across {len(ledger.edges)} edge(s)")
        )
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
            "observed": f"0 grammar violations across {len(ledger.edges)} edge(s)" if not fails else "; ".join(fails[:4]),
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


def _find_term_match(t: str, un: str) -> bool:
    if not t: return False
    if t.isascii() and re.search(r"[a-z0-9]", t):
        if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", un): return True
        return bool(len(t) >= 6 and t.isalpha() and len(rt := _stem_root(t)) >= 5 and re.search(rf"(?<![a-z0-9]){re.escape(rt)}[a-z]{{0,6}}(?![a-z0-9])", un))
    return _term_in_text(t, un)


def find_units(units: list[EvidenceUnit], terms: list[str], limit: int = 15) -> list[tuple[float, EvidenceUnit]]:
    norm_terms = [normalize_text(t) for t in terms if t.strip()]
    if not norm_terms:
        return []
    scored: list[tuple[float, int, str, EvidenceUnit]] = []
    for u in units:
        un = normalize_text(u.text)
        hits = sum(1 for t in norm_terms if _find_term_match(t, un))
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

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
    "Δ": "delta",
    "ε": "epsilon",
    "ɛ": "epsilon",
    "μ": "u",
    "µ": "u",
    "χ": "chi",
    "κ": "kappa",
    "λ": "lambda",
    "ω": "omega",
    "‰": "per mille",
    "℃": "°c",
    "°": "",
    "−": "-",
    "–": "-",
    "—": "-",
    "×": "x",
    "⁰": "0",
    "¹": "1",
    "²": "2",
    "³": "3",
    "⁴": "4",
    "⁵": "5",
    "⁶": "6",
    "⁷": "7",
    "⁸": "8",
    "⁹": "9",
    "₀": "0",
    "₁": "1",
    "₂": "2",
    "₃": "3",
    "₄": "4",
    "₅": "5",
    "₆": "6",
    "₇": "7",
    "₈": "8",
    "₉": "9",
    "⁻": "-",
    "⁺": "+",
    "ₓ": "x",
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
# (strictly NO domain-entity nouns like 蛋白/基因/酶/受体/药物/细胞/临床/患者/治疗/材料 and NO polarity/location words!)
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
# 1-char grammatical connectors allowed ONLY strictly between two non-connector spans (never leading/trailing/adjacent)
_BENIGN_CJK_CONNECTORS: frozenset[str] = frozenset({"与", "及", "和", "或", "的", "由", "被", "对", "至"})
_ALL_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_CJK_ISO_RE = re.compile(r"^[a-z]?[\u4e00-\u9fff]{2,}[a-z0-9]?$")
_GREEK_ISOFORM_CHARS = frozenset("αβγδεκλωΔ")


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _is_standalone_2char_cjk(sub: str, hay_norm: str) -> bool:
    """True if 2-char CJK span `sub` occurs in `hay_norm` bounded on both sides by non-CJK (not mid-word noise)."""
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
    """Return True iff `term` is purely CJK and partitions into _BENIGN_CJK_WORDS (with optional interior connectors)."""
    if not term or not _ALL_CJK_RE.fullmatch(term):
        return False
    if term in _BENIGN_CJK_WORDS:
        return True
    n = len(term)
    # dp_w[i]: ends on a >=2-char benign word; dp_c[i]: ends on an interior 1-char connector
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
    # State maps (pos, last_was_conn) -> set of (grounded_chars, non_conn_chars, has_strong_grounded)
    # Keep only compact Pareto-optimal pairs via (non_conn_chars, has_strong_grounded) -> max grounded_chars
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
            is_g = sub in hay_norm
            is_bn = slen <= 4 and sub in _BENIGN_CJK_WORDS
            if not (is_g or is_bn):
                continue
            strong_sub = is_g and (slen >= 3 or _is_standalone_2char_cjk(sub, hay_norm))
            for (nc, strong), gc in merged_i.items():
                if is_g:
                    new_gc = gc + slen
                    _push(states_w[j], nc + slen, strong or strong_sub or (new_gc >= 3), new_gc)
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


_NORM_TRANS = str.maketrans({
    "\u00ad": "",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb00": "ff",
    "\u00a0": " ",
    "\u2009": " ",
    **_GREEK_MAP,
    "℃": "c",
})
_WS_COLLAPSE_RE = re.compile(r"\s+")
_COMPACT_RE = re.compile(r"[\s\-_/]+")
_SUBPART_SPLIT_RE = re.compile(r"[\-/+]")
_PURE_NUM_TOKEN_RE = re.compile(r"^\d+(?:\.\d+)?$")
_FIND_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "onto",
    "of", "in", "on", "to", "at", "by", "or", "as", "is", "are", "was", "were", "be",
})


def normalize_text(text: str) -> str:
    """Normalize case, ligatures, hyphens, Greek letters, superscripts and whitespace."""
    if not text:
        return ""
    t = text.translate(_NORM_TRANS).lower()
    return _WS_COLLAPSE_RE.sub(" ", t).strip()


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
    tokens = re.findall(
        r"(?:(?<![A-Za-z0-9])[A-Za-z])?[\u4e00-\u9fff]+(?:[A-Za-z](?![A-Za-z0-9])|\d(?![A-Za-z0-9.,%]))?"
        r"|[A-Za-z0-9αβγδεμχκλωΔ][A-Za-z0-9αβγδεμχκλωΔ\-/+*]*",
        combined,
    )
    ents: list[tuple[str, bool]] = []
    seen: dict[str, int] = {}
    for tok in tokens:
        t_clean = tok.strip("-/+*.,;:()")
        if not t_clean:
            continue
        if re.match(r"^[\d.,/%]+$", t_clean):
            continue
        norm = normalize_text(t_clean)
        if len(norm) < 2:
            continue
        if norm in _BENIGN_LABEL_WORDS or _is_all_benign_cjk(norm):
            continue
        if _UNIT_RE.fullmatch(t_clean) or norm in (
            "nm", "mm", "cm", "cm-2", "ev", "ma", "mg", "ng", "ml", "ng/ml", "mg/kg", "ug/ml",
            "hr", "hrs", "fxn", "wt", "wtper mille", "wt per mille", "k", "c", "h", "min",
        ):
            continue
        is_tech = _is_technical_id_token(t_clean) or (len(t_clean) == 1 and t_clean in _GREEK_ISOFORM_CHARS)
        if norm not in seen:
            seen[norm] = len(ents)
            ents.append((norm, is_tech))
        elif is_tech:
            ents[seen[norm]] = (norm, True)
    return ents


def _extract_label_entities(label: str, aka: str = "") -> list[str]:
    """Extract substantive scientific entity tokens (genes, compounds, acronyms, technical words)."""
    return [norm for norm, _ in _extract_label_entities_typed(label, aka)]


def _term_in_text(
    term_norm: str,
    hay_norm: str,
    *,
    allow_stem: bool = True,
    compact_h: Optional[str] = None,
) -> bool:
    """Check normalized term occurrence with hyphen/space-insensitive and morphological stem fallback."""
    if not term_norm:
        return True
    if term_norm in hay_norm:
        return True
    compact_t = _COMPACT_RE.sub("", term_norm)
    ch = _COMPACT_RE.sub("", hay_norm) if compact_h is None else compact_h
    if len(compact_t) >= 3 and compact_t in ch:
        return True
    # Sub-parts for slash/hyphen compounds (e.g. "sno2-ti3c2", "tgf-beta", "pre-tmt")
    raw_parts = [p for p in _SUBPART_SPLIT_RE.split(term_norm) if p]
    if len(raw_parts) >= 2:
        parts = [p for p in raw_parts if len(p) >= 2 and p not in _BENIGN_LABEL_WORDS]
        if parts and all(_term_in_text(p, hay_norm, allow_stem=allow_stem, compact_h=ch) for p in parts):
            return True
    # Morphological stem fallback for alphabetic English prose words (e.g. phosphorylation <-> phosphorylated)
    if allow_stem and term_norm.isascii() and term_norm.isalpha() and len(term_norm) >= 6:
        root = _stem_root(term_norm)
        if len(root) >= 5 and re.search(rf"(?<![a-z]){re.escape(root)}[a-z]{{0,6}}(?![a-z])", hay_norm):
            return True
    # Exact 100% DP span cover for unspaced Chinese compound phrases (e.g. "铁死亡诱导机制", "T细胞激活机制")
    if len(term_norm) >= 3 and _CJK_ISO_RE.fullmatch(term_norm):
        if _cjk_compound_in_text(term_norm, hay_norm):
            return True
    return False


def _extract_numbers(text: str) -> list[str]:
    """Extract standalone quantitative numbers (ignoring embedded formula/gene digits like CH3, H3K9, ERK1/2, 2-BP, cm^-2, Fig. 1)."""
    # Strip citations, unit exponents, isoform slashes, and chemical locants before extracting quantities
    cleaned = re.sub(r"\b(?:Fig\.?|Figs\.?|Figure|Table|Panel|Step)\s*\d+[a-z]?\b", " ", text, flags=re.IGNORECASE)
    # Strip unit exponents like cm^{-2}, cm^-2, mL^{-1}, s^{-1}, g^{-1}, m^{-2}, 10^{-3} exponent digits (keep mantissa/base if standalone)
    cleaned = re.sub(r"\b(?:cm|mm|nm|um|μm|m|L|mL|uL|μL|g|mg|ug|μg|mol|mmol|s|min|h|hr|K|V|A|W|Hz)\s*(?:\^\{?[−\-+]?\d+\}?|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[−\-]\d+)\b", " ", cleaned)
    cleaned = re.sub(r"\^\{[−\-+]?\d+\}", " ", cleaned)
    # Strip isoform slashes & hyphenated chemical locants (ERK1/2, 4EBP1/2, STAT5A/B, 2-BP, 4-HNE, 5-FU)
    cleaned = re.sub(r"\b[A-Za-zαβγμ][A-Za-z0-9αβγμ]*\d+/\d+[A-Za-z0-9]*\b", " ", cleaned)
    cleaned = re.sub(r"\b\d+[A-Za-z]?-[A-Z][A-Za-z0-9]*\b", " ", cleaned)
    cleaned = re.sub(r"[A-Za-zαβγμκλωΔ][A-Za-z0-9αβγμκλωΔ]*[\d₀₁₂₃₄₅₆₇₈₉]+[A-Za-z0-9]*", " ", cleaned)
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


def _unit_in_text(unit_norm: str, hay_norm: str, *, hay_raw: str = "") -> bool:
    """Verify unit occurrence with letter-boundary protection so 'uM' never matches inside 'human' or 'tumor'."""
    if not unit_norm:
        return True
    if unit_norm == "%":
        return "%" in hay_norm
    if unit_norm == "wtper mille" and ("wt‰" in hay_norm or "wt per mille" in hay_norm or "per mille" in hay_norm):
        return True
    if unit_norm in ("c", "°c") and ("°c" in hay_norm or "℃" in hay_raw or re.search(r"(?:\d\s*|deg\s*)c(?![a-z])", hay_norm) or "celsius" in hay_norm):
        return True
    # Letter-bounded match allows "10uM", "10 uM", "(uM)" while rejecting "human"/"tumor"/"sum"
    pat_b = rf"(?<![a-z]){re.escape(unit_norm)}(?![a-z])"
    if re.search(pat_b, hay_norm):
        return True
    compact = unit_norm.replace(" ", "").replace("-", "")
    if len(compact) >= 2:
        hay_c = re.sub(r"(\d|[a-z])\s*[-−]\s*(\d)", r"\1\2", hay_norm)
        if re.search(rf"(?<![a-z]){re.escape(compact)}(?![a-z])", hay_c):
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


_IRREGULAR_VERB_FAMILIES: tuple[tuple[str, ...], ...] = (
    ("bind", "binds", "binding", "bound"),
    ("drive", "drives", "driving", "drove", "driven"),
    ("lead", "leads", "leading", "led"),
    ("feed", "feeds", "feeding", "fed"),
    ("oxidiz", "oxidat"),
    ("catalyz", "catalyt", "catalys"),
    ("synthesiz", "synthes"),
    ("adsorb", "adsorpt"),
    ("cleav", "cleavage"),
    ("scaveng", "scavenging"),
    ("degrad", "degradation"),
    ("repress", "repression"),
    ("suppress", "suppression"),
    ("inhibit", "inhibition"),
    ("activat", "activation"),
)


def _word_starts_in_text(prefix: str, sn: str) -> bool:
    """Match a word/stem ONLY at a leading letter boundary so 'activat' never matches 'inactivates'."""
    if not prefix:
        return False
    if prefix.isascii():
        return bool(re.search(rf"(?<![a-z]){re.escape(prefix)}", sn))
    return prefix in sn


def verb_matches_sentence(verb: str, sentence: str, lexicon: dict[str, Any]) -> tuple[bool, str]:
    """Check if `verb` matches `sentence` verbatim OR via boundary-safe morphological stem/lemma family (JD1)."""
    if not verb.strip():
        return False, ""
    vn = normalize_text(verb)
    sn = normalize_text(sentence)

    # 1. Verbatim match (with leading letter boundary for ASCII so 'activates' never matches 'inactivates'!)
    if vn.isascii():
        if re.search(rf"(?<![a-z]){re.escape(vn)}(?![a-z])", sn):
            return True, vn
    elif vn in sn:
        return True, vn

    # 2. Stem / morphological root / irregular-lemma match on each word of verb phrase
    v_words = [
        w
        for w in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", vn)
        if (len(w) >= 3 if w.isascii() else len(w) >= 2) and w not in ("the", "and", "may", "can", "for", "with", "into", "from")
    ]
    if v_words:
        all_hit = True
        matched_parts: list[str] = []
        for vw in v_words:
            root = _stem_root(vw)
            if _word_starts_in_text(vw, sn) or (len(root) >= 4 and _word_starts_in_text(root, sn)):
                matched_parts.append(root)
                continue
            found_stem = False
            # Irregular / morphological lemma families (bind/bound, drive/drove, oxidiz/oxidat, etc.)
            for fam in _IRREGULAR_VERB_FAMILIES:
                if any(vw.startswith(f) or f.startswith(vw) for f in fam):
                    hit_f = next((f for f in fam if _word_starts_in_text(f, sn)), None)
                    if hit_f:
                        matched_parts.append(hit_f)
                        found_stem = True
                        break
            if not found_stem:
                # Polarity stem families (allow len>=2 for CJK stems, len>=4 for ASCII with leading boundary)
                for stems in lexicon.get("polarity_stems", {}).values():
                    for st in stems:
                        stn = normalize_text(st)
                        min_len = 4 if stn.isascii() else 2
                        if len(stn) >= min_len and (vw.startswith(stn) or (not stn.isascii() and stn in vw)) and _word_starts_in_text(stn, sn):
                            matched_parts.append(stn)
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
    v_toks = re.findall(r"[a-z0-9\-]+|[\u4e00-\u9fff]+", vn)
    for cls, stems in lexicon.get("polarity_stems", {}).items():
        for st in stems:
            stn = normalize_text(st)
            if not stn:
                continue
            if " " in stn:
                if re.search(rf"(?<![a-z]){re.escape(stn)}(?![a-z])", vn) if stn.isascii() else (stn in vn):
                    classes.add(cls)
                    break
            elif not stn.isascii():
                # CJK substring match catches compound verbs like "诱导降解", "显著抑制", "促进激活"
                if stn in vn:
                    classes.add(cls)
                    break
            else:
                if any(w.startswith(stn) or w == stn for w in v_toks if w.isascii()):
                    classes.add(cls)
                    break
    return classes


def _has_ok(edge: EdgeSpec, tag: str) -> bool:
    """Return True if `tag` is listed in comma/space-separated `edge.ok` (e.g. `ok=sign,perturbation`)."""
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
_CASE_RNAI_RE = re.compile(r"(?<![A-Za-z0-9])(?:sh|si)([A-Z0-9][A-Za-z0-9αβγδ\-_/]{1,15})(?![A-Za-z0-9])")
_LOWER_RNAI_RE = re.compile(r"(?<![a-z0-9])(?:sh|si)([a-z0-9αβγδ\-_/]{2,16})(?![a-z0-9])")


def _find_rnai_matches(text_norm: str, text_raw: Optional[str] = None) -> list[tuple[int, str, str]]:
    """Find genuine sh<Gene>/si<Gene> RNAi shorthands without false-firing on SILAC/SIRT1/SHP2/significantly/showed.

    When raw mixed-case prose is available, requires lowercase 'sh'/'si' followed by an uppercase letter or digit
    (matching standard scientific notation sh4EBP1/2, siGPX4, shACACA while rejecting SILAC, SIRT1, SHP2, Showed, Since).
    Falls back to digit-or-stopword-guarded lowercase matching only when caller provides already-lowercased text.
    """
    out: list[tuple[int, str, str]] = []
    use_case_sensitive = bool(text_raw and any("A" <= ch <= "Z" for ch in text_raw))
    if use_case_sensitive and text_raw is not None:
        for m in _CASE_RNAI_RE.finditer(text_raw):
            full_l = m.group(0).lower()
            stem_l = m.group(1).lower()
            if stem_l in _RNAI_CTRL_STEMS or full_l in _RNAI_ENGLISH_SKIP:
                continue
            out.append((m.start(), full_l, stem_l))
        return out
    src = text_norm or ""
    for m in _LOWER_RNAI_RE.finditer(src):
        full_l = m.group(0)
        stem_l = m.group(1)
        if full_l in _RNAI_ENGLISH_SKIP or stem_l in _RNAI_CTRL_STEMS:
            continue
        if full_l.startswith(("sh", "si")) and stem_l.startswith(("scr", "ctrl", "control", "nt", "nc", "neg", "gfp", "luc", "con", "veh", "mock")):
            continue
        has_digit = any(ch.isdigit() for ch in stem_l)
        if not has_digit and (_RNAI_ENGLISH_SUFFIX_RE.search(full_l) or len(full_l) >= 7):
            continue
        out.append((m.start(), full_l, stem_l))
    return out


_LOSS_PERT_NODE_RE = re.compile(
    r"(?:\b(?:deplet\w*|knockout|knock-?out|knockdown|knock-?down|dko|ko|deletion|deleted|"
    r"inhibit(?:or|ion)|antagonist|deficien\w*|silenc\w*|ablat\w*|blockade|loss\s+of)\b"
    r"|敲除|敲低|缺失|抑制剂|阻断剂|失活)",
    re.IGNORECASE,
)


_INTRINSIC_WT_ACTION_RE = re.compile(
    r"(?:\b(?:scaveng\w*|detoxif\w*|neutraliz\w*|sanitiz\w*|degrad\w*|cleav\w*|consum\w*|catalyz\w*|eliminat\w*|sequester\w*|buffer\w*)\b"
    r"|清除|淬灭|降解|中和|解毒)",
    re.IGNORECASE,
)

_DIRECT_MECH_VERB_RE = re.compile(
    r"(?:\b(?:phosphorylat\w*|palmitoylat\w*|depalmitoylat\w*|ubiquitinat\w*|acetylat\w*|methylat\w*|demethylat\w*|"
    r"inhibit\w*|repress\w*|restrict\w*|silenc\w*|activat\w*|bind\w*|bound|scaveng\w*|detoxif\w*|catalyz\w*|cleav\w*|consum\w*)\b"
    r"|磷酸化|棕榈酰化|泛素化|抑制|激活|结合|清除|催化)",
    re.IGNORECASE,
)

_STRONG_GENETIC_LOF_RE = re.compile(
    r"(?:\b(?:knockout|knock-?out|knockdown|knock-?down|deplet\w*|delet\w*|deficien\w*|genetic\s+silenc\w*|gene\s+silenc\w*|ablat\w*|"
    r"loss\s+of|absence\s+of|lack\s+of|shrna|sirna|crispri|crispr[- /]?cas9|dko|tko|ko|kd|null|dominant-negative)\b"
    r"|敲除|敲低|缺失|耗竭|基因沉默)",
    re.IGNORECASE,
)


def _has_strong_genetic_lof(text_norm: str, text_raw: Optional[str] = None) -> bool:
    if _STRONG_GENETIC_LOF_RE.search(text_norm or ""):
        return True
    return bool(_find_rnai_matches(text_norm, text_raw))


def _src_node_is_loss_perturbation(src_node: Optional[NodeSpec], cited_norm: str = "") -> bool:
    """Return True when the edge source node ITSELF represents a loss-of-function or chemical/genetic inhibitor."""
    if src_node is None:
        return False
    if (src_node.ntype or "").strip().lower() in ("drug", "inhibitor"):
        return True
    blob = f"{src_node.label} {src_node.aka}"
    if _LOSS_PERT_NODE_RE.search(blob) or _find_rnai_matches(normalize_text(blob), blob):
        return True
    if cited_norm:
        primary_label = re.sub(r"\([^)]*\)", " ", src_node.label).strip() or src_node.label
        toks = _extract_label_entities(primary_label, src_node.aka)[:2]
        for tok in toks:
            if len(tok) < 2:
                continue
            esc = re.escape(tok)
            if re.search(
                rf"(?:\b{esc}\b\s*,?\s+(?:an?\s+)?(?:[a-z]+\s+){{0,2}}(?:inhibitor|antagonist|blocker)\b"
                rf"|\b(?:inhibitor|antagonist|blocker)\s+{esc}\b"
                rf"|\b(?:inhibition|blockade|impairment)\s+of\b[^.;]{{1,55}}\b(?:with|by)\s+(?:the\s+)?(?:[a-z0-9\-]+\s+){{0,2}}{esc}\b"
                rf"|\b(?:pre-?treatment|treated)\b[^.;]{{0,45}}\bwith\s+(?:the\s+)?(?:[a-z0-9\-]+\s+){{0,2}}{esc}\b)",
                cited_norm,
            ):
                return True
    return False


def _why_contradicts_op(why_text: str, op: str) -> str:
    """Return explanation if `why=` explicitly states the opposite net polarity from `op`."""
    wn = normalize_text(why_text)
    if not wn or op not in ("->", "-|"):
        return ""
    # Skip perturbation-logic explanations that legitimately mention both loss and opposite change
    if any(k in wn for k in ("loss of", "knockout", "knockdown", "deplet", "lof", "revers", "rescue")):
        return ""
    neg_net = re.search(r"\b(?:is\s+inhibitory|inhibitory\s+phosphorylation|net\s+inhib|inactivates|represses|inhibits\s+activity)\b", wn)
    pos_net = re.search(r"\b(?:is\s+activating|activating\s+phosphorylation|net\s+activ|activates\s+activity)\b", wn)
    if op == "->" and neg_net and not pos_net:
        return f"why={why_text[:80]!r} states inhibitory net effect but edge draws '->'"
    if op == "-|" and pos_net and not neg_net:
        return f"why={why_text[:80]!r} states activating net effect but edge draws '-|'"
    return ""


def _detect_perturbation_kind(
    sentence_norm: str,
    lexicon: dict[str, Any],
    src_node: Optional[NodeSpec] = None,
    sentence_raw: Optional[str] = None,
) -> Optional[str]:
    """Return 'loss', 'gain', or None using nearest cue distance to `src_node` (handles GOF rescue in KO background)."""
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
        # Never let generic "crispr" match "crispra" (CRISPR activation = gain-of-function!)
        if cue_norm == "crispr":
            hits = [m.start() for m in re.finditer(r"(?<![a-z0-9])crispr(?:i|[- /]?cas9)?(?![a-z0-9])", sentence_norm)]
        elif cue_norm.isascii() and len(cue_norm) <= 4 and " " not in cue_norm:
            hits = [m.start() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(cue_norm)}(?![a-z0-9])", sentence_norm)]
        elif cue_norm.isascii():
            hits = [m.start() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(cue_norm)}(?![a-z0-9])", sentence_norm)]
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
    # Recognize genuine sh<Gene>/si<Gene> RNAi shorthand (case-sensitive when raw text is present; never fires on SILAC/showed/significantly!)
    for pos_r, _full_r, _stem_r in _find_rnai_matches(sentence_norm, sentence_raw):
        if not src_positions:
            loss_dists.append(pos_r)
        else:
            ds = [abs(pos_r - sp) for sp in src_positions if abs(pos_r - sp) <= 85]
            if ds:
                loss_dists.append(min(ds))

    gain_dists: list[int] = []
    for cue in lexicon.get("perturbation_gain_cues", []):
        d = _nearest_cue_dist(normalize_text(cue))
        if d is not None:
            gain_dists.append(d)

    if gain_dists and loss_dists:
        return "gain" if min(gain_dists) < min(loss_dists) else "loss"
    if loss_dists:
        return "loss"
    if gain_dists:
        return "gain"
    return None


_PASSIVE_NEG_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|does|did|do|can|could|will|would|may|might)?\s*"
    r"(?:not|never|no\s+longer)\s+(?:[a-z]+\s+){0,2}"
    r"(?:inhibit|activat|regulat|phosphorylat|bind|induc|promot|suppress|block|affect|requir|caus|driv|trigger|enhanc|reduc|degrad|cleav|palmitoylat)\w*",
    re.IGNORECASE,
)


def _detect_negation_near_verb(sentence_norm: str, verb_norm: str, lexicon: dict[str, Any]) -> Optional[str]:
    """Check pre-verb negation cues and passive negations near the trigger verb (avoiding post-verb 'without affecting Y' and emphatic 'not only')."""
    # Mask non-negating emphatic idioms ("not only enhances", "not merely", "不仅促进") before negation scanning
    clean_sent = re.sub(r"\bnot\s+(?:only|merely|just|solely)\b", "emphatically", sentence_norm)
    clean_sent = re.sub(r"(?:不仅|不只|不但|不止)", "emphatically", clean_sent)
    vn = normalize_text(verb_norm)
    root = _stem_root(vn.split()[0]) if vn else ""
    pos = -1
    if root:
        if root.isascii():
            m = re.search(rf"(?<![a-z]){re.escape(root)}", clean_sent)
            pos = m.start() if m else -1
        else:
            pos = clean_sent.find(root)
    # Pre-verb focused window so "activates X without affecting Y" never poisons "activates"
    window = clean_sent[max(0, pos - 55) : pos + 14] if pos >= 0 else clean_sent
    for cue in lexicon.get("negation_cues", []):
        cn = normalize_text(cue)
        if not cn:
            continue
        if cn.isascii():
            if re.search(rf"(?<!\w){re.escape(cn)}(?!\w)", window):
                return cue
        elif cn in window:
            return cue
    mp = _PASSIVE_NEG_RE.search(clean_sent[max(0, pos - 45) : pos + 35] if pos >= 0 else clean_sent)
    if mp:
        return mp.group(0).strip()
    return None


def _detect_hedge(sentence_norm: str, lexicon: dict[str, Any], verb_norm: str = "") -> Optional[str]:
    """Detect epistemic hedge cues near the trigger verb with trailing word boundaries (never matching 'May 2024' or 'inferior')."""
    vn = normalize_text(verb_norm)
    root = _stem_root(vn.split()[0]) if vn else ""
    pos = -1
    if root:
        if root.isascii():
            m = re.search(rf"(?<![a-z]){re.escape(root)}", sentence_norm)
            pos = m.start() if m else -1
        else:
            pos = sentence_norm.find(root)
    window = sentence_norm[max(0, pos - 75) : pos + 75] if pos >= 0 else sentence_norm
    for cue in lexicon.get("hedge_cues", []):
        cn = normalize_text(cue).strip()
        if not cn:
            continue
        if cn.isascii():
            # Allow stem-prefix cues like "speculat" to match "speculate/speculative", while requiring exact word end on short words ("may", "infer")
            if cn == "may":
                for mm in re.finditer(r"(?<!\w)may(?!\w)", window):
                    after = window[mm.end() : mm.end() + 12]
                    # Skip calendar dates ("May 2024", "May 15")
                    if re.match(r"^\s+\d{1,4}\b", after):
                        continue
                    return "may"
            elif cn in ("speculat",):
                if re.search(rf"(?<!\w){re.escape(cn)}[a-z]*(?!\w)", window):
                    return cn
            elif re.search(rf"(?<!\w){re.escape(cn)}(?!\w)", window):
                return cn
        elif cn in window:
            return cn
    return None


def _entity_positions_in_text(node: Optional[NodeSpec], text_norm: str) -> list[int]:
    if node is None:
        return []
    # Prefer the primary entity (before parenthetical location/site gloss like "C2 Oxygenates (Cu Sites)")
    # so a compartment/site gloss never overrides the node's own subject/object position in JD3.
    primary_raw = re.split(r"[（(]", node.label, maxsplit=1)[0].strip()
    primary_cands = _extract_label_entities(primary_raw, "") if primary_raw else []
    fallback_cands = [c for c in _extract_label_entities(node.label, node.aka) if c not in primary_cands]

    def _find_pos(pool: list[str]) -> list[int]:
        pos_out: list[int] = []
        for c in pool[:3]:
            if not c:
                continue
            if c.isascii():
                for m in re.finditer(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", text_norm):
                    pos_out.append(m.start())
            else:
                idx = text_norm.find(c)
                while idx >= 0:
                    pos_out.append(idx)
                    idx = text_norm.find(c, idx + len(c))
        return sorted(set(pos_out))

    prim_pos = _find_pos(primary_cands)
    return prim_pos if prim_pos else _find_pos(fallback_cands)


def _entity_pos_in_sentence(node: Optional[NodeSpec], sentence_norm: str) -> int:
    pos_list = _entity_positions_in_text(node, sentence_norm)
    return pos_list[0] if pos_list else -1


_AGENT_NOUN_RE = re.compile(
    r"(?:inhibitor|activator|repressor|suppressor|promoter|inducer|regulator|scavenger|blocker|enhancer|mediator|sensor|receptor|transporter|carrier|catalyst|effector)s?$",
    re.IGNORECASE,
)


def _detect_direction_conflict(
    edge: EdgeSpec,
    src_node: Optional[NodeSpec],
    dst_node: Optional[NodeSpec],
    sentence_norm: str,
    lexicon: dict[str, Any],
) -> Optional[str]:
    """Check passive voice, agent modifiers & active-voice reversals per clause across all entity occurrences (JD3)."""
    if edge.op in ("--", "<->"):
        return None

    clauses = [
        cl.strip()
        for cl in re.split(r"(?:;|\.\s|\bwhile\b|\bwhereas\b|\balthough\b|\bhowever\b|[；。])", sentence_norm)
        if cl.strip()
    ]
    if not clauses:
        return None

    for clause in clauses:
        s_positions = _entity_positions_in_text(src_node, clause)
        d_positions = _entity_positions_in_text(dst_node, clause)
        if not s_positions or not d_positions:
            continue
        # Guard overlapping primary-token variants (e.g. 'Gli1(S941E)' vs 'Gli1' or 'p-STAT3' vs 'STAT3'):
        # identical start positions represent the SAME entity mention, not a reversed src/dst pair.
        shared_pos = set(s_positions) & set(d_positions)
        if shared_pos:
            s_uniq = [p for p in s_positions if p not in shared_pos]
            d_uniq = [p for p in d_positions if p not in shared_pos]
            if not s_uniq and not d_uniq:
                continue
            if s_uniq:
                s_positions = s_uniq
            if d_uniq:
                d_positions = d_uniq

        # 1. Explicit passive construction ("X is inhibited/activated/phosphorylated by Y", "X被Y磷酸化", "X由Y激活"):
        for pat in lexicon.get("passive_patterns", []):
            is_cjk_pat = any(ord(ch) > 127 for ch in pat)
            for m in re.finditer(pat, clause):
                cue_pos = m.start()
                s_before = [p for p in s_positions if p < cue_pos and (cue_pos - p) <= 95]
                if is_cjk_pat:
                    # Chinese passive "被<AGENT><VERB>" encloses the agent inside m.start()..m.end()
                    d_after = [p for p in d_positions if m.start() < p < m.end() + 18]
                else:
                    d_after = [p for p in d_positions if p >= m.end() and (p - m.end()) <= 55]
                if not (s_before and d_after):
                    continue
                d_near = min(d_after)
                # Guard against chained passives ("A is activated by B, which is regulated by C"): no extra 'by' before dst
                if not is_cjk_pat and re.search(r"\bby\b", clause[m.end() : d_near]):
                    continue
                return f"passive voice '{m.group(0)}' places source '{edge.src}' as passive target of '{edge.dst}'"

        # 2. Hyphenated / Chinese agent modifier ("Y-induced X", "Y诱导的X"):
        for pat in lexicon.get("agent_modifier_patterns", []):
            for m in re.finditer(pat, clause):
                cue_pos = m.start()
                d_before = [p for p in d_positions if p < cue_pos and (cue_pos - p) <= 24]
                s_after = [p for p in s_positions if p >= m.end() and (p - m.end()) <= 45]
                if d_before and s_after:
                    return f"agent modifier '{m.group(0)}' places '{edge.dst}' as agent acting on '{edge.src}'"

        # 3. Simple active-voice subject-verb-object reversal ("<dst> <verb> <src>" without passive/preposition/noun forms):
        if edge.verb.strip() and edge.basis not in ("perturbation", "figure", "workorder"):
            v_tok0 = normalize_text(edge.verb.strip().split()[0])
            if v_tok0.isascii():
                v_root = _stem_root(v_tok0)
                if len(v_root) < 4:
                    continue
                v_iter = list(re.finditer(rf"(?<![a-z]){re.escape(v_root)}[a-z]{{0,7}}(?![a-z])", clause))
            else:
                # Enable CJK active-voice reversal check for 2+ char CJK verbs ("抑制", "激活", "促进")
                if len(v_tok0) < 2:
                    continue
                v_iter = list(re.finditer(re.escape(v_tok0), clause))
            for vm in v_iter:
                v_pos = vm.start()
                v_word = vm.group(0)
                if v_word.isascii():
                    if re.search(r"(?:tion|sion|ment|sis|ity|ance|ence|ing)$", v_word) or _AGENT_NOUN_RE.search(v_word):
                        continue
                d_before = [p for p in d_positions if p < v_pos]
                s_after = [p for p in s_positions if p >= vm.end()]
                if not (d_before and s_after):
                    continue
                d_near = max(d_before)
                s_near = min(s_after)
                if (s_near - d_near) > 95:
                    continue
                before_v = clause[d_near:v_pos]
                after_v = clause[vm.end() : s_near]
                if v_word.isascii():
                    if re.search(r"\b(?:is|are|was|were|be|been|being)\b", before_v):
                        continue
                    if re.search(r"\b(?:by|from)\b", after_v):
                        continue
                    if re.match(r"^\s*of\b", after_v):
                        continue
                    if re.search(r"(?:of|for|in|at|with|via|by)\s+$", before_v):
                        continue
                else:
                    if any(mk in before_v for mk in ("被", "由", "受")):
                        continue
                return f"active voice '{v_word}' places '{edge.dst}' as subject acting on '{edge.src}' (reversed direction)"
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


_BIO_ONLY_NODE_TYPES = {"protein", "kinase", "enzyme", "phosphatase", "receptor", "gene", "tf", "cell", "organelle"}
_INORGANIC_SITE_RE = re.compile(
    r"(?:\b(?:surface\s+site|metal\s+site|catalytic\s+surface|catalyst|electrode|anode|cathode|electrolyte|semiconductor|perovskite|crystal\s+facet|tio2|sno2|zno|al2o3|sio2|fe2o3|mxene|graphene|zeolite|mof)\b"
    r"|\b(?:ag(?!\s+(?:presentation|recognition|binding|specific)\b|-(?:specific|presenting|binding|loaded|pulsed|receptor|induced|driven|activated)\b)|cu|pt|au|pd|ni|fe|co(?!-?(?:factor|stimul|localiz|regulat|express|receptor|transport|cultur|immun|ip)\w*\b)|zn|ti|ir|ru|rh|sn|bi|al|si)\b[^.;,]{0,20}\b(?:site|surface|catalyst|cluster|layer|electrode|facet|slab)\b)",
    flags=re.I,
)
_NON_BIO_CELL_RE = re.compile(
    r"\b(?:solar|fuel|battery|electrochemical|photovoltaic|galvanic|electrolytic|flow|tandem|unit|load|half|h-type)\s+cells?\b",
    flags=re.I,
)
_BIO_DOMAIN_GUARD_RE = re.compile(
    r"\b(?:protein|kinase|enzyme|receptor|gene|transcript|dna|rna|mrna|cell|nucleus|membrane|phosphoryl|methylat|ubiquitin|peptide|antibody|antigen|metalloprotein|metalloenzyme|heme|cytochrome|fe-s|iron-sulfur|fe\d+s\d+\s+cluster|moco|molybdenum\s+cofactor|zinc\s+(?:finger|binding|active)|zn\s+active\s+site|cu[ab]\s+(?:site|center)|co-?factor|binding\s+site|catalytic\s+pocket|ferredoxin|aconitase|(?:cuzn|fe|mn)?sod\d+|flavin|nadph|atp|mitochondri\w*|chloroplast|ribosom\w*|dehydrogenase|oxidase|reductase|synthase|polymerase|catalase|peroxidase|laccase|fdh|gox|caco-?2|epithelial|endothelial|lipid\s+nanoparticle|liposome)\b",
    flags=re.I,
)
_PERT_STOP_WORDS = {
    "the", "a", "an", "its", "their", "this", "that", "these", "those", "our", "of", "in", "by",
    "genetic", "functional", "pharmacological", "chemical", "cellular", "specific", "complete",
    "partial", "selective", "conditional", "endogenous", "exogenous", "enhanced", "reduced",
    "cell", "cells", "cancer", "tumor", "lung", "human", "mouse", "mice", "gene", "genes",
    "protein", "proteins", "expression", "level", "levels", "activity", "effect", "effects",
    "anti", "metastasis", "migration", "invasion", "signaling", "pathway", "function", "marker",
    "markers", "epithelial", "mesenchymal", "surface", "sites",
    "aggravates", "aggravated", "promotes", "promoted", "inhibits", "inhibited", "reduces", "reduced",
    "increases", "increased", "induces", "induced", "suppresses", "suppressed", "triggers", "triggered",
    "causes", "caused", "leads", "led", "drives", "drove", "markedly", "significantly", "strongly",
}


def _check_node_type_domain(node: NodeSpec) -> Optional[str]:
    """Generic cross-domain node-type audit (NT1): catch biological types applied to inorganic/metal sites or layers."""
    nt = (node.ntype or "default").strip().lower()
    if nt not in _BIO_ONLY_NODE_TYPES:
        return None
    raw_lbl = f"{node.label} {node.aka}".strip()
    bio_check_lbl = _NON_BIO_CELL_RE.sub(" device ", raw_lbl)
    if _INORGANIC_SITE_RE.search(raw_lbl) and not _BIO_DOMAIN_GUARD_RE.search(bio_check_lbl):
        return (
            f"node '{node.id}' ({node.label!r}) uses biological type={nt!r} for a non-biological site/catalyst/material; "
            "use a discipline-appropriate type (site, surface, catalyst, material, intermediate, molecule) or neutral type=entity"
        )
    return None


def _extract_perturbed_targets(sentence_norm: str, sentence_raw: Optional[str] = None) -> list[str]:
    """Extract normalized entity tokens directly attached to perturbation cues in a cited sentence."""
    targets: list[str] = []

    def _add_span(span: str) -> None:
        cleaned = re.sub(r"[^a-z0-9αβγδ\u4e00-\u9fff\-_/]+", " ", span).strip()
        toks = [t for t in cleaned.split() if len(t) >= 2 and t not in _PERT_STOP_WORDS]
        if not toks:
            return
        # Prefer compact technical identifier tokens first, then joined phrase
        for tok in toks:
            if tok not in targets:
                targets.append(tok)
        joined = " ".join(toks[:2])
        if len(toks) >= 2 and joined not in targets:
            targets.append(joined)

    # 1. Post-nominal English: "loss/deletion/.../overexpression/crispra activation/rescue of <ENTITY> [, <E2>, and <E3>]"
    for m in re.finditer(
        r"\b(?:loss|deletion|deficiency|knockout|knockdown|depletion|ablation|silencing|inhibition|inactivation|"
        r"overexpression|re-?expression|rescue|mutation|crispra(?:\s+activation)?|crispri(?:\s+repression)?|"
        r"ectopic\s+expression|forced\s+expression|knock-?in|upregulation)\s+of\s+([a-z0-9αβγδ\-_/]+(?:(?:\s*,\s*|\s+(?:and|or)\s+|\s+)[a-z0-9αβγδ\-_/]+){0,4})",
        sentence_norm,
    ):
        for piece in re.split(r"\s*,\s*|\s+(?:and|or)\s+", m.group(1)):
            _add_span(piece)

    # 2. Pre-nominal & hyphenated English: "<ENTITY>[- ]loss/deficiency/deficient/deletion/knockout/knockdown/KO/..."
    for m in re.finditer(
        r"\b([a-z0-9αβγδ\-_/]{2,24})(?:\s+|-)((?:loss|deficiency|deficient|deletion|deleted|knockout|knockdown|depletion|depleted|ablation|ko|dko|tko|kd|null|overexpression|re-?expression|rescue|mutant|mutation|silencing|inactivation|inhibition|treatment|blockade))\b",
        sentence_norm,
    ):
        _add_span(m.group(1))

    # 2b. RNAi prefix shorthand: sh<Gene> / si<Gene> (case-sensitive when raw text available; never fires on SILAC/showed/significantly!)
    for _pos_r, full_tok, stem_tok in _find_rnai_matches(sentence_norm, sentence_raw):
        _add_span(full_tok)
        _add_span(stem_tok)

    # 3. Active rescue / restoration subject: "<ENTITY> (almost|largely|significantly)? rescued/restored/reversed ..."
    for m in re.finditer(
        r"\b([a-z0-9αβγδ\-_/]{2,24})\s+(?:(?:almost|largely|significantly|markedly|effectively|completely)\s+)?(?:rescued|restored|reversed|mimics|mimicked)\b",
        sentence_norm,
    ):
        _add_span(m.group(1))

    # 4. Chinese perturbation targets: "敲除/敲低/缺失/过表达/回补 <ENTITY>" or "<ENTITY> 敲除/敲低/缺失" (ASCII or CJK)
    for m in re.finditer(r"(?:敲除|敲低|缺失|删除|过表达|回补|抑制)\s*([a-z0-9αβγδ\-_/]{2,20}|[\u4e00-\u9fff]{2,8})", sentence_norm):
        _add_span(m.group(1))
    for m in re.finditer(r"([a-z0-9αβγδ\-_/]{2,20}|[\u4e00-\u9fff]{2,8})\s*(?:敲除|敲低|缺失|删除|过表达|回补)", sentence_norm):
        _add_span(m.group(1))

    # 5. Pharmacological / chemical perturbation agents ("inhibition of ... with/by <DRUG> [or/and <DRUG2>]", "treatment ... with <DRUG>", "<DRUG>, an inhibitor of ...")
    for m in re.finditer(
        r"\b(?:inhibition|blockade|impairment|suppression|ablation|silencing)\s+of\b[^.;]{1,65}?\b(?:with|by|using)\s+(?:the\s+)?(?:[a-z0-9\-]+\s+){0,2}?([a-z0-9αβγδ\-_/]{2,24})(?:\s*(?:,|or|and)\s*([a-z0-9αβγδ\-_/]{2,24}))?\b",
        sentence_norm,
    ):
        _add_span(m.group(1))
        if m.group(2):
            _add_span(m.group(2))
    for m in re.finditer(
        r"\b(?:pre-?treatment|treated|treating)\b[^.;]{0,55}?\bwith\s+(?:the\s+)?(?:[a-z0-9\-]+\s+){0,2}?([a-z0-9αβγδ\-_/]{2,24})(?:\s*(?:,|or|and)\s*([a-z0-9αβγδ\-_/]{2,24}))?\b",
        sentence_norm,
    ):
        _add_span(m.group(1))
        if m.group(2):
            _add_span(m.group(2))
    for m in re.finditer(
        r"\b([a-z0-9αβγδ\-_/]{2,24})\s*,?\s+(?:an?\s+)?(?:specific\s+|selective\s+|potent\s+)?(?:inhibitor|antagonist|blocker|agonist)\s+of\b",
        sentence_norm,
    ):
        _add_span(m.group(1))
    # 6. Passive impairment/loss subject ("<ENTITY> [... system] was impaired/depleted/inhibited/knocked out")
    for m in re.finditer(
        r"\b([a-z0-9αβγδ\-_/]+(?:\s+[a-z0-9αβγδ\-_/]+){0,4})\s+(?:was|were|is|are)\s+(?:impaired|inhibited|depleted|deleted|silenced|ablated|blocked|knocked\s+(?:out|down))\b",
        sentence_norm,
    ):
        _add_span(m.group(1))

    return targets


def _entity_matches_perturbed(src_id: str, src_ents: list[str], perturbed_targets: list[str]) -> bool:
    """Return True if edge source matches any extracted perturbed entity token in the cited sentence."""
    cands = [normalize_text(src_id)] + [normalize_text(t) for t in src_ents if t]
    cands = [c for c in cands if len(c) >= 2 and c not in _PERT_STOP_WORDS]
    for pt in perturbed_targets:
        pt_c = re.sub(r"[\s\-_/]+", "", pt)
        for c in cands:
            c_c = re.sub(r"[\s\-_/]+", "", c)
            if c == pt or (len(c_c) >= 3 and (c_c == pt_c or c_c in pt_c or pt_c in c_c)):
                return True
            # Greek alpha/beta normalization (e.g. ampka2 <-> ampkα2)
            c_g = c_c.replace("α", "a").replace("β", "b")
            pt_g = pt_c.replace("α", "a").replace("β", "b")
            if len(c_g) >= 3 and (c_g == pt_g or c_g in pt_g or pt_g in c_g):
                return True
    return False


def audit_ledger_evidence(
    ledger: Ledger,
    units: list[EvidenceUnit],
    lexicon: Optional[dict[str, Any]] = None,
    verified_calc_numbers: Optional[set[str]] = None,
) -> EvidenceAudit:
    """Run PR1-PR5, JD1-JD6, RL1-RL2, and NT1 across every group, node, and edge in `ledger`."""
    lex = lexicon or load_lexicon()
    calc_nums = set(verified_calc_numbers or set())
    unit_map = {u.id: u for u in units}
    all_raw_text = "\n".join(u.text for u in units)
    all_norm_text = normalize_text(all_raw_text)
    nmap = ledger.node_map()

    audit = EvidenceAudit()
    pr_fails: dict[str, list[str]] = {"PR1": [], "PR2": [], "PR3": [], "PR4": [], "PR5": []}
    jd_fails: dict[str, list[str]] = {f"JD{i}": [] for i in range(1, 8)}
    jd_warns: dict[str, list[str]] = {f"JD{i}": [] for i in range(1, 8)}
    rl_fails: dict[str, list[str]] = {"RL1": [], "RL2": []}
    nt_fails: list[str] = []
    has_primary_pdf = any(u.id.startswith("A:") for u in units)
    ok_override_edges = 0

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
        missing_units = [ut for ut in u_toks if not _unit_in_text(ut, all_norm_text, hay_raw=all_raw_text)]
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

        # Grade strong vs weak: strong if primary entity appears in cited unit (or neighbor);
        # composite workflow/compartment group headers whose constituent terms are all verified in materials are strong.
        if not ents or any(_term_in_text(e, cited_norm) for e in ents):
            return "strong"
        if is_group and not missing_ents and len(ents) >= 2:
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

    _FAB_STAT_RE = re.compile(
        r"(?:\bp\s*[<≤=]\s*0?\.\d+\b|\bn\s*=\s*\d+\b|\b(?:r2|r\^2|r²)\s*=\s*0?\.\d+\b)",
        re.IGNORECASE,
    )

    def _audit_auxiliary_text_stats(elem_id: str, aux_text: str, line_no: int, *, check_all_nums: bool = False) -> None:
        """Audit subtitle / edge.label / title / caption for fabricated statistics (p<0.05, n=3) or ungrounded numbers/units."""
        if not aux_text or not aux_text.strip():
            return
        # 1. Always reject fabricated p-values / sample sizes absent from all source materials
        for sm in _FAB_STAT_RE.finditer(aux_text):
            st_nums = _extract_numbers(sm.group(0))
            if st_nums and any(n not in calc_nums and not _number_in_text(n, all_raw_text) for n in st_nums):
                msg = f"{elem_id} contains ungrounded statistic {sm.group(0)!r} absent from all materials"
                audit.attention.append(AttentionItem("PR3", line_no, elem_id, "fail", msg, resolution="Remove fabricated statistic or cite source"))
                pr_fails["PR3"].append(f"L{line_no} {elem_id}: {sm.group(0)!r}")
        if check_all_nums:
            miss_n = [n for n in _extract_numbers(aux_text) if n not in calc_nums and not _number_in_text(n, all_raw_text)]
            if miss_n:
                msg = f"{elem_id} contains number(s) absent from all materials: {', '.join(miss_n)}"
                audit.attention.append(AttentionItem("PR3", line_no, elem_id, "fail", msg, resolution="Verify number against materials or declare calc"))
                pr_fails["PR3"].append(f"L{line_no} {elem_id}: {miss_n}")
            miss_u = [ut for ut in _extract_units(aux_text) if not _unit_in_text(ut, all_norm_text, hay_raw=all_raw_text)]
            if miss_u:
                msg = f"{elem_id} contains unit(s) absent from all materials: {', '.join(miss_u)}"
                audit.attention.append(AttentionItem("PR4", line_no, elem_id, "fail", msg, resolution="Use exact unit from source materials"))
                pr_fails["PR4"].append(f"L{line_no} {elem_id}: {miss_u}")

    # 2. Audit nodes (provenance + subtitle PR3/PR4 + NT1 cross-domain node-type check)
    for n in ledger.nodes:
        strength = check_entity_provenance(n.id, n.label, n.aka, n.sources, n.line_no, is_group=False)
        audit.element_strength[n.id] = strength
        if strength == "none":
            audit.dropped_node_ids.add(n.id)
        elif n.subtitle:
            _audit_auxiliary_text_stats(f"{n.id}.subtitle", n.subtitle, n.line_no, check_all_nums=True)
        nt_err = _check_node_type_domain(n)
        if nt_err:
            audit.attention.append(AttentionItem(
                "NT1", n.line_no, n.id, "fail", nt_err,
                resolution="Use a discipline-appropriate node type (site, surface, catalyst, material, intermediate, molecule) or neutral type=entity",
            ))
            nt_fails.append(f"L{n.line_no} {n.id}: {nt_err}")

    # Audit figure title and captions for fabricated stats (p < 0.05, n = 3)
    if ledger.figure and ledger.figure.title:
        _audit_auxiliary_text_stats("figure.title", ledger.figure.title, ledger.figure.line_no, check_all_nums=False)
    for cap in ledger.captions:
        _audit_auxiliary_text_stats(f"caption-L{cap.line_no}", cap.text, cap.line_no, check_all_nums=False)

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
        expanded_norm = normalize_text(" ".join(u.text for u in expanded_units))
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
            bad_c_units = [ut for ut in _extract_units(e.cond) if not _unit_in_text(ut, all_norm_text, hay_raw=all_raw_text)]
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

        if e.label:
            _audit_auxiliary_text_stats(f"{e.id}.label", e.label, e.line_no, check_all_nums=True)

        # RL2: containment must NEVER be drawn as an edge (allow 'localizes to' on translocation '=>' and guard '组成型')
        pols = classify_verb_polarity(e.verb, lex)
        vn_edge = normalize_text(e.verb)
        is_transloc_localize = (e.op == "=>" and "localizes to" in vn_edge)
        is_constitutive_cn = ("组成型" in vn_edge)
        if "containment" in pols and not is_transloc_localize and not is_constitutive_cn:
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

        # Restrict basis=figure exemption to actual figure/caption/workorder units (never arbitrary body prose)
        has_fig_caption_unit = any(
            u.is_caption or bool(u.fig_ref) or u.kind in ("caption", "workorder", "svg") or re.search(r"\bfigs?(?:ure|\.)?\s*\d|图\s*\d", u.text, re.I)
            for u in cited_units
        )
        allow_fig_relax = (e.basis == "workorder") or (e.basis == "figure" and has_fig_caption_unit)

        # JD1: Trigger word present in cited sentence (verbatim or stem/lemma family)
        verb_ok, _ = verb_matches_sentence(e.verb, cited_raw, lex)
        if not verb_ok and not allow_fig_relax:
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

        # JD2: Sign / polarity vs operator across ->, -|, =>, -- (with LOF-node double-negation & intrinsic-action guards!)
        src_node_obj = nmap.get(e.src)
        dst_node_obj = nmap.get(e.dst)
        src_is_loss_node = _src_node_is_loss_perturbation(src_node_obj, cited_norm)
        pert_kind = _detect_perturbation_kind(cited_norm, lex, src_node=src_node_obj, sentence_raw=cited_raw)
        if e.basis == "perturbation" and pert_kind is None:
            pert_kind = _detect_perturbation_kind(cited_norm, lex, src_node=None, sentence_raw=cited_raw)
        if e.basis == "perturbation" and pert_kind is None and e.why.strip():
            pert_kind = _detect_perturbation_kind(normalize_text(e.why), lex, src_node=None, sentence_raw=e.why)
        verb_is_intrinsic_wt = bool(_INTRINSIC_WT_ACTION_RE.search(e.verb or ""))
        invert_loss = (
            e.basis == "perturbation"
            and pert_kind == "loss"
            and not src_is_loss_node
            and not verb_is_intrinsic_wt
        )
        if e.ok.strip():
            ok_override_edges += 1

        # JD7: self-contradictory why= polarity or workorder shortcut when primary PDF exists
        why_contra = _why_contradicts_op(e.why, e.op)
        if why_contra:
            audit.attention.append(AttentionItem(
                "JD7", e.line_no, e.id, "fail", why_contra, sentence=cited_raw,
                resolution="Match the arrow operator ('->' vs '-|') to the true net biological/chemical effect",
            ))
            jd_fails["JD7"].append(f"L{e.line_no} {e.id}: {why_contra}")
            audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD7: {why_contra}"})
        if has_primary_pdf and e.basis == "workorder":
            jd_warns["JD7"].append(f"L{e.line_no} {e.id}: basis=workorder used despite primary PDF units (cite @A:...)")

        # Redox context guard: chemical reduction ("reduces NO3- to NH3", "GSH reduces GPX4") is conversion, not biological inhibition!
        _redox_ctx_blob = " ".join([
            src_node_obj.label if src_node_obj else "",
            dst_node_obj.label if dst_node_obj else "",
            e.verb,
            cited_raw,
        ])
        is_redox_reduction = bool(
            re.search(r"(?:\b(?:electro)?reduc\w*\b|还原)", e.verb or "", re.I)
            and re.search(
                r"(?:\b(?:co2|no3|no2|nh3|h2o2|h2o|o2|n2|gsh|nadph|nadh|fadh2|fe\d*|cu|ni|pt|pd|au|ag|cathode|anode|catalyst|electrocatal|reductase|redox|electron|proton|formate|peroxide|disulfide|selenol|selenocysteine|gpx4)\b|电催化|催化|电极|还原为|氧化还原)",
                _redox_ctx_blob,
                re.I,
            )
        )

        # Double-negative stabilization guard (e.g. "delays degradation of", "prevents loss of", "blocks inhibition of")
        is_double_neg_stabilize = bool(
            re.search(
                r"\b(?:delay\w*|prevent\w*|block\w*|inhibit\w*|suppress\w*|antagoniz\w*|attenuat\w*|reduc\w*|abrogat\w*)\s+"
                r"(?:the\s+)?(?:degrad\w*|cleav\w*|ubiquitin\w*|inactiv\w*|inhibit\w*|suppress\w*|loss|deplet\w*|downregulat\w*)\b",
                e.verb or "",
                re.I,
            )
        )
        if is_double_neg_stabilize:
            pols = (pols - {"negative"}) | {"positive"}

        if e.op in ("->", "-|", "=>", "--") and e.verb.strip():
            if ("neutral_modification" in pols or "neutral_relation" in pols) and "positive" not in pols and "negative" not in pols:
                # Neutral modifications (phosphorylation, cleavage, ...) & direction-neutral relation verbs
                # (reaches, exhibits, targets, protects, delays, segregates, regulates, ...) can appear on
                # activating, inhibitory, binding, or workflow arrows without forcing a polarity hard-fail.
                pass
            elif is_redox_reduction and e.op in ("->", "=>"):
                # Chemical / biochemical redox reduction is valid on both '=>' and '->'
                pass
            elif not pols:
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
                        expected_op = "-|" if invert_loss else "->"
                    elif "negative" in pols and "positive" not in pols:
                        expected_op = "->" if invert_loss else "-|"
                    elif "binding" in pols and "positive" not in pols and "negative" not in pols and "conversion" not in pols:
                        expected_op = "--"
                    elif e.op == "-|" and "conversion" in pols and "negative" not in pols and "positive" not in pols:
                        expected_op = "=>"
                elif e.op == "=>":
                    if "negative" in pols and "conversion" not in pols and "positive" not in pols:
                        expected_op = "-|"
                    elif "binding" in pols and "conversion" not in pols and "positive" not in pols and "negative" not in pols:
                        expected_op = "--"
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
                    if (_has_ok(e, "sign") or (e.op == "-|" and _has_ok(e, "negation"))) and e.why.strip() and not why_contra:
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
                            " (for basis=perturbation on wild-type source, set verb= to the OBSERVED change word e.g. 'promotes'/'raised'; if source node itself is a KO/inhibitor, do NOT double-invert)"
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

        # JD4: Negation near trigger word (and HARD BAN on negated verbs drawn on positive -> / => arrows!)
        _neg_verb_m = re.search(
            r"(?:\b(?:do\s+not|does\s+not|did\s+not|cannot|can\s+not|could\s+not|fails?\s+to|failed\s+to|unable\s+to|never|no\s+longer)\b|不直接|并不|不能|无法|不会|未诱导|不诱导|不引起|不损伤)",
            f"{e.verb} {e.label}",
            re.IGNORECASE,
        )
        if _neg_verb_m and e.op in ("->", "=>"):
            msg = (
                f"Edge {e.src} {e.op} {e.dst}: negated verb phrase {_neg_verb_m.group(0)!r} in {e.verb!r} "
                f"cannot be drawn on a positive '{e.op}' arrow (ok=negation does not excuse inverted visual polarity)"
            )
            audit.attention.append(AttentionItem(
                "JD4", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                resolution="Replace with '-|' blocking/barrier edge (or remove positive arrow and document exclusion in caption/gap)",
            ))
            jd_fails["JD4"].append(f"L{e.line_no} {e.id}: negated verb on {e.op}")
            audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD4: {msg}"})
        else:
            # For '..>' hedged edges whose paraphrased verb isn't verbatim in the cited sentence,
            # avoid scanning unrelated clauses of the whole sentence for negation cues.
            neg_cue = _detect_negation_near_verb(cited_norm, e.verb, lex)
            if neg_cue and e.op == "..>" and not verb_matches_sentence(e.verb, cited_raw, lex)[0]:
                neg_cue = None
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
                        "rais", "increas", "elevat", "enhanc", "promot", "aggravat", "induc", "high",
                        "upregulat", "downregulat", "accumulat", "trigger", "caus", "sensitiv",
                        "reduc", "decreas", "suppress", "inhibit", "abolish", "lower", "block", "restrain",
                        "deplet", "rescu", "restor", "surviv", "death", "protect", "prevent",
                        "ameliorat", "alleviat", "mitigat", "attenuat",
                        "level", "express", "activit", "product", "format", "metast",
                        "升高", "提高", "增加", "增强", "上调", "降低", "减少", "抑制", "下调",
                        "挽救", "恢复", "耗竭", "敏感", "存活", "死亡", "保护", "表达", "活性",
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
            else:
                # Perturbation-target correspondence check: verify the actually perturbed entity in the cited
                # sentence matches edge.src (e.g., citing upstream AMPK/PHF2 loss does not directly prove CDH1 loss!).
                pert_targets = _extract_perturbed_targets(cited_norm, sentence_raw=cited_raw)
                if pert_targets and e.src in nmap and not _entity_matches_perturbed(e.src, src_ents_p, pert_targets):
                    if _has_ok(e, "perturbation") and e.why.strip():
                        audit.attention.append(AttentionItem(
                            "JD6", e.line_no, e.id, "resolved",
                            f"Indirect perturbation scope accepted for {e.id} (perturbed={pert_targets[:3]}, edge_src={e.src})",
                            sentence=cited_raw, decision=e.why,
                        ))
                        audit.uncertainty.append({
                            "element_id": e.id,
                            "kind": "indirect_perturbation_scope",
                            "note": f"Cited sentence perturbs {pert_targets[:3]}, not {e.src}: {e.why}",
                            "sources": found_ids,
                        })
                        audit.human_confirmation.append({
                            "element_id": e.id,
                            "line_no": e.line_no,
                            "reason": f"JD6 indirect perturbation scope (ok=perturbation): perturbed={pert_targets[:3]} != src={e.src}",
                        })
                    else:
                        msg = (
                            f"Edge {e.src} {e.op} {e.dst}: perturbation-target mismatch — cited sentence perturbs "
                            f"{pert_targets[:3]}, not edge source {e.src!r} ({nmap[e.src].label!r})"
                        )
                        audit.attention.append(AttentionItem(
                            "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                            resolution=(
                                f"Cite a sentence directly perturbing/rescuing {e.src!r}, OR switch edge source to "
                                f"the actually perturbed entity, OR narrow to basis=hedged / ok=perturbation recording indirect scope in why=\"...\""
                            ),
                        ))
                        jd_fails["JD6"].append(f"L{e.line_no} {e.id}: perturbed {pert_targets[:3]} != src {e.src}")
                        audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})
                elif (
                    pert_kind is None
                    and not pert_targets
                    and _detect_perturbation_kind(expanded_norm, lex, src_node=None, sentence_raw=" ".join(u.text for u in expanded_units)) is None
                    and not _has_ok(e, "perturbation")
                ):
                    msg = (
                        f"Edge {e.src} {e.op} {e.dst}: basis=perturbation declared but no perturbation cue found in cited sentence window"
                    )
                    audit.attention.append(AttentionItem(
                        "JD6", e.line_no, e.id, "fail", msg, sentence=cited_raw,
                        resolution="Cite the actual perturbation experiment sentence or change basis=direct",
                    ))
                    jd_fails["JD6"].append(f"L{e.line_no} {e.id}: ungrounded basis=perturbation")
                    audit.human_confirmation.append({"element_id": e.id, "line_no": e.line_no, "reason": f"JD6: {msg}"})
        elif pert_kind == "loss" and e.basis == "direct" and e.op in ("->", "-|") and not src_is_loss_node:
            # Only flag when the edge source itself is a biological entity undergoing genuine LOF perturbation.
            # Never false-fail: (a) direct biochemical verbs without strong genetic LOF cues (or direct biochemical
            # modification verbs when KO confirmation appears in a separate clause),
            # (b) physical/process/condition source nodes (e.g. "Excessive Cu Coverage" causing surface-site depletion),
            # or (c) sentences where the loss/depletion target explicitly names a DIFFERENT entity than e.src.
            src_ntype_l = (src_node_obj.ntype or "").strip().lower() if src_node_obj is not None else ""
            raw_clauses = [cl for cl in re.split(r"(?:;|\.\s|\band\b|\bwhereas\b|\bwhile\b|[；。])", cited_raw) if cl.strip()]
            direct_biochem_mod = bool(
                re.search(
                    r"(?:\b(?:phosphorylat\w*|dephosphorylat\w*|palmitoylat\w*|depalmitoylat\w*|ubiquitinat\w*|acetylat\w*|methylat\w*|demethylat\w*|bind\w*|bound|scaveng\w*|detoxif\w*|catalyz\w*|cleav\w*)\b"
                    r"|磷酸化|去磷酸化|棕榈酰化|泛素化|结合|清除|催化)",
                    e.verb or "",
                    re.I,
                )
                and any(
                    not _has_strong_genetic_lof(normalize_text(cl), cl) and verb_matches_sentence(e.verb, cl, lex)[0]
                    for cl in raw_clauses
                )
            )
            direct_mech_only_inhib = bool(
                direct_biochem_mod
                or (_DIRECT_MECH_VERB_RE.search(e.verb or "") and not _has_strong_genetic_lof(cited_norm, cited_raw))
            )
            non_genetic_condition_src = src_ntype_l in (
                "condition", "process", "material", "surface", "layer", "step", "module", "product", "output",
            ) and not re.search(r"\b(?:knockout|knock-?out|knockdown|knock-?down|shrna|sirna|crispri|crispr[- /]?cas9|deletion)\b", cited_norm)
            pert_targets_dir = _extract_perturbed_targets(cited_norm, sentence_raw=cited_raw)
            src_ents_dir = _extract_label_entities(nmap[e.src].label, nmap[e.src].aka) if e.src in nmap else []
            loss_applies_to_other_entity = bool(
                pert_targets_dir
                and e.src in nmap
                and not _entity_matches_perturbed(e.src, src_ents_dir, pert_targets_dir)
            )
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
        elif (not src_hit) and (not dst_hit) and not allow_fig_relax:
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

    # Build structured compliance_checks for PR1-PR5, JD1-JD6, RL1-RL2 with real measured counts (never bare "ok")
    n_nodes_a = len(ledger.nodes)
    n_groups_a = len(ledger.groups)
    n_edges_a = len(ledger.edges)
    n_elems_a = n_nodes_a + n_groups_a + n_edges_a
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
            "observed": (
                f"{n_elems_a} elements ({n_nodes_a} nodes, {n_groups_a} groups, {n_edges_a} edges) verified, 0 violations"
                if not fails else "; ".join(fails[:5])
            ),
            "verdict": "pass" if not fails else "fail",
        })

    if ledger.edges and ok_override_edges > max(2, int(len(ledger.edges) * 0.25)):
        jd_warns["JD7"].append(f"excess ok= overrides ({ok_override_edges}/{len(ledger.edges)} edges)")

    for cid, target in (
        ("JD1", "trigger word present in cited sentence"),
        ("JD2", "relation polarity agrees with operator"),
        ("JD3", "direction agrees with sentence voice"),
        ("JD4", "no unresolved negation near trigger word"),
        ("JD5", "hedged statements marked basis=hedged"),
        ("JD6", "perturbation relations marked with why="),
        ("JD7", "net polarity consistency, multi-override & primary-source discipline"),
    ):
        fails = jd_fails[cid]
        warns = jd_warns[cid]
        verdict = "fail" if fails else ("warn" if warns else "pass")
        obs = (
            "; ".join(fails[:4])
            if fails
            else ("; ".join(warns[:4]) if warns else f"{n_edges_a} relation(s) audited, 0 unresolved conflicts")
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
            "observed": (
                f"{n_edges_a} relation(s) checked, 0 grammar violations"
                if not fails else "; ".join(fails[:4])
            ),
            "verdict": "pass" if not fails else "fail",
        })

    audit.compliance_checks.append({
        "id": "NT1",
        "target": "node types match entity domain (no biological type on inorganic/metal sites or vice versa)",
        "method": "node_type_domain_audit",
        "expected": "0 cross-domain node-type mismatches",
        "observed": (
            f"{n_nodes_a} node(s) domain-checked, 0 mismatches"
            if not nt_fails else "; ".join(nt_fails[:4])
        ),
        "verdict": "pass" if not nt_fails else "fail",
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

    def _run_score(qterms: list[str]) -> list[tuple[float, int, str, EvidenceUnit]]:
        num_res: dict[str, re.Pattern[str]] = {
            t: re.compile(rf"(?<![\d.]){re.escape(t)}(?![\d.])")
            for t in qterms
            if _PURE_NUM_TOKEN_RE.match(t)
        }
        out: list[tuple[float, int, str, EvidenceUnit]] = []
        matched_rows: set[str] = set()
        cell_candidates: list[tuple[float, int, str, EvidenceUnit]] = []
        for u in units:
            un = normalize_text(u.text)
            ch = _COMPACT_RE.sub("", un)
            hits = 0
            for t in qterms:
                nre = num_res.get(t)
                if nre is not None:
                    if nre.search(un):
                        hits += 1
                elif _term_in_text(t, un, compact_h=ch):
                    hits += 1
            if hits == 0:
                continue
            sc = hits * 10.0 + (3.0 if u.is_caption else 0.0) + (2.0 if u.page and u.page <= 5 else 0.0)
            if u.kind in ("pdf", "text"):
                sc += 4.0
            if len(u.text) <= 280:
                sc += 2.0
            rec = (sc, u.page, u.id, u)
            if u.kind == "table_cell":
                cell_candidates.append(rec)
            else:
                if u.kind == "table":
                    matched_rows.add(u.id)
                out.append(rec)
        # Skip redundant table_cell matches whose parent table row already matched
        for rec in cell_candidates:
            parent_id = rec[2].rsplit(".", 1)[0]
            if parent_id in matched_rows and len(out) >= min(limit, 4):
                continue
            out.append(rec)
        out.sort(key=lambda x: (-x[0], x[1], x[2]))
        return out

    scored = _run_score(norm_terms)
    # Auto-split a single long quoted multi-word query (>= 4 words) when exact phrase yields 0 hits
    if not scored and len(norm_terms) == 1:
        raw_words = [w.strip(",.;:()[]{}\"'") for w in norm_terms[0].split()]
        words = [w for w in raw_words if len(w) >= 2 and w not in _FIND_STOPWORDS]
        if len(raw_words) >= 4:
            if not words:
                words = [w for w in raw_words if len(w) >= 2]
            if len(words) >= 2:
                scored = _run_score(words[:10])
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

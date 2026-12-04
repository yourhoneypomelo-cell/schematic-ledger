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
        if norm in _BENIGN_LABEL_WORDS:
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
    """Return True if `tag` is listed in comma/space-separated `edge.ok` (e.g. `ok=sign,perturbation`)."""
    raw = (edge.ok or "").strip().lower()
    if not raw:
        return False
    return tag.lower() in {t.strip() for t in re.split(r"[,;\s/|]+", raw) if t.strip()}


_LOSS_PERT_NODE_RE = re.compile(
    r"(?:\b(?:deplet\w*|knockout|knock-?out|knockdown|knock-?down|dko|ko|deletion|deleted|"
    r"inhibit(?:or|ion)|antagonist|deficien\w*|silenc\w*|ablat\w*|blockade|loss\s+of|"
    r"sh[a-z][a-z0-9]+|si[a-z][a-z0-9]+)\b|敲除|敲低|缺失|抑制剂|阻断剂|失活)",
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
    r"loss\s+of|absence\s+of|lack\s+of|shrna|sirna|crispr|dko|ko|kd|null|dominant-negative)\b|敲除|敲低|缺失|耗竭|基因沉默)",
    re.IGNORECASE,
)


def _src_node_is_loss_perturbation(src_node: Optional[NodeSpec], cited_norm: str = "") -> bool:
    """Return True when the edge source node ITSELF represents a loss-of-function or chemical/genetic inhibitor."""
    if src_node is None:
        return False
    if (src_node.ntype or "").strip().lower() in ("drug", "inhibitor"):
        return True
    blob = f"{src_node.label} {src_node.aka}"
    if _LOSS_PERT_NODE_RE.search(blob):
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
) -> Optional[str]:
    """Return 'loss', 'gain', or None. When `src_node` is provided, requires the cue to sit near `src_node`'s primary name."""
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

    def _cue_near_src(cue_norm: str) -> bool:
        if not cue_norm:
            return False
        if cue_norm.isascii() and len(cue_norm) <= 4 and " " not in cue_norm:
            hits = [m.start() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(cue_norm)}(?![a-z0-9])", sentence_norm)]
            if not hits:
                return False
            if not src_positions:
                return True
            return any(abs(pos - sp) <= 85 for pos in hits for sp in src_positions)
        pos = sentence_norm.find(cue_norm)
        if pos < 0:
            return False
        if not src_positions:
            return True
        while pos >= 0:
            if any(abs(pos - sp) <= 85 for sp in src_positions):
                return True
            pos = sentence_norm.find(cue_norm, pos + max(1, len(cue_norm)))
        return False

    for cue in lexicon.get("perturbation_loss_cues", []):
        if _cue_near_src(normalize_text(cue)):
            return "loss"
    for cue in lexicon.get("perturbation_gain_cues", []):
        if _cue_near_src(normalize_text(cue)):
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
                    # Ensure active finite verb form (skip past participles preceded by prepositions AND nominalized nouns like 'protonation'/'synthesis')
                    v_word = vm.group(0)
                    if re.search(r"(?:tion|sion|ment|sis|ity|ance|ence)$", v_word):
                        continue
                    if re.match(r"^\s*of\b", after_v):
                        continue
                    if not re.search(r"(?:of|for|in|at|with|via|by)\s+$", before_v):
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


_BIO_ONLY_NODE_TYPES = {"protein", "kinase", "enzyme", "phosphatase", "receptor", "gene", "tf", "cell", "organelle"}
_INORGANIC_SITE_RE = re.compile(
    r"(?:\b(?:surface\s+site|metal\s+site|catalytic\s+surface|catalyst|electrode|anode|cathode|electrolyte|semiconductor|perovskite|nanoparticle|monolayer|crystal\s+facet)\b"
    r"|\b(?:ag|cu|pt|au|pd|ni|fe|co|zn|ti|ir|ru|rh|sn|bi|al|si|zn)\b[^.;,]{0,20}\b(?:site|surface|catalyst|cluster|layer|electrode|facet|slab)\b)",
    flags=re.I,
)
_BIO_DOMAIN_GUARD_RE = re.compile(
    r"\b(?:protein|kinase|enzyme|receptor|gene|transcript|dna|rna|mrna|cell|nucleus|membrane|phosphoryl|methylat|ubiquitin|peptide|antibody|metalloprotein|metalloenzyme|heme|cytochrome)\b",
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
}


def _check_node_type_domain(node: NodeSpec) -> Optional[str]:
    """Generic cross-domain node-type audit (NT1): catch biological types applied to inorganic/metal sites or layers."""
    nt = (node.ntype or "default").strip().lower()
    if nt not in _BIO_ONLY_NODE_TYPES:
        return None
    raw_lbl = f"{node.label} {node.aka}".strip()
    if _INORGANIC_SITE_RE.search(raw_lbl) and not _BIO_DOMAIN_GUARD_RE.search(raw_lbl):
        return (
            f"node '{node.id}' ({node.label!r}) uses biological type={nt!r} for a non-biological site/catalyst/material; "
            "use a discipline-appropriate type (site, surface, catalyst, material, intermediate, molecule) or neutral type=entity"
        )
    return None


def _extract_perturbed_targets(sentence_norm: str) -> list[str]:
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

    # 1. Post-nominal English: "loss/deletion/deficiency/knockout/knockdown/depletion/overexpression/rescue of <ENTITY>"
    for m in re.finditer(
        r"\b(?:loss|deletion|deficiency|knockout|knockdown|depletion|ablation|silencing|inhibition|inactivation|overexpression|re-?expression|rescue|mutation)\s+of\s+([a-z0-9αβγδ\-_/]+(?:\s+[a-z0-9αβγδ\-_/]+){0,2})",
        sentence_norm,
    ):
        _add_span(m.group(1))

    # 2. Pre-nominal English: "<ENTITY> loss/deficiency/deletion/knockout/knockdown/KO/KD/depletion/overexpression/re-expression/rescue/mutation"
    for m in re.finditer(
        r"\b([a-z0-9αβγδ\-_/]{2,24})\s+(?:loss|deficiency|deletion|knockout|knockdown|depletion|ablation|ko|kd|overexpression|re-?expression|rescue|mutant|mutation|silencing|inactivation)\b",
        sentence_norm,
    ):
        _add_span(m.group(1))

    # 3. Active rescue / restoration subject: "<ENTITY> (almost|largely|significantly)? rescued/restored/reversed ..."
    for m in re.finditer(
        r"\b([a-z0-9αβγδ\-_/]{2,24})\s+(?:(?:almost|largely|significantly|markedly|effectively|completely)\s+)?(?:rescued|restored|reversed|mimics|mimicked)\b",
        sentence_norm,
    ):
        _add_span(m.group(1))

    # 4. Chinese perturbation targets: "敲除/敲低/缺失/过表达/回补 <ENTITY>" or "<ENTITY> 敲除/敲低/缺失"
    for m in re.finditer(r"(?:敲除|敲低|缺失|删除|过表达|回补|抑制)\s*([a-z0-9αβγδ\-_/]{2,20}|[\u4e00-\u9fff]{2,8})", sentence_norm):
        _add_span(m.group(1))
    for m in re.finditer(r"([a-z0-9αβγδ\-_/]{2,20})\s*(?:敲除|敲低|缺失|删除|过表达|回补)", sentence_norm):
        _add_span(m.group(1))

    # 5. Pharmacological / chemical perturbation agents ("inhibition of ... with/by <DRUG>", "treatment ... with <DRUG>", "<DRUG>, an inhibitor of ...")
    for m in re.finditer(
        r"\b(?:inhibition|blockade|impairment|suppression|ablation|silencing)\s+of\b[^.;]{1,65}?\b(?:with|by|using)\s+(?:the\s+)?(?:[a-z0-9\-]+\s+){0,2}?([a-z0-9αβγδ\-_/]{2,24})\b",
        sentence_norm,
    ):
        _add_span(m.group(1))
    for m in re.finditer(
        r"\b(?:pre-?treatment|treated|treating)\b[^.;]{0,55}?\bwith\s+(?:the\s+)?(?:[a-z0-9\-]+\s+){0,2}?([a-z0-9αβγδ\-_/]{2,24})\b",
        sentence_norm,
    ):
        _add_span(m.group(1))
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

    # 2. Audit nodes (provenance + NT1 cross-domain node-type check)
    for n in ledger.nodes:
        strength = check_entity_provenance(n.id, n.label, n.aka, n.sources, n.line_no, is_group=False)
        audit.element_strength[n.id] = strength
        if strength == "none":
            audit.dropped_node_ids.add(n.id)
        nt_err = _check_node_type_domain(n)
        if nt_err:
            audit.attention.append(AttentionItem(
                "NT1", n.line_no, n.id, "fail", nt_err,
                resolution="Use a discipline-appropriate node type (site, surface, catalyst, material, intermediate, molecule) or neutral type=entity",
            ))
            nt_fails.append(f"L{n.line_no} {n.id}: {nt_err}")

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

        # JD2: Sign / polarity vs operator across ->, -|, =>, -- (with LOF-node double-negation & intrinsic-action guards!)
        src_node_obj = nmap.get(e.src)
        src_is_loss_node = _src_node_is_loss_perturbation(src_node_obj, cited_norm)
        pert_kind = _detect_perturbation_kind(cited_norm, lex, src_node=src_node_obj)
        if e.basis == "perturbation" and pert_kind is None:
            pert_kind = _detect_perturbation_kind(cited_norm, lex, src_node=None)
        if e.basis == "perturbation" and pert_kind is None and e.why.strip():
            pert_kind = _detect_perturbation_kind(normalize_text(e.why), lex, src_node=None)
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

        if e.op in ("->", "-|", "=>", "--") and e.verb.strip():
            if "neutral_modification" in pols and "positive" not in pols and "negative" not in pols:
                # Neutral modifications (e.g. phosphorylation, regulation) can be activating OR inhibitory;
                # never force '->' — only verify no explicit opposite net-effect statement in why= (checked in JD7).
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
                    if _has_ok(e, "sign") and e.why.strip() and not why_contra:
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
            else:
                # Perturbation-target correspondence check: verify the actually perturbed entity in the cited
                # sentence matches edge.src (e.g., citing upstream AMPK/PHF2 loss does not directly prove CDH1 loss!).
                pert_targets = _extract_perturbed_targets(cited_norm)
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
                    and _detect_perturbation_kind(expanded_norm, lex, src_node=None) is None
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
            # Never false-fail: (a) direct biochemical verbs without strong genetic LOF cues,
            # (b) physical/process/condition source nodes (e.g. "Excessive Cu Coverage" causing surface-site depletion),
            # or (c) sentences where the loss/depletion target explicitly names a DIFFERENT entity than e.src.
            src_ntype_l = (src_node_obj.ntype or "").strip().lower() if src_node_obj is not None else ""
            direct_mech_only_inhib = bool(
                _DIRECT_MECH_VERB_RE.search(e.verb or "")
                and not _STRONG_GENETIC_LOF_RE.search(cited_norm)
            )
            non_genetic_condition_src = src_ntype_l in (
                "condition", "process", "material", "surface", "layer", "step", "module", "product", "output",
            ) and not re.search(r"\b(?:knockout|knock-?out|knockdown|knock-?down|shrna|sirna|crispr|deletion)\b", cited_norm)
            pert_targets_dir = _extract_perturbed_targets(cited_norm)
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

    audit.compliance_checks.append({
        "id": "NT1",
        "target": "node types match entity domain (no biological type on inorganic/metal sites or vice versa)",
        "method": "node_type_domain_audit",
        "expected": "0 cross-domain node-type mismatches",
        "observed": "ok" if not nt_fails else "; ".join(nt_fails[:4]),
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

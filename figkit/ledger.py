"""Evidence ledger parser, validator, edit applier, and starter writer.

Surface syntax (adopted in W0 format experiment: `line_starter`):
    figure  kind=mechanism size=double font=Arial title="..." scale=none
    group   nuc  "Nucleus" at=2-3,1-3 @A:p2.s6
    node    ampk "AMPK (AMPKα2)" type=kinase in=nuc at=2,1 @A:p2.s6
    edge    ampk -> phf2 verb="phosphorylates" basis=direct cond="S655" why="..." @A:p1.s7
    data    B file="data/fig.csv" key=cat value=val err=err unit="..." map=fill legend="..."
    panel   b chart=bar data=B x=cat y=val err=err unit="..." @B:r1-r5
    caption "..." @A:p15.s27
    edit    rename phf2 "PHF2 (p-S655)" @W:/edit_request
    gap     conflict about=kin3 note="..." @A:p4.s1,A:p6.s3

A bad line produces a LedgerError with its line number and never voids other lines.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from . import BASIS_VALUES, EDGE_OPERATORS, FIGURE_KINDS, GAP_KINDS

_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
_AT_RE = re.compile(r"^r?(\d+)(?:-r?(\d+))?,c?(\d+)(?:-c?(\d+))?$", re.IGNORECASE)
_AT_BOX_RE = re.compile(r"^r?(\d+),c?(\d+)-r?(\d+),c?(\d+)$", re.IGNORECASE)
_UNIT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*:(?:p\d+\.s\d+|r\d+(?:-r\d+)?(?:\.c\d+)?|s\d+|/|#)")


@dataclass
class GridHint:
    row_start: int
    row_end: int
    col_start: int
    col_end: int


@dataclass
class LedgerError:
    line_no: int
    code: str
    message: str
    source_file: str = "ledger.txt"
    raw_line: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_no": self.line_no,
            "code": self.code,
            "message": self.message,
            "source_file": self.source_file,
            "raw_line": self.raw_line,
        }


@dataclass
class FigureSpec:
    kind: str = "mechanism"
    size: str = "double"
    font: str = "Arial"
    title: str = ""
    subtitle: str = ""
    scale: str = "none"
    journal: str = "default"
    width_mm: Optional[float] = None
    line_no: int = 0
    source_file: str = "ledger.txt"
    sources: list[str] = field(default_factory=list)
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class GroupSpec:
    id: str
    label: str
    parent: Optional[str] = None
    at: Optional[GridHint] = None
    gtype: str = "compartment"
    style: str = ""
    color: Optional[str] = None
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class NodeSpec:
    id: str
    label: str
    ntype: str = "default"
    group: Optional[str] = None
    at: Optional[GridHint] = None
    qty: Optional[float] = None
    unit: str = ""
    aka: str = ""
    color: Optional[str] = None
    subtitle: str = ""
    shape: str = ""
    ptm: str = ""
    icon: str = ""
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class EdgeSpec:
    id: str
    src: str
    op: str
    dst: str
    verb: str = ""
    basis: str = "direct"
    cond: str = ""
    why: str = ""
    show: str = "verb"
    ok: str = ""
    label: str = ""
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class DataSpec:
    id: str
    file: str = ""
    sheet: str = ""
    cols: str = ""
    block: str = ""
    key: str = ""
    value: str = ""
    err: str = ""
    unit: str = ""
    map_target: str = "fill"
    legend: str = ""
    xlabel: str = ""
    ylabel: str = ""
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class CalcSpec:
    """Deterministic non-statistical derived value (diff, ratio, fold, pct_change) verified against source records."""
    id: str
    op: str  # "diff" | "ratio" | "fold" | "pct_change"
    a: str
    b: str
    value: float
    unit: str = ""
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""


@dataclass
class PanelSpec:
    id: str
    chart: str = "bar"
    data_id: str = ""
    x: str = ""
    y: str = ""
    err: str = ""
    unit: str = ""
    title: str = ""
    xlabel: str = ""
    ylabel: str = ""
    scale: str = "linear"
    fit: str = ""
    at: Optional[GridHint] = None
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class CaptionSpec:
    text: str
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""


@dataclass
class EditSpec:
    action: str
    target: str
    value: str = ""
    params: dict[str, str] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""


@dataclass
class GapSpec:
    kind: str
    about: str = ""
    note: str = ""
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""


@dataclass
class Ledger:
    figure: FigureSpec = field(default_factory=FigureSpec)
    groups: list[GroupSpec] = field(default_factory=list)
    nodes: list[NodeSpec] = field(default_factory=list)
    edges: list[EdgeSpec] = field(default_factory=list)
    data: list[DataSpec] = field(default_factory=list)
    panels: list[PanelSpec] = field(default_factory=list)
    calcs: list[CalcSpec] = field(default_factory=list)
    captions: list[CaptionSpec] = field(default_factory=list)
    edits: list[EditSpec] = field(default_factory=list)
    gaps: list[GapSpec] = field(default_factory=list)
    errors: list[LedgerError] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)

    def node_map(self) -> dict[str, NodeSpec]:
        return {n.id: n for n in self.nodes}

    def group_map(self) -> dict[str, GroupSpec]:
        return {g.id: g for g in self.groups}

    def data_map(self) -> dict[str, DataSpec]:
        return {d.id: d for d in self.data}

    def edge_map(self) -> dict[str, EdgeSpec]:
        return {e.id: e for e in self.edges}

    def caption_text(self) -> str:
        return " ".join(c.text.strip() for c in self.captions if c.text.strip())


def tokenize_ledger_line(line: str) -> tuple[list[tuple[str, bool]], Optional[str]]:
    """Tokenize a single ledger line preserving quoted strings and key="val" pairs.

    Returns (tokens, error_message) where each token is (text, was_quoted).
    """
    tokens: list[tuple[str, bool]] = []
    _CLOSE_Q = {'"': '"', "'": "'", "“": "”", "‘": "’"}
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i] in (" ", "\t"):
            i += 1
        if i >= n:
            break
        # Only treat '#' as comment if followed by whitespace, '#', or EOL (never eat #2B5C8F hex colors!)
        if line[i] == "#" and (i + 1 >= n or line[i + 1] in (" ", "\t", "#")):
            break
        if line[i] in _CLOSE_Q:
            end_q = _CLOSE_Q[line[i]]
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                ch = line[i]
                if ch == "\\" and i + 1 < n and line[i + 1] in ('"', "'", "\\", "n", "t", "r"):
                    esc_c = line[i + 1]
                    if esc_c == "n":
                        buf.append("\n")
                    elif esc_c == "t":
                        buf.append(" ")
                    elif esc_c == "r":
                        pass
                    else:
                        buf.append(esc_c)
                    i += 2
                    continue
                if ch == end_q:
                    closed = True
                    i += 1
                    break
                buf.append(ch)
                i += 1
            if not closed:
                return tokens, "unterminated quoted string"
            tokens.append(("".join(buf), True))
            continue

        # Bare token or key="quoted value"
        buf = []
        while i < n and line[i] not in (" ", "\t"):
            ch = line[i]
            if ch in _CLOSE_Q and (ch in ('"', "“") or (buf and buf[-1] == "=")):
                end_q = _CLOSE_Q[ch]
                i += 1
                closed = False
                while i < n:
                    qch = line[i]
                    if qch == "\\" and i + 1 < n and line[i + 1] in ('"', "'", "\\", "n", "t", "r"):
                        esc_c = line[i + 1]
                        if esc_c == "n":
                            buf.append("\n")
                        elif esc_c == "t":
                            buf.append(" ")
                        elif esc_c == "r":
                            pass
                        else:
                            buf.append(esc_c)
                        i += 2
                        continue
                    if qch == end_q:
                        closed = True
                        i += 1
                        break
                    buf.append(qch)
                    i += 1
                if not closed:
                    return tokens, "unterminated quoted value in key=value token"
                continue
            buf.append(ch)
            i += 1
        tokens.append(("".join(buf), False))
    return tokens, None


def parse_grid_hint(val: str) -> Optional[GridHint]:
    s = val.strip()
    m = _AT_RE.match(s)
    if m:
        r1 = int(m.group(1))
        r2 = int(m.group(2)) if m.group(2) is not None else r1
        c1 = int(m.group(3))
        c2 = int(m.group(4)) if m.group(4) is not None else c1
        if r1 < 1 or c1 < 1 or r2 < r1 or c2 < c1:
            return None
        return GridHint(row_start=r1, row_end=r2, col_start=c1, col_end=c2)
    mb = _AT_BOX_RE.match(s)
    if mb:
        r1, c1, r2, c2 = (int(mb.group(i)) for i in range(1, 5))
        if r1 < 1 or c1 < 1 or r2 < r1 or c2 < c1:
            return None
        return GridHint(row_start=r1, row_end=r2, col_start=c1, col_end=c2)
    return None


def _extract_sources_and_kv(
    tokens: list[tuple[str, bool]],
) -> tuple[list[tuple[str, bool]], dict[str, str], list[str]]:
    """Split remaining tokens into positional args, key=value dict, and @sources list."""
    positionals: list[tuple[str, bool]] = []
    kv: dict[str, str] = {}
    sources: list[str] = []
    seen_at = False
    for tok, quoted in tokens:
        if not quoted and tok.startswith("@"):
            seen_at = True
            raw = tok[1:].strip().strip("()[]")
            if raw:
                for part in raw.split(","):
                    p = part.strip().strip("()[]").lstrip("@")
                    if p and p not in sources:
                        sources.append(p)
            continue
        if not quoted and seen_at:
            cleaned = tok.strip().strip("()[]").rstrip(",").lstrip("@")
            if cleaned and _UNIT_ID_RE.match(cleaned):
                for part in cleaned.split(","):
                    p = part.strip().strip("()[]").lstrip("@")
                    if p and p not in sources:
                        sources.append(p)
                continue
        if not quoted and "=" in tok:
            k, v = tok.split("=", 1)
            k_clean = k.strip().lower()
            if k_clean and _IDENT_RE.match(k_clean):
                kv[k_clean] = v
                continue
        positionals.append((tok, quoted))
    return positionals, kv, sources


def parse_ledger_text(text: str, source_name: str = "ledger.txt") -> Ledger:
    """Parse ledger text into a Ledger dataclass without throwing on bad lines."""
    ledger = Ledger(source_files=[source_name])
    _parse_into_ledger(ledger, text.lstrip("\ufeff"), source_name)
    _validate_cross_references(ledger)
    return ledger


def parse_ledger_files(paths: Iterable[Path]) -> Ledger:
    """Parse one or more ledger files into a combined Ledger (natural-sorting numbered `ledger_*.txt` files)."""
    raw_paths = [Path(p) for p in paths]
    if len(raw_paths) > 1 and all(p.name.lower().startswith("ledger") for p in raw_paths):
        ordered_paths = sorted(raw_paths, key=lambda p: re.sub(r"(\d+)", lambda m: m.group(1).zfill(6), p.name.lower()))
    else:
        ordered_paths = raw_paths
    ledger = Ledger(source_files=[str(p) for p in ordered_paths])
    for p in ordered_paths:
        content = p.read_text(encoding="utf-8-sig", errors="replace")
        _parse_into_ledger(ledger, content, p.name)
    _validate_cross_references(ledger)
    return ledger


def _parse_into_ledger(ledger: Ledger, text: str, source_name: str) -> None:
    seen_nodes = {n.id for n in ledger.nodes}
    seen_groups = {g.id for g in ledger.groups}
    seen_data = {d.id for d in ledger.data}
    seen_panels = {p.id for p in ledger.panels}
    seen_nodes_local: set[str] = set()
    seen_groups_local: set[str] = set()
    seen_data_local: set[str] = set()
    seen_panels_local: set[str] = set()
    edge_counter = len(ledger.edges)

    for line_no, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            m_bf = re.match(r"^#\s*---\s*figkit-file:\s*(.+?)\s*---\s*$", stripped)
            if m_bf:
                source_name = m_bf.group(1).strip() or source_name
                seen_nodes_local.clear()
                seen_groups_local.clear()
                seen_data_local.clear()
                seen_panels_local.clear()
            continue

        if stripped.startswith("UNVERIFIED"):
            ledger.errors.append(
                LedgerError(
                    line_no=line_no,
                    code="UNVERIFIED_CANDIDATE",
                    message="Line still marked UNVERIFIED; verify against source and remove prefix or delete line",
                    source_file=source_name,
                    raw_line=raw,
                )
            )
            continue

        tokens, tok_err = tokenize_ledger_line(stripped)
        if tok_err:
            ledger.errors.append(
                LedgerError(
                    line_no=line_no,
                    code="SYNTAX_ERROR",
                    message=tok_err,
                    source_file=source_name,
                    raw_line=raw,
                )
            )
            continue
        if not tokens:
            continue

        cmd = tokens[0][0].lower()
        rest = tokens[1:]

        if cmd == "figure":
            _, kv, sources = _extract_sources_and_kv(rest)
            kind = kv.get("kind", ledger.figure.kind).lower()
            if kind not in FIGURE_KINDS:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_KIND",
                        message=f"Unknown figure kind {kind!r}; expected one of {FIGURE_KINDS}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                kind = "mechanism"
            width_mm: Optional[float] = ledger.figure.width_mm
            if "width_mm" in kv:
                try:
                    width_mm = float(kv["width_mm"])
                except ValueError:
                    ledger.errors.append(
                        LedgerError(
                            line_no=line_no,
                            code="INVALID_NUMBER",
                            message=f"Invalid width_mm={kv['width_mm']!r}",
                            source_file=source_name,
                            raw_line=raw,
                        )
                    )
            known = {"kind", "size", "font", "title", "subtitle", "scale", "journal", "width_mm"}
            ledger.figure = FigureSpec(
                kind=kind,
                size=kv.get("size", ledger.figure.size).lower(),
                font=kv.get("font", ledger.figure.font),
                title=kv.get("title", ledger.figure.title),
                subtitle=kv.get("subtitle", ledger.figure.subtitle),
                scale=kv.get("scale", ledger.figure.scale).lower(),
                journal=kv.get("journal", ledger.figure.journal),
                width_mm=width_mm,
                line_no=line_no,
                source_file=source_name,
                sources=sources,
                extra={k: v for k, v in kv.items() if k not in known},
            )

        elif cmd == "group":
            pos, kv, sources = _extract_sources_and_kv(rest)
            if len(pos) < 2:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="group requires <id> and \"<label>\"",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            gid, label = pos[0][0], pos[1][0]
            if not _IDENT_RE.match(gid):
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_ID",
                        message=f"Invalid group id {gid!r}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            if gid in seen_groups_local or gid in seen_nodes:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="DUPLICATE_ID",
                        message=f"Duplicate id {gid!r}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            at_hint = None
            if "at" in kv:
                at_hint = parse_grid_hint(kv["at"])
                if at_hint is None:
                    ledger.errors.append(
                        LedgerError(
                            line_no=line_no,
                            code="INVALID_AT",
                            message=f"Invalid at={kv['at']!r}; expected r,c or r1-r2,c1-c2",
                            source_file=source_name,
                            raw_line=raw,
                        )
                    )
            known = {"at", "in", "type", "style", "color"}
            gspec = GroupSpec(
                id=gid,
                label=label,
                parent=kv.get("in") or None,
                at=at_hint,
                gtype=kv.get("type", "compartment"),
                style=kv.get("style", "").lower(),
                color=kv.get("color") or None,
                sources=sources,
                line_no=line_no,
                source_file=source_name,
                raw_line=raw,
                extra={k: v for k, v in kv.items() if k not in known},
            )
            seen_groups_local.add(gid)
            if gid in seen_groups:
                for gi, prev_g in enumerate(ledger.groups):
                    if prev_g.id == gid:
                        ledger.groups[gi] = gspec
                        break
            else:
                seen_groups.add(gid)
                ledger.groups.append(gspec)

        elif cmd == "node":
            pos, kv, sources = _extract_sources_and_kv(rest)
            if len(pos) < 2:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="node requires <id> and \"<label>\"",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            nid, label = pos[0][0], pos[1][0]
            if not _IDENT_RE.match(nid):
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_ID",
                        message=f"Invalid node id {nid!r}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            if nid in seen_nodes_local or nid in seen_groups:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="DUPLICATE_ID",
                        message=f"Duplicate id {nid!r}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            at_hint = None
            if "at" in kv:
                at_hint = parse_grid_hint(kv["at"])
                if at_hint is None:
                    ledger.errors.append(
                        LedgerError(
                            line_no=line_no,
                            code="INVALID_AT",
                            message=f"Invalid at={kv['at']!r}; expected r,c",
                            source_file=source_name,
                            raw_line=raw,
                        )
                    )
            qty_val: Optional[float] = None
            if "qty" in kv:
                try:
                    qty_val = float(kv["qty"])
                except ValueError:
                    ledger.errors.append(
                        LedgerError(
                            line_no=line_no,
                            code="INVALID_NUMBER",
                            message=f"Invalid qty={kv['qty']!r}",
                            source_file=source_name,
                            raw_line=raw,
                        )
                    )
            known = {"type", "in", "at", "qty", "unit", "aka", "color", "subtitle", "shape", "ptm", "icon"}
            nspec = NodeSpec(
                id=nid,
                label=label,
                ntype=kv.get("type", "default").lower(),
                group=kv.get("in") or None,
                at=at_hint,
                qty=qty_val,
                unit=kv.get("unit", ""),
                aka=kv.get("aka", ""),
                color=kv.get("color") or None,
                subtitle=kv.get("subtitle", ""),
                shape=kv.get("shape", "").lower(),
                ptm=kv.get("ptm", ""),
                icon=kv.get("icon", "").lower(),
                sources=sources,
                line_no=line_no,
                source_file=source_name,
                raw_line=raw,
                extra={k: v for k, v in kv.items() if k not in known},
            )
            seen_nodes_local.add(nid)
            if nid in seen_nodes:
                for ni, prev_n in enumerate(ledger.nodes):
                    if prev_n.id == nid:
                        ledger.nodes[ni] = nspec
                        break
            else:
                seen_nodes.add(nid)
                ledger.nodes.append(nspec)

        elif cmd == "edge":
            pos, kv, sources = _extract_sources_and_kv(rest)
            if len(pos) < 3:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="edge requires <src> <op> <dst>",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            explicit_eid = kv.get("id", "").strip()
            # Accept optional positional edge ID (`edge <id> <src> <op> <dst>`) seen in live runs
            if (
                len(pos) >= 4
                and pos[1][0] not in EDGE_OPERATORS
                and pos[2][0] in EDGE_OPERATORS
                and _IDENT_RE.match(pos[0][0])
            ):
                if not explicit_eid:
                    explicit_eid = pos[0][0]
                src, op, dst = pos[1][0], pos[2][0], pos[3][0]
            else:
                src, op, dst = pos[0][0], pos[1][0], pos[2][0]
            if op not in EDGE_OPERATORS:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_OPERATOR",
                        message=f"Unknown edge operator {op!r}; expected one of {EDGE_OPERATORS}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            basis = kv.get("basis", "direct").lower()
            if basis not in BASIS_VALUES:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_BASIS",
                        message=f"Unknown basis {basis!r}; expected one of {BASIS_VALUES}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                basis = "direct"
            known = {"id", "verb", "basis", "cond", "why", "show", "ok", "label"}
            # Cross-file edge override when explicit id= or exact (src, op, dst) already exists from an earlier file
            replaced_edge = False
            for ei, prev_e in enumerate(ledger.edges):
                if prev_e.source_file == source_name:
                    continue
                cur_cond_l = kv.get("cond", "").strip().lower()
                prev_cond_l = (prev_e.cond or "").strip().lower()
                cur_verb_l = kv.get("verb", "").strip().lower()
                prev_verb_l = (prev_e.verb or "").strip().lower()
                matched_prev = (
                    (explicit_eid and prev_e.id == explicit_eid)
                    or (
                        not explicit_eid
                        and prev_e.src == src
                        and prev_e.op == op
                        and prev_e.dst == dst
                        and prev_cond_l == cur_cond_l
                        and (not prev_verb_l or not cur_verb_l or prev_verb_l == cur_verb_l or not cur_cond_l)
                    )
                )
                if matched_prev:
                    ledger.edges[ei] = EdgeSpec(
                        id=explicit_eid or prev_e.id, src=src, op=op, dst=dst,
                        verb=kv.get("verb", ""), basis=basis, cond=kv.get("cond", ""),
                        why=kv.get("why", ""), show=kv.get("show", "verb").lower(),
                        ok=kv.get("ok", "").lower(), label=kv.get("label", ""),
                        sources=sources, line_no=line_no, source_file=source_name, raw_line=raw,
                        extra={k: v for k, v in kv.items() if k not in known},
                    )
                    replaced_edge = True
                    break
            if not replaced_edge:
                edge_counter += 1
                eid = explicit_eid or f"e{edge_counter}"
                ledger.edges.append(
                    EdgeSpec(
                        id=eid,
                        src=src,
                        op=op,
                        dst=dst,
                        verb=kv.get("verb", ""),
                        basis=basis,
                        cond=kv.get("cond", ""),
                        why=kv.get("why", ""),
                        show=kv.get("show", "verb").lower(),
                        ok=kv.get("ok", "").lower(),
                        label=kv.get("label", ""),
                        sources=sources,
                        line_no=line_no,
                        source_file=source_name,
                        raw_line=raw,
                        extra={k: v for k, v in kv.items() if k not in known},
                    )
                )

        elif cmd == "data":
            pos, kv, sources = _extract_sources_and_kv(rest)
            if not pos:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="data requires <id>",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            did = pos[0][0]
            if did in seen_data_local:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="DUPLICATE_ID",
                        message=f"Duplicate data id {did!r}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            known = {"file", "sheet", "cols", "range", "block", "key", "value", "err", "unit", "map", "legend", "xlabel", "ylabel"}
            dspec = DataSpec(
                id=did,
                file=kv.get("file", ""),
                sheet=kv.get("sheet", ""),
                cols=kv.get("cols", kv.get("range", "")),
                block=kv.get("block", ""),
                key=kv.get("key", ""),
                value=kv.get("value", ""),
                err=kv.get("err", ""),
                unit=kv.get("unit", ""),
                map_target=kv.get("map", "fill"),
                legend=kv.get("legend", ""),
                xlabel=kv.get("xlabel", ""),
                ylabel=kv.get("ylabel", ""),
                sources=sources,
                line_no=line_no,
                source_file=source_name,
                raw_line=raw,
                extra={k: v for k, v in kv.items() if k not in known},
            )
            seen_data_local.add(did)
            if did in seen_data:
                for di, prev_d in enumerate(ledger.data):
                    if prev_d.id == did:
                        ledger.data[di] = dspec
                        break
            else:
                seen_data.add(did)
                ledger.data.append(dspec)

        elif cmd == "calc":
            pos, kv, sources = _extract_sources_and_kv(rest)
            cid = pos[0][0] if pos else f"calc-L{line_no}"
            op = kv.get("op", "ratio").lower()
            if op not in ("diff", "ratio", "fold", "pct_change", "pct_decrease", "pct_points", "pp"):
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_CALC_OP",
                        message=f"calc {cid!r} invalid op {op!r}; expected diff|ratio|fold|pct_change|pct_decrease|pct_points|pp",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            a_ref = kv.get("a", "")
            b_ref = kv.get("b", "")
            val_raw = kv.get("value", "")
            try:
                val_f = float(val_raw.replace(",", "").replace("−", "-").replace("–", "-").rstrip("%xX×"))
            except ValueError:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_CALC_VALUE",
                        message=f"calc {cid!r} requires numeric value=...",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            if not a_ref or not b_ref:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message=f"calc {cid!r} requires a=<ref_or_num> b=<ref_or_num> value=<num>",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            cspec = CalcSpec(
                id=cid,
                op=op,
                a=a_ref,
                b=b_ref,
                value=val_f,
                unit=kv.get("unit", ""),
                sources=sources,
                line_no=line_no,
                source_file=source_name,
                raw_line=raw,
            )
            replaced_c = False
            for ci, prev_c in enumerate(ledger.calcs):
                if prev_c.id == cid and prev_c.source_file != source_name:
                    ledger.calcs[ci] = cspec
                    replaced_c = True
                    break
            if not replaced_c:
                ledger.calcs.append(cspec)

        elif cmd == "panel":
            pos, kv, sources = _extract_sources_and_kv(rest)
            if not pos:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="panel requires <id>",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            pid = pos[0][0]
            if pid in seen_panels_local:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="DUPLICATE_ID",
                        message=f"Duplicate panel id {pid!r}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            at_hint = parse_grid_hint(kv["at"]) if "at" in kv else None
            if "at" in kv and at_hint is None:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_AT",
                        message=f"panel {pid!r} invalid at={kv['at']!r}; expected 1-based row,col or r1-r2,c1-c2",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
            from . import VALID_CHARTS
            valid_charts = VALID_CHARTS
            chart_v = kv.get("chart", "bar").lower()
            if chart_v not in valid_charts:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_CHART",
                        message=f"panel {pid!r} unknown chart={chart_v!r}; expected one of {valid_charts}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            known = {"chart", "data", "x", "y", "err", "unit", "title", "xlabel", "ylabel", "scale", "fit", "at"}
            pspec = PanelSpec(
                id=pid,
                chart=chart_v,
                data_id=kv.get("data", ""),
                x=kv.get("x", ""),
                y=kv.get("y", ""),
                err=kv.get("err", ""),
                unit=kv.get("unit", ""),
                title=kv.get("title", ""),
                xlabel=kv.get("xlabel", ""),
                ylabel=kv.get("ylabel", ""),
                scale=kv.get("scale", "linear").lower(),
                fit=kv.get("fit", "").lower(),
                at=at_hint,
                sources=sources,
                line_no=line_no,
                source_file=source_name,
                raw_line=raw,
                extra={k: v for k, v in kv.items() if k not in known},
            )
            seen_panels_local.add(pid)
            if pid in seen_panels:
                for pi, prev_p in enumerate(ledger.panels):
                    if prev_p.id == pid:
                        ledger.panels[pi] = pspec
                        break
            else:
                seen_panels.add(pid)
                ledger.panels.append(pspec)

        elif cmd == "caption":
            pos, _, sources = _extract_sources_and_kv(rest)
            if not pos:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="caption requires quoted text",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            # Replace starter placeholder caption or an earlier file's draft caption instead of duplicating.
            if ledger.captions and (
                ledger.captions[-1].source_file != source_name
                or "replace with source-verified" in ledger.captions[-1].text.lower()
            ):
                ledger.captions.clear()
            ledger.captions.append(
                CaptionSpec(
                    text=pos[0][0],
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                )
            )

        elif cmd == "edit":
            pos, kv, sources = _extract_sources_and_kv(rest)
            if len(pos) < 2:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="MISSING_FIELDS",
                        message="edit requires <action> <target> [\"<value>\"]",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            action = pos[0][0].lower()
            target = pos[1][0]
            val = pos[2][0] if len(pos) >= 3 else kv.get("value", "")
            ledger.edits.append(
                EditSpec(
                    action=action,
                    target=target,
                    value=val,
                    params=kv,
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                )
            )

        elif cmd == "gap":
            pos, kv, sources = _extract_sources_and_kv(rest)
            gkind = pos[0][0].lower() if pos else "missing"
            if gkind not in GAP_KINDS:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_GAP_KIND",
                        message=f"Unknown gap kind {gkind!r}; expected one of {GAP_KINDS}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                gkind = "missing"
            note = kv.get("note") or (pos[1][0] if len(pos) >= 2 else "")
            ledger.gaps.append(
                GapSpec(
                    kind=gkind,
                    about=kv.get("about", ""),
                    note=note,
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                )
            )

        else:
            ledger.errors.append(
                LedgerError(
                    line_no=line_no,
                    code="UNKNOWN_DIRECTIVE",
                    message=f"Unknown directive {cmd!r}",
                    source_file=source_name,
                    raw_line=raw,
                )
            )


def _validate_cross_references(ledger: Ledger) -> None:
    node_ids = {n.id for n in ledger.nodes}
    group_ids = {g.id for g in ledger.groups}
    data_ids = {d.id for d in ledger.data}

    for g in ledger.groups:
        if g.parent and g.parent not in group_ids:
            ledger.errors.append(
                LedgerError(
                    line_no=g.line_no,
                    code="UNKNOWN_GROUP",
                    message=f"Group {g.id!r} references unknown parent group {g.parent!r}",
                    source_file=g.source_file,
                    raw_line=g.raw_line,
                )
            )

    for n in ledger.nodes:
        if n.group and n.group not in group_ids:
            ledger.errors.append(
                LedgerError(
                    line_no=n.line_no,
                    code="UNKNOWN_GROUP",
                    message=f"Node {n.id!r} references unknown group {n.group!r}",
                    source_file=n.source_file,
                    raw_line=n.raw_line,
                )
            )

    valid_edges: list[EdgeSpec] = []
    for e in ledger.edges:
        missing = []
        if e.src not in node_ids and e.src not in group_ids:
            missing.append(e.src)
        if e.dst not in node_ids and e.dst not in group_ids:
            missing.append(e.dst)
        if missing:
            ledger.errors.append(
                LedgerError(
                    line_no=e.line_no,
                    code="UNKNOWN_ENDPOINT",
                    message=f"Edge {e.src} {e.op} {e.dst} references unknown endpoint(s): {', '.join(missing)}",
                    source_file=e.source_file,
                    raw_line=e.raw_line,
                )
            )
            continue
        valid_edges.append(e)
    ledger.edges = valid_edges

    for p in ledger.panels:
        if p.data_id and p.data_id not in data_ids:
            ledger.errors.append(
                LedgerError(
                    line_no=p.line_no,
                    code="UNKNOWN_DATA",
                    message=f"Panel {p.id!r} references unknown data id {p.data_id!r}",
                    source_file=p.source_file,
                    raw_line=p.raw_line,
                )
            )


def apply_edits(ledger: Ledger) -> tuple[Ledger, list[dict[str, Any]]]:
    """Return (v2_ledger, change_records) by applying `edit` lines to a copy of ledger."""
    v2 = copy.deepcopy(ledger)
    records: list[dict[str, Any]] = []
    nmap = v2.node_map()
    gmap = v2.group_map()
    emap = v2.edge_map()

    for ed in ledger.edits:
        rec: dict[str, Any] = {
            "line_no": ed.line_no,
            "action": ed.action,
            "target": ed.target,
            "sources": list(ed.sources),
            "reason": ed.params.get("why", ed.params.get("reason", "work order edit")),
            "applied": False,
        }
        def _merge_src(target_obj: Any) -> None:
            for sid in ed.sources:
                if sid and sid not in target_obj.sources:
                    target_obj.sources.append(sid)

        if ed.action in ("rename", "relabel"):
            if ed.target in nmap:
                rec["before"] = nmap[ed.target].label
                nmap[ed.target].label = ed.value
                _merge_src(nmap[ed.target])
                rec["after"] = ed.value
                rec["applied"] = True
            elif ed.target in gmap:
                rec["before"] = gmap[ed.target].label
                gmap[ed.target].label = ed.value
                _merge_src(gmap[ed.target])
                rec["after"] = ed.value
                rec["applied"] = True
            elif ed.action == "relabel":
                for e_obj in v2.edges:
                    if e_obj.id == ed.target:
                        rec["before"] = e_obj.label or e_obj.verb
                        e_obj.label = ed.value
                        _merge_src(e_obj)
                        rec["after"] = ed.value
                        rec["applied"] = True
                        break
        elif ed.action == "recolor":
            if ed.target in nmap:
                rec["before"] = nmap[ed.target].color
                nmap[ed.target].color = ed.value
                _merge_src(nmap[ed.target])
                rec["after"] = ed.value
                rec["applied"] = True
            elif ed.target in gmap:
                rec["before"] = gmap[ed.target].color
                gmap[ed.target].color = ed.value
                _merge_src(gmap[ed.target])
                rec["after"] = ed.value
                rec["applied"] = True
        elif ed.action == "retype" and ed.target in nmap:
            rec["before"] = nmap[ed.target].ntype
            nmap[ed.target].ntype = ed.value
            _merge_src(nmap[ed.target])
            rec["after"] = ed.value
            rec["applied"] = True
        elif ed.action == "reverb" and ed.target in emap:
            rec["before"] = emap[ed.target].verb
            emap[ed.target].verb = ed.value
            _merge_src(emap[ed.target])
            rec["after"] = ed.value
            rec["applied"] = True
        elif ed.action == "remove":
            if ed.target in nmap:
                rec["before"] = nmap[ed.target].label
                v2.nodes = [n for n in v2.nodes if n.id != ed.target]
                v2.edges = [e for e in v2.edges if e.src != ed.target and e.dst != ed.target]
                nmap = v2.node_map()
                rec["after"] = None
                rec["applied"] = True
            elif ed.target in emap:
                rec["before"] = f"{emap[ed.target].src} {emap[ed.target].op} {emap[ed.target].dst}"
                v2.edges = [e for e in v2.edges if e.id != ed.target]
                emap = v2.edge_map()
                rec["after"] = None
                rec["applied"] = True
        records.append(rec)

    v2.edits = []
    return v2, records


def write_starter(
    out_path: Path,
    *,
    kind: str = "mechanism",
    size: str = "double",
    font: str = "Arial",
    title: str = "Scientific Schematic",
    scale: str = "none",
    candidates: Optional[list[str]] = None,
    extra_hints: Optional[list[str]] = None,
) -> Path:
    """Write a `line_starter` ledger template seeded with UNVERIFIED candidate lines and case hints."""
    lines = [
        "# Evidence ledger (one claim per line; cite sentence ids after @).",
        "# Verify every UNVERIFIED candidate against its source sentence, then remove the UNVERIFIED prefix or delete the line.",
        f'figure  kind={kind} size={size} font={font} title="{title}" scale={scale}',
        "",
        "# Groups (compartments / stages): group <id> \"<label>\" at=r1-r2,c1-c2 @<id>",
        "# Nodes: node <id> \"<label>\" type=<kind> [in=<group>] at=r,c @<id>",
        "# Edges: edge <src> ->|-||--|=>|..>|<-> <dst> verb=\"<word>\" basis=direct|perturbation|hedged|figure|workorder cond=\"...\" why=\"...\" @<id>",
        "# Gaps:  gap missing|conflict|undecidable about=<id> note=\"...\" @<id>",
        "",
    ]
    if extra_hints:
        lines.extend(extra_hints)
        lines.append("")
    if candidates:
        lines.append("# Candidate relations extracted by scan (MUST verify or delete before build):")
        lines.extend(candidates)
        lines.append("")
    lines.append('caption "Replace with source-verified figure caption."')
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path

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
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from . import BASIS_VALUES, EDGE_OPERATORS, FIGURE_KINDS, GAP_KINDS, VALID_CHARTS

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
    panels: str = ""


@dataclass
class GroupSpec:
    id: str
    label: str
    parent: Optional[str] = None
    at: Optional[GridHint] = None
    gtype: str = "compartment"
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
    map_target: str = ""
    legend: str = ""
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
    at: Optional[GridHint] = None
    sources: list[str] = field(default_factory=list)
    line_no: int = 0
    source_file: str = "ledger.txt"
    raw_line: str = ""
    extra: dict[str, str] = field(default_factory=dict)
    xlabel: str = ""
    ylabel: str = ""
    scale: str = "linear"
    fit: str = ""
    color_by: str = ""
    hline: str = ""
    vline: str = ""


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


def _validate_panels_expr(expr: str) -> Optional[str]:
    """Validate 2D multi-panel layout expression like 'a/(b|c)', 'a|b', or '(a:3|b:2)/(c|d)'."""
    s = (expr or "").strip()
    if not s:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_|/:.\s()-]+", s):
        return "contains invalid characters; use panel ids with '/', '|', '()', optional ':weight'"
    depth = 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return "unmatched ')'"
    if depth != 0:
        return "unmatched '('"
    # Split top-level rows by '/'
    rows: list[str] = []
    buf: list[str] = []
    d = 0
    for ch in s:
        if ch == "(":
            d += 1
            buf.append(ch)
        elif ch == ")":
            d -= 1
            buf.append(ch)
        elif ch == "/" and d == 0:
            rows.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    rows.append("".join(buf).strip())
    if any(not r for r in rows):
        return "empty row around '/'"
    seen_ids: set[str] = set()
    for r in rows:
        rr = r
        while rr.startswith("(") and rr.endswith(")"):
            # Only strip outer parens if they match each other
            d2 = 0
            wraps = True
            for idx_c, ch in enumerate(rr):
                if ch == "(":
                    d2 += 1
                elif ch == ")":
                    d2 -= 1
                if d2 == 0 and idx_c < len(rr) - 1:
                    wraps = False
                    break
            if wraps:
                rr = rr[1:-1].strip()
            else:
                break
        if not rr:
            return "empty group '()'"
        if "/" in rr:
            return "nested '/' inside row is not supported; use top-level '/' for rows and '|' for columns"
        cols = [c.strip() for c in rr.split("|")]
        if any(not c for c in cols):
            return "empty column around '|'"
        for tok in cols:
            if ":" in tok:
                pid_s, w_s = tok.split(":", 1)
                pid_s = pid_s.strip()
                try:
                    wv = float(w_s.strip())
                except ValueError:
                    return f"non-numeric weight in {tok!r}"
                if (not math.isfinite(wv)) or wv <= 0:
                    return f"weight must be a finite positive number in {tok!r}"
            else:
                pid_s = tok.strip()
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", pid_s):
                return f"invalid panel token {tok!r}"
            pl = pid_s.lower()
            if pl in seen_ids:
                return f"duplicate panel id {pid_s!r} in panels expression"
            seen_ids.add(pl)
    return None


def tokenize_ledger_line(line: str) -> tuple[list[tuple[str, bool]], Optional[str]]:
    """Tokenize a single ledger line preserving quoted strings and key="val" pairs.

    Returns (tokens, error_message) where each token is (text, was_quoted).
    """
    tokens: list[tuple[str, bool]] = []
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i] in (" ", "\t"):
            i += 1
        if i >= n:
            break
        if line[i] == "#":
            break
        if line[i] == '"':
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                ch = line[i]
                if ch == "\\" and i + 1 < n and line[i + 1] in ('"', "\\", "n"):
                    buf.append("\n" if line[i + 1] == "n" else line[i + 1])
                    i += 2
                    continue
                if ch == '"':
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
            if ch == '"':
                # Attached quoted value right after '=' e.g. verb="binds to"
                i += 1
                closed = False
                while i < n:
                    qch = line[i]
                    if qch == "\\" and i + 1 < n and line[i + 1] in ('"', "\\", "n"):
                        buf.append("\n" if line[i + 1] == "n" else line[i + 1])
                        i += 2
                        continue
                    if qch == '"':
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
        if r2 < r1 or c2 < c1:
            return None
        return GridHint(row_start=r1, row_end=r2, col_start=c1, col_end=c2)
    mb = _AT_BOX_RE.match(s)
    if mb:
        r1, c1, r2, c2 = (int(mb.group(i)) for i in range(1, 5))
        if r2 < r1 or c2 < c1:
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
    _parse_into_ledger(ledger, text, source_name)
    _validate_cross_references(ledger)
    return ledger


def parse_ledger_files(paths: Iterable[Path]) -> Ledger:
    """Parse one or more ledger files in sorted order into a combined Ledger."""
    sorted_paths = sorted((Path(p) for p in paths), key=lambda p: p.name)
    ledger = Ledger(source_files=[str(p) for p in sorted_paths])
    for p in sorted_paths:
        content = p.read_text(encoding="utf-8", errors="replace")
        _parse_into_ledger(ledger, content, p.name)
    _validate_cross_references(ledger)
    return ledger


def _parse_into_ledger(ledger: Ledger, text: str, source_name: str) -> None:
    seen_nodes = {n.id for n in ledger.nodes}
    seen_groups = {g.id for g in ledger.groups}
    seen_data = {d.id for d in ledger.data}
    seen_panels = {p.id for p in ledger.panels}
    edge_counter = len(ledger.edges)

    for line_no, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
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
            panels_expr = kv.get("panels", ledger.figure.panels).strip()
            if panels_expr:
                p_err = _validate_panels_expr(panels_expr)
                if p_err:
                    ledger.errors.append(
                        LedgerError(
                            line_no=line_no,
                            code="INVALID_PANELS",
                            message=f"Invalid panels={panels_expr!r}: {p_err}",
                            source_file=source_name,
                            raw_line=raw,
                        )
                    )
                    panels_expr = ""
            known = {"kind", "size", "font", "title", "subtitle", "scale", "journal", "width_mm", "panels"}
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
                panels=panels_expr,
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
            if gid in seen_groups or gid in seen_nodes:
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
            known = {"at", "in", "type", "color"}
            seen_groups.add(gid)
            ledger.groups.append(
                GroupSpec(
                    id=gid,
                    label=label,
                    parent=kv.get("in") or None,
                    at=at_hint,
                    gtype=kv.get("type", "compartment"),
                    color=kv.get("color") or None,
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                    extra={k: v for k, v in kv.items() if k not in known},
                )
            )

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
            if nid in seen_nodes or nid in seen_groups:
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
            known = {"type", "in", "at", "qty", "unit", "aka", "color", "subtitle"}
            seen_nodes.add(nid)
            ledger.nodes.append(
                NodeSpec(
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
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                    extra={k: v for k, v in kv.items() if k not in known},
                )
            )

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
            edge_counter += 1
            eid = kv.get("id") or f"e{edge_counter}"
            known = {"id", "verb", "basis", "cond", "why", "show", "ok", "label"}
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
            if did in seen_data:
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
            seen_data.add(did)
            known = {"file", "sheet", "cols", "range", "block", "key", "value", "err", "unit", "map", "legend"}
            ledger.data.append(
                DataSpec(
                    id=did,
                    file=kv.get("file", ""),
                    sheet=kv.get("sheet", ""),
                    cols=kv.get("cols", kv.get("range", "")),
                    block=kv.get("block", ""),
                    key=kv.get("key", ""),
                    value=kv.get("value", ""),
                    err=kv.get("err", ""),
                    unit=kv.get("unit", ""),
                    map_target=kv.get("map", "").strip().lower(),
                    legend=kv.get("legend", ""),
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                    extra={k: v for k, v in kv.items() if k not in known},
                )
            )

        elif cmd == "calc":
            pos, kv, sources = _extract_sources_and_kv(rest)
            cid = pos[0][0] if pos else f"calc-L{line_no}"
            op = kv.get("op", "ratio").lower()
            if op not in ("diff", "ratio", "fold", "pct_change", "pct_decrease", "pp"):
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_CALC_OP",
                        message=f"calc {cid!r} invalid op {op!r}; expected diff|ratio|fold|pct_change|pct_decrease|pp",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            a_ref = kv.get("a", "")
            b_ref = kv.get("b", "")
            val_raw = kv.get("value", "")
            try:
                val_f = float(val_raw.replace(",", "").rstrip("%x"))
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
            ledger.calcs.append(
                CalcSpec(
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
            )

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
            if pid in seen_panels:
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
            chart_t = kv.get("chart", "bar").strip().lower()
            if chart_t not in VALID_CHARTS:
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_CHART",
                        message=f"panel {pid!r} unsupported chart {chart_t!r}; expected {'|'.join(VALID_CHARTS)}",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            scale_raw = kv.get("scale", "linear").strip().lower()
            scale_t = "log" if scale_raw in ("log", "log10") else ("linear" if scale_raw in ("linear", "lin", "") else scale_raw)
            if scale_t not in ("linear", "log"):
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_SCALE",
                        message=f"panel {pid!r} unsupported scale {scale_raw!r}; expected linear|log",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            fit_raw = kv.get("fit", "").strip().lower()
            fit_t = "linear" if fit_raw in ("linear", "ols") else ("" if fit_raw in ("", "none") else fit_raw)
            if fit_t not in ("", "linear"):
                ledger.errors.append(
                    LedgerError(
                        line_no=line_no,
                        code="INVALID_FIT",
                        message=f"panel {pid!r} unsupported fit {fit_raw!r}; expected ols|linear",
                        source_file=source_name,
                        raw_line=raw,
                    )
                )
                continue
            at_hint = parse_grid_hint(kv["at"]) if "at" in kv else None
            seen_panels.add(pid)
            known = {
                "chart", "data", "x", "y", "err", "unit", "title", "at",
                "xlabel", "x_label", "ylabel", "y_label", "scale", "fit",
                "color_by", "group", "hline", "vline",
            }
            ledger.panels.append(
                PanelSpec(
                    id=pid,
                    chart=chart_t,
                    data_id=kv.get("data", ""),
                    x=kv.get("x", ""),
                    y=kv.get("y", ""),
                    err=kv.get("err", ""),
                    unit=kv.get("unit", ""),
                    title=kv.get("title", ""),
                    at=at_hint,
                    sources=sources,
                    line_no=line_no,
                    source_file=source_name,
                    raw_line=raw,
                    extra={k: v for k, v in kv.items() if k not in known},
                    xlabel=kv.get("xlabel", kv.get("x_label", "")).strip(),
                    ylabel=kv.get("ylabel", kv.get("y_label", "")).strip(),
                    scale=scale_t,
                    fit=fit_t,
                    color_by=kv.get("color_by", kv.get("group", "")).strip(),
                    hline=kv.get("hline", "").strip(),
                    vline=kv.get("vline", "").strip(),
                )
            )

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
        if ed.action == "rename":
            if ed.target in nmap:
                rec["before"] = nmap[ed.target].label
                nmap[ed.target].label = ed.value
                rec["after"] = ed.value
                rec["applied"] = True
            elif ed.target in gmap:
                rec["before"] = gmap[ed.target].label
                gmap[ed.target].label = ed.value
                rec["after"] = ed.value
                rec["applied"] = True
        elif ed.action == "recolor":
            if ed.target in nmap:
                rec["before"] = nmap[ed.target].color
                nmap[ed.target].color = ed.value
                rec["after"] = ed.value
                rec["applied"] = True
            elif ed.target in gmap:
                rec["before"] = gmap[ed.target].color
                gmap[ed.target].color = ed.value
                rec["after"] = ed.value
                rec["applied"] = True
        elif ed.action == "retype" and ed.target in nmap:
            rec["before"] = nmap[ed.target].ntype
            nmap[ed.target].ntype = ed.value
            rec["after"] = ed.value
            rec["applied"] = True
        elif ed.action == "reverb" and ed.target in emap:
            rec["before"] = emap[ed.target].verb
            emap[ed.target].verb = ed.value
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
        "# Edges: edge <src> ->|-||--|=|..>|<-> <dst> verb=\"<word>\" basis=direct|perturbation|hedged|figure|workorder cond=\"...\" why=\"...\" @<id>",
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

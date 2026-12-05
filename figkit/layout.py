"""Deterministic publication-grade layout engine for figkit (W1, decision D8).

Takes coarse grid hints (`at=row,col`) from the ledger, rank-compresses sparse
indices, places missing nodes by causal rank, computes typography-safe multi-line
node boxes, encloses groups without overlap, routes orthogonal obstacle-avoiding
edges with distributed ports, places collision-free edge labels, and computes
mechanical layout metrics (`LY1`-`LY7`).

Pure Python standard library (Python 3.8+); deterministic across platforms.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from . import (
    EDGE_STYLES,
    GROUP_PALETTE,
    NODE_STYLES,
    SIZE_WIDTH_MM,
    STRUCTURE_LAYER_CYCLE,
)
from .icons import has_explicit_stage_prefix, infer_group_motif, infer_node_icon
from .ledger import EdgeSpec, GroupSpec, Ledger, NodeSpec, PanelSpec

MM_TO_PT = 72.0 / 25.4


@dataclass
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w * 0.5

    @property
    def cy(self) -> float:
        return self.y + self.h * 0.5

    def inflated(self, pad: float) -> "Rect":
        return Rect(self.x - pad, self.y - pad, self.w + 2.0 * pad, self.h + 2.0 * pad)

    def intersects(self, other: "Rect", eps: float = 0.01) -> bool:
        return (
            self.x < other.x2 - eps
            and self.x2 > other.x + eps
            and self.y < other.y2 - eps
            and self.y2 > other.y + eps
        )

    def contains(self, other: "Rect", eps: float = 0.5) -> bool:
        return (
            other.x >= self.x - eps
            and other.y >= self.y - eps
            and other.x2 <= self.x2 + eps
            and other.y2 <= self.y2 + eps
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "x": round(self.x, 2),
            "y": round(self.y, 2),
            "w": round(self.w, 2),
            "h": round(self.h, 2),
        }


@dataclass
class PlacedNode:
    spec: NodeSpec
    row: int
    col: int
    rect: Rect
    lines: list[str]
    font_size: float
    detail_font_size: float
    line_height: float
    fill: str
    stroke: str
    accent: str
    text_color: str
    rx: float
    is_slab: bool = False
    show_accent_bar: bool = False
    icon: str = ""
    icon_pad_l: float = 0.0


@dataclass
class PlacedGroup:
    spec: GroupSpec
    rect: Rect
    header_rect: Rect
    label_lines: list[str]
    font_size: float
    fill: str
    stroke: str
    header_bg: str
    header_text: str
    depth: int = 0
    header_align: str = "start"
    motif: str = "compartment"


@dataclass
class PlacedEdge:
    spec: EdgeSpec
    points: list[tuple[float, float]]
    src_side: str
    dst_side: str
    label_text: str
    label_lines: list[str]
    label_rect: Optional[Rect]
    label_font_size: float
    stroke: str
    stroke_width: float
    dash: str
    label_anchor: Optional[tuple[float, float]] = None
    label_drift_pt: float = 0.0
    label_needs_leader: bool = False
    label_needs_border: bool = False
    label_on_wire: bool = False
    label_vertical: bool = False


@dataclass
class PlacedPanel:
    spec: PanelSpec
    rect: Rect
    letter: str
    title: str


@dataclass
class LegendItem:
    kind: str  # "edge", "note", "swatch_title", or "swatch"
    op: str
    label: str
    stroke: str
    dash: str
    rect: Rect
    lines: list[str] = field(default_factory=list)
    fill: str = ""


@dataclass
class LayoutMetrics:
    node_overlaps: int = 0
    group_overlaps: int = 0
    label_overlaps: int = 0
    label_node_overlaps: int = 0
    label_other_edge_crossings: int = 0
    label_group_border_overlaps: int = 0
    label_max_drift_pt: float = 0.0
    text_overflows: int = 0
    edges_through_nodes: int = 0
    edges_through_group_headers: int = 0
    squished_arrowheads: int = 0
    squished_arrowhead_ids: list[str] = field(default_factory=list)
    orphan_nodes: int = 0
    orphan_node_ids: list[str] = field(default_factory=list)
    edge_crossings: int = 0
    bounds_violations: int = 0
    min_font_pt: float = 0.0
    min_stroke_pt: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_overlaps": self.node_overlaps,
            "group_overlaps": self.group_overlaps,
            "label_overlaps": self.label_overlaps,
            "label_node_overlaps": self.label_node_overlaps,
            "label_other_edge_crossings": self.label_other_edge_crossings,
            "label_group_border_overlaps": self.label_group_border_overlaps,
            "label_max_drift_pt": round(self.label_max_drift_pt, 2),
            "text_overflows": self.text_overflows,
            "edges_through_nodes": self.edges_through_nodes,
            "edges_through_group_headers": self.edges_through_group_headers,
            "squished_arrowheads": self.squished_arrowheads,
            "squished_arrowhead_ids": list(self.squished_arrowhead_ids),
            "orphan_nodes": self.orphan_nodes,
            "orphan_node_ids": list(self.orphan_node_ids),
            "edge_crossings": self.edge_crossings,
            "bounds_violations": self.bounds_violations,
            "min_font_pt": round(self.min_font_pt, 2),
            "min_stroke_pt": round(self.min_stroke_pt, 2),
        }


@dataclass
class FigureLayout:
    ledger: Ledger
    width_pt: float
    height_pt: float
    width_mm: float
    height_mm: float
    font_family: str
    title_lines: list[str]
    title_rect: Optional[Rect]
    title_font_size: float
    schematic_rect: Rect
    schematic_letter: str
    nodes: list[PlacedNode]
    groups: list[PlacedGroup]
    edges: list[PlacedEdge]
    panels: list[PlacedPanel]
    legend_rect: Optional[Rect]
    legend_items: list[LegendItem]
    caption_lines: list[str]
    caption_rect: Optional[Rect]
    caption_font_size: float
    scale_note: str
    metrics: LayoutMetrics
    grid_rows: int
    grid_cols: int
    scale_true_ratio: float = 0.0
    scale_drawn_ratio: float = 0.0
    scale_distortion: float = 1.0
    legend_font_size: float = 7.4
    panel_label_upper: bool = False
    fill_legend_attached: bool = False

    def node_positions(self) -> dict[str, tuple[float, float, float, float]]:
        return {n.spec.id: (n.rect.x, n.rect.y, n.rect.w, n.rect.h) for n in self.nodes}


# ---------------------------------------------------------------------------
# Deterministic text width estimation and wrapping
# ---------------------------------------------------------------------------

_NARROW_CHARS = set("iljtfI1.,:;|!'`()[] ")
_WIDE_CHARS = set("MW@#%&—–")


def measure_text_pt(text: str, font_size: float, bold: bool = False) -> float:
    """Conservative, platform-independent width estimate in points for sans-serif text."""
    if not text:
        return 0.0
    total = 0.0
    for ch in text:
        code = ord(ch)
        if code >= 0x2E80:
            w = 1.02
        elif ch in _NARROW_CHARS:
            w = 0.32
        elif ch in _WIDE_CHARS:
            w = 0.84
        elif "A" <= ch <= "Z":
            w = 0.68
        elif "0" <= ch <= "9":
            w = 0.57
        elif ch in "+-=<>×÷±°‰%":
            w = 0.60
        elif code > 127:
            w = 0.60
        else:
            w = 0.54
        total += w
    scale = 1.08 * (1.06 if bold else 1.0)
    return total * font_size * scale


_CJK_PUNCT_NO_LEAD = set("，。；：、）】》」』！？·•・,.);:!?")
_CJK_PUNCT_NO_TRAIL = set("（【《「『“‘(")


def _has_cjk(text: str) -> bool:
    return any(0x2E80 <= ord(ch) <= 0x9FFF for ch in text)


def _is_cjk_ideograph(ch: str) -> bool:
    return 0x2E80 <= ord(ch) <= 0x9FFF


def _is_fw_cjk_punct(ch: str) -> bool:
    cp = ord(ch)
    return (0x3000 <= cp <= 0x303F) or (0xFF00 <= cp <= 0xFFEF) or (0x2018 <= cp <= 0x201F)


def _split_wrappable_tokens(text: str) -> list[str]:
    """Split text into wrappable tokens: whitespace-delimited for ASCII, character/chunk-aware for CJK."""
    if not _has_cjk(text):
        return text.split()
    raw_chunks = re.findall(r"[\u2e80-\u9fff]|[^\s\u2e80-\u9fff]+", text)
    out: list[str] = []
    pending_prefix = ""
    for ch in raw_chunks:
        if len(ch) == 1 and ch in _CJK_PUNCT_NO_TRAIL:
            pending_prefix += ch
            continue
        if pending_prefix:
            ch = pending_prefix + ch
            pending_prefix = ""
        if out and len(ch) == 1 and ch in _CJK_PUNCT_NO_LEAD:
            out[-1] = out[-1] + ch
        else:
            out.append(ch)
    if pending_prefix:
        if out:
            out[-1] = out[-1] + pending_prefix
        else:
            out.append(pending_prefix)
    return out


def _join_tokens(cur: str, tok: str) -> str:
    if not cur:
        return tok
    # Omit artificial space only between two CJK ideographs, around fullwidth CJK punct, or tight delimiters
    c_end, t_beg = cur[-1], tok[0]
    if (_is_cjk_ideograph(c_end) and _is_cjk_ideograph(t_beg)) or _is_fw_cjk_punct(c_end) or _is_fw_cjk_punct(t_beg):
        return f"{cur}{tok}"
    if c_end in "([" or t_beg in ")]·•・,.;:!?":
        return f"{cur}{tok}"
    return f"{cur} {tok}"


def _wrap_segment(
    text: str,
    font_size: float,
    max_w: float,
    bold: bool = False,
    cont_font_size: Optional[float] = None,
    cont_bold: Optional[bool] = None,
) -> list[str]:
    words = _split_wrappable_tokens(text)
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for word in words:
        use_fs = font_size if not lines else (cont_font_size if cont_font_size is not None else font_size)
        use_b = bold if not lines else (cont_bold if cont_bold is not None else bold)
        cand = _join_tokens(cur, word) if cur else word
        if measure_text_pt(cand, use_fs, bold=use_b) <= max_w:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ""
            use_fs = cont_font_size if cont_font_size is not None else font_size
            use_b = cont_bold if cont_bold is not None else bold
        # Word alone fits?
        if measure_text_pt(word, use_fs, bold=use_b) <= max_w:
            cur = word
            continue
        # Break long word cleanly on '-', '/', '_' delimiters first before character chunks
        sub_tokens = [t for t in re.split(r"(?<=[/\-_])", word) if t]
        if len(sub_tokens) > 1 and all(measure_text_pt(t, use_fs, bold=use_b) <= max_w for t in sub_tokens):
            sub_cur = ""
            for st in sub_tokens:
                if sub_cur and measure_text_pt(sub_cur + st, use_fs, bold=use_b) > max_w:
                    lines.append(sub_cur)
                    sub_cur = st
                else:
                    sub_cur += st
            cur = sub_cur
            continue
        chunk = ""
        for ch in word:
            if chunk and measure_text_pt(chunk + ch, use_fs, bold=use_b) > max_w:
                lines.append(chunk)
                chunk = ch
            else:
                chunk += ch
        cur = chunk
    if cur:
        lines.append(cur)
    # Prevent awkward 1-char CJK widow on the final wrapped line by pulling 1 CJK char from previous line
    if len(lines) >= 2 and _has_cjk(lines[-1]) and len(lines[-1].strip()) == 1:
        prev = lines[-2]
        last = lines[-1].strip()
        last_fs = cont_font_size if cont_font_size is not None else font_size
        last_b = cont_bold if cont_bold is not None else bold
        if len(prev) >= 3 and _has_cjk(prev[-1]) and prev[-1] not in _CJK_PUNCT_NO_TRAIL:
            cand_last = prev[-1] + last
            if measure_text_pt(cand_last, last_fs, bold=last_b) <= max_w:
                lines[-2] = prev[:-1]
                lines[-1] = cand_last
    return lines


def wrap_node_label(
    label: str,
    title_font: float,
    detail_font: float,
    max_w: float,
) -> list[str]:
    """Wrap a node label cleanly, matching svgout (line 0 title_font bold, lines 1+ detail_font regular)."""
    if "\n" in label:
        raw_parts = [" ".join(p.split()) for p in label.splitlines()]
        raw_parts = [p for p in raw_parts if p]
        if len(raw_parts) >= 2:
            out_lines: list[str] = []
            for p_idx, part in enumerate(raw_parts):
                fs = title_font if p_idx == 0 else detail_font
                is_b = (p_idx == 0)
                seg_l = _wrap_segment(part, fs, max_w, bold=is_b, cont_font_size=detail_font, cont_bold=False)
                out_lines.extend(seg_l or [part])
            return out_lines or [""]
    clean = " ".join(label.split())
    if not clean:
        return [""]
    if measure_text_pt(clean, title_font, bold=True) <= max_w:
        return [clean]

    # Prefer breaking cleanly before '(' or fullwidth '（' when both parts are meaningful
    paren_idx = clean.find(" (")
    if paren_idx > 1 and clean.endswith(")"):
        head = clean[:paren_idx].strip()
        tail = clean[paren_idx + 1:].strip()
        head_lines = _wrap_segment(head, title_font, max_w, bold=True, cont_font_size=detail_font, cont_bold=False)
        tail_lines = _wrap_segment(tail, detail_font, max_w, bold=False)
        if head_lines and tail_lines:
            return head_lines + tail_lines
    fw_idx = clean.find("（")
    if fw_idx > 1 and clean.endswith("）"):
        head = clean[:fw_idx].strip()
        tail = clean[fw_idx:].strip()
        head_lines = _wrap_segment(head, title_font, max_w, bold=True, cont_font_size=detail_font, cont_bold=False)
        tail_lines = _wrap_segment(tail, detail_font, max_w, bold=False)
        if head_lines and tail_lines:
            return head_lines + tail_lines

    all_lines = _wrap_segment(clean, title_font, max_w, bold=True, cont_font_size=detail_font, cont_bold=False)
    return all_lines or [clean]


def wrap_plain_text(text: str, font_size: float, max_w: float, bold: bool = False) -> list[str]:
    if "\n" in text:
        raw_parts = [" ".join(p.split()) for p in text.splitlines()]
        raw_parts = [p for p in raw_parts if p]
        if len(raw_parts) >= 2:
            out: list[str] = []
            for part in raw_parts:
                out.extend(_wrap_segment(part, font_size, max_w, bold=bold))
            return out
    clean = " ".join(text.split())
    if not clean:
        return []
    return _wrap_segment(clean, font_size, max_w, bold=bold)


# ---------------------------------------------------------------------------
# Grid assignment, rank compression, and causal-rank automatic fallback
# ---------------------------------------------------------------------------

def _causal_ranks(ledger: Ledger) -> dict[str, int]:
    """Compute deterministic topological / causal ranks for all nodes."""
    node_ids = [n.id for n in ledger.nodes]
    order_idx = {nid: i for i, nid in enumerate(node_ids)}
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    indeg: dict[str, int] = {nid: 0 for nid in node_ids}

    for e in ledger.edges:
        if e.src in adj and e.dst in adj and e.src != e.dst:
            if e.dst not in adj[e.src]:
                adj[e.src].append(e.dst)
                indeg[e.dst] += 1

    rank: dict[str, int] = {nid: 0 for nid in node_ids}
    remaining = set(node_ids)
    # Kahn-like peeling with deterministic cycle breaking
    processed: list[str] = []
    while remaining:
        zeros = sorted((nid for nid in remaining if indeg[nid] == 0), key=lambda x: order_idx[x])
        if zeros:
            u = zeros[0]
        else:
            # Break cycle by lowest remaining in-degree, then declaration order
            u = min(remaining, key=lambda x: (indeg[x], order_idx[x]))
        remaining.remove(u)
        processed.append(u)
        for v in adj[u]:
            if v in remaining:
                indeg[v] = max(0, indeg[v] - 1)
                rank[v] = max(rank[v], rank[u] + 1)

    return rank


def _assign_grid(ledger: Ledger) -> tuple[dict[str, tuple[int, int]], int, int]:
    """Return compressed (row, col) grid coordinates for every node plus (n_rows, n_cols)."""
    if not ledger.nodes:
        return {}, 0, 0

    kind = ledger.figure.kind
    n_nodes = len(ledger.nodes)
    max_auto_cols = 4 if n_nodes <= 12 else (5 if n_nodes <= 25 else 6)
    ranks = _causal_ranks(ledger)
    group_order = {g.id: i + 1 for i, g in enumerate(ledger.groups)}

    raw_pos: dict[str, tuple[int, int]] = {}
    occupied: set[tuple[int, int]] = set()

    # 1. Place nodes with explicit `at=` hints first
    for node in ledger.nodes:
        if node.at is not None:
            r, c = node.at.row_start, node.at.col_start
            while (r, c) in occupied:
                c += 1
            raw_pos[node.id] = (r, c)
            occupied.add((r, c))

    # 2. Place remaining nodes automatically
    unplaced = [n for n in ledger.nodes if n.id not in raw_pos]
    if unplaced:
        if kind == "structure":
            stack_nodes = [n for n in unplaced if n.ntype in ("layer", "electrode") or n.qty is not None]
            side_nodes = [n for n in unplaced if n not in stack_nodes]
            r_cur = 1
            for n in stack_nodes:
                while (r_cur, 1) in occupied:
                    r_cur += 1
                raw_pos[n.id] = (r_cur, 1)
                occupied.add((r_cur, 1))
                r_cur += 1
            r_side = 1
            for n in side_nodes:
                # Try aligning near connected layer if possible
                target_r = r_side
                for e in ledger.edges:
                    other = e.dst if e.src == n.id else (e.src if e.dst == n.id else None)
                    if other and other in raw_pos:
                        target_r = raw_pos[other][0]
                        break
                r_try, c_try = target_r, 2
                while (r_try, c_try) in occupied:
                    r_try += 1
                raw_pos[n.id] = (r_try, c_try)
                occupied.add((r_try, c_try))
                r_side = max(r_side, r_try + 1)

        elif kind == "workflow":
            # Sort by (group_order, causal_rank, declaration order), flow left-to-right wrapping rows
            ordered = sorted(
                unplaced,
                key=lambda n: (group_order.get(n.group or "", 999), ranks[n.id], ledger.nodes.index(n)),
            )
            r_cur = 1
            c_cur = 1
            prev_group = ordered[0].group if ordered else None
            for n in ordered:
                if n.group != prev_group and c_cur > 1:
                    r_cur += 1
                    c_cur = 1
                prev_group = n.group
                while (r_cur, c_cur) in occupied:
                    c_cur += 1
                    if c_cur > max_auto_cols:
                        c_cur = 1
                        r_cur += 1
                raw_pos[n.id] = (r_cur, c_cur)
                occupied.add((r_cur, c_cur))
                c_cur += 1
                if c_cur > max_auto_cols:
                    c_cur = 1
                    r_cur += 1

        else:
            # Mechanism / concept: group-aware causal-rank layering.
            # When groups exist, keep each group in its own contiguous row band so sibling
            # group bounding boxes NEVER interleave or overlap in automatic fallback mode.
            if ledger.groups:
                gmap_loc = ledger.group_map()

                def _root_group(gid: Optional[str]) -> str:
                    cur = gid
                    seen: set[str] = set()
                    while cur and cur in gmap_loc and gmap_loc[cur].parent and cur not in seen:
                        seen.add(cur)
                        cur = gmap_loc[cur].parent
                    return cur or ""

                # Partition unplaced nodes into bands: each root group is one band; each rank of ungrouped is one band
                bands: list[tuple[float, int, list[NodeSpec]]] = []
                by_rg: dict[str, list[NodeSpec]] = {}
                ungrouped_by_rk: dict[int, list[NodeSpec]] = {}
                for n in unplaced:
                    rg = _root_group(n.group)
                    if rg:
                        by_rg.setdefault(rg, []).append(n)
                    else:
                        ungrouped_by_rk.setdefault(ranks[n.id], []).append(n)
                for rg, nodes_g in by_rg.items():
                    avg_rk = sum(ranks[n.id] for n in nodes_g) / len(nodes_g)
                    bands.append((avg_rk, group_order.get(rg, 99), sorted(nodes_g, key=lambda n: (ranks[n.id], ledger.nodes.index(n)))))
                for rk, nodes_u in ungrouped_by_rk.items():
                    bands.append((float(rk), 999, sorted(nodes_u, key=lambda n: ledger.nodes.index(n))))
                bands.sort(key=lambda b: (b[0], b[1]))

                row_offset = max((r for r, _ in occupied), default=0) + 1
                for _, _, bucket in bands:
                    r_cur = row_offset
                    c_cur = 1
                    for n in bucket:
                        while (r_cur, c_cur) in occupied:
                            c_cur += 1
                            if c_cur > max_auto_cols:
                                c_cur = 1
                                r_cur += 1
                        raw_pos[n.id] = (r_cur, c_cur)
                        occupied.add((r_cur, c_cur))
                        c_cur += 1
                        if c_cur > max_auto_cols:
                            c_cur = 1
                            r_cur += 1
                    row_offset = r_cur + 1
            else:
                by_rank: dict[int, list[NodeSpec]] = {}
                for n in unplaced:
                    by_rank.setdefault(ranks[n.id], []).append(n)
                row_offset = max((r for r, _ in occupied), default=0) + 1
                for rk in sorted(by_rank):
                    bucket = sorted(by_rank[rk], key=lambda n: ledger.nodes.index(n))
                    c_cur = 1
                    r_cur = row_offset
                    for n in bucket:
                        while (r_cur, c_cur) in occupied:
                            c_cur += 1
                            if c_cur > max_auto_cols:
                                c_cur = 1
                                r_cur += 1
                        raw_pos[n.id] = (r_cur, c_cur)
                        occupied.add((r_cur, c_cur))
                        c_cur += 1
                        if c_cur > max_auto_cols:
                            c_cur = 1
                            r_cur += 1
                    row_offset = r_cur + 1

        # Guard: if auto-placement put an ungrouped node inside a group's (r, c) span, push it out
        if ledger.groups:
            _separate_nonmembers_from_groups(ledger, raw_pos, occupied)

    # 3. Rank-compress sparse row and column indices -> 0..R-1, 0..C-1
    used_rows = sorted({r for r, _ in raw_pos.values()})
    used_cols = sorted({c for _, c in raw_pos.values()})
    r_map = {r: idx for idx, r in enumerate(used_rows)}
    c_map = {c: idx for idx, c in enumerate(used_cols)}
    compressed = {nid: (r_map[r], c_map[c]) for nid, (r, c) in raw_pos.items()}
    return compressed, len(used_rows), len(used_cols)


def _group_ancestors(gid: Optional[str], gmap: dict[str, GroupSpec]) -> set[str]:
    out: set[str] = set()
    cur = gid
    while cur and cur in gmap and cur not in out:
        out.add(cur)
        cur = gmap[cur].parent
    return out


def _separate_nonmembers_from_groups(
    ledger: Ledger,
    raw_pos: dict[str, tuple[int, int]],
    occupied: set[tuple[int, int]],
) -> None:
    gmap = ledger.group_map()
    for _ in range(3):
        moved = False
        for g in ledger.groups:
            members = [n for n in ledger.nodes if g.id in _group_ancestors(n.group, gmap)]
            if not members:
                continue
            r1 = min(raw_pos[n.id][0] for n in members)
            r2 = max(raw_pos[n.id][0] for n in members)
            c1 = min(raw_pos[n.id][1] for n in members)
            c2 = max(raw_pos[n.id][1] for n in members)
            for n in ledger.nodes:
                if n.at is not None:
                    continue
                if g.id in _group_ancestors(n.group, gmap):
                    continue
                nr, nc = raw_pos[n.id]
                if r1 <= nr <= r2 and c1 <= nc <= c2:
                    occupied.discard((nr, nc))
                    new_c = c2 + 1
                    new_r = nr
                    while (new_r, new_c) in occupied:
                        new_c += 1
                    raw_pos[n.id] = (new_r, new_c)
                    occupied.add((new_r, new_c))
                    moved = True
        if not moved:
            break


# ---------------------------------------------------------------------------
# Geometry helpers for segment-rect intersection and edge crossing detection
# ---------------------------------------------------------------------------

def _seg_intersects_rect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    rect: Rect,
) -> bool:
    """Exact axis-aligned (and general Liang-Barsky) segment vs rectangle interior test."""
    x1, y1 = p1
    x2, y2 = p2
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    checks = (
        (-dx, x1 - rect.x),
        (dx, rect.x2 - x1),
        (-dy, y1 - rect.y),
        (dy, rect.y2 - y1),
    )
    for p, q in checks:
        if abs(p) < 1e-9:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return False
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return False
                if t < t1:
                    t1 = t
    return t0 <= t1


def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segs_properly_cross(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> bool:
    """True when open segments (a1, a2) and (b1, b2) cross cleanly (not merely touching at endpoints)."""
    # Quick AABB reject
    if (
        max(a1[0], a2[0]) <= min(b1[0], b2[0]) + 0.5
        or max(b1[0], b2[0]) <= min(a1[0], a2[0]) + 0.5
        or max(a1[1], a2[1]) <= min(b1[1], b2[1]) + 0.5
        or max(b1[1], b2[1]) <= min(a1[1], a2[1]) + 0.5
    ):
        return False
    o1 = _orient(a1, a2, b1)
    o2 = _orient(a1, a2, b2)
    o3 = _orient(b1, b2, a1)
    o4 = _orient(b1, b2, a2)
    return (o1 * o2 < -1e-6) and (o3 * o4 < -1e-6)


def _segs_collinear_overlap(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
    tol: float = 1.5,
) -> bool:
    """True when two horizontal or two vertical segments overlap in length."""
    # Both horizontal
    if abs(a1[1] - a2[1]) < 0.5 and abs(b1[1] - b2[1]) < 0.5 and abs(a1[1] - b1[1]) < tol:
        lo = max(min(a1[0], a2[0]), min(b1[0], b2[0]))
        hi = min(max(a1[0], a2[0]), max(b1[0], b2[0]))
        return hi - lo > 4.0
    # Both vertical
    if abs(a1[0] - a2[0]) < 0.5 and abs(b1[0] - b2[0]) < 0.5 and abs(a1[0] - b1[0]) < tol:
        lo = max(min(a1[1], a2[1]), min(b1[1], b2[1]))
        hi = min(max(a1[1], a2[1]), max(b1[1], b2[1]))
        return hi - lo > 4.0
    return False


def _clean_polyline(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Remove duplicate consecutive points and collinear intermediate vertices."""
    if len(pts) <= 2:
        return pts
    dedup: list[tuple[float, float]] = [pts[0]]
    for p in pts[1:]:
        if math.hypot(p[0] - dedup[-1][0], p[1] - dedup[-1][1]) > 0.25:
            dedup.append(p)
    if len(dedup) <= 2:
        return dedup
    out: list[tuple[float, float]] = [dedup[0]]
    for i in range(1, len(dedup) - 1):
        a, b, c = out[-1], dedup[i], dedup[i + 1]
        same_x = abs(a[0] - b[0]) < 0.1 and abs(b[0] - c[0]) < 0.1
        same_y = abs(a[1] - b[1]) < 0.1 and abs(b[1] - c[1]) < 0.1
        dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
        if not ((same_x or same_y) and dot > 0):
            out.append(b)
    out.append(dedup[-1])
    return out


def _polyline_length(pts: list[tuple[float, float]]) -> float:
    return sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))


# ---------------------------------------------------------------------------
# Style resolution
# ---------------------------------------------------------------------------

def _resolve_node_style(
    node: NodeSpec,
    kind: str,
    slab_index: int,
) -> tuple[str, str, str, str, float, bool, bool]:
    base = NODE_STYLES.get(node.ntype, NODE_STYLES["default"])
    fill = node.color or base["fill"]
    stroke = base["stroke"]
    accent = base["accent"]
    text_color = base["text"]
    rx = float(base["rx"])
    is_slab = False
    show_accent_bar = False

    if kind == "structure" and (node.ntype in ("layer", "electrode") or node.qty is not None):
        cyc = STRUCTURE_LAYER_CYCLE[slab_index % len(STRUCTURE_LAYER_CYCLE)]
        fill = node.color or cyc["fill"]
        stroke = cyc["stroke"]
        accent = cyc["accent"]
        rx = 0.0
        is_slab = True
    elif kind == "workflow" and node.ntype in ("process", "output", "default"):
        show_accent_bar = True

    return fill, stroke, accent, text_color, rx, is_slab, show_accent_bar


# ---------------------------------------------------------------------------
# Main layout algorithm
# ---------------------------------------------------------------------------

def apply_ledger_edits(ledger: Ledger) -> tuple[Ledger, list[dict[str, Any]], set[str]]:
    """Apply `edit` directives from `ledger` onto a deep copy to produce version 2 (W7, AC7, DF5).

    Returns (v2_ledger, edit_log, allowed_changed_ids).
    """
    import copy

    v2 = copy.deepcopy(ledger)
    edit_log: list[dict[str, Any]] = []
    allowed_ids: set[str] = set()

    for ed in ledger.edits:
        act = ed.action.lower().strip()
        tgt = ed.target.strip()
        val = ed.value
        reason = ed.params.get("reason") or f"workorder edit {act} on {tgt}"

        def _merge_ed_sources(obj: Any) -> None:
            for sid in ed.sources:
                if sid and sid not in obj.sources:
                    obj.sources.append(sid)

        if act in ("rename", "set", "set_label"):
            found = False
            for n in v2.nodes:
                if n.id == tgt:
                    before = n.label
                    n.label = val
                    _merge_ed_sources(n)
                    allowed_ids.update({
                        f"node-{tgt}", f"label-node-{tgt}", f"text-node-{tgt}",
                        f"box-node-{tgt}", f"shape-node-{tgt}", f"icon-node-{tgt}",
                    })
                    edit_log.append({
                        "line_no": ed.line_no, "action": act, "target": tgt,
                        "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                    })
                    found = True
                    break
            if not found:
                for g in v2.groups:
                    if g.id == tgt:
                        before = g.label
                        g.label = val
                        _merge_ed_sources(g)
                        allowed_ids.update({f"group-{tgt}", f"text-group-{tgt}"})
                        edit_log.append({
                            "line_no": ed.line_no, "action": act, "target": tgt,
                            "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                        })
                        found = True
                        break
        elif act in ("recolor", "color", "highlight"):
            for n in v2.nodes:
                if n.id == tgt:
                    before = n.color or "default"
                    n.color = val
                    _merge_ed_sources(n)
                    allowed_ids.update({f"node-{tgt}", f"box-node-{tgt}", f"shape-node-{tgt}", f"accent-node-{tgt}", f"grad-node-{tgt}", f"icon-node-{tgt}"})
                    edit_log.append({
                        "line_no": ed.line_no, "action": act, "target": tgt,
                        "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                    })
                    break
        elif act == "retype":
            for n in v2.nodes:
                if n.id == tgt:
                    before = n.ntype
                    n.ntype = val
                    _merge_ed_sources(n)
                    allowed_ids.update({f"node-{tgt}", f"box-node-{tgt}", f"shape-node-{tgt}", f"grad-node-{tgt}", f"icon-node-{tgt}"})
                    edit_log.append({
                        "line_no": ed.line_no, "action": act, "target": tgt,
                        "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                    })
                    break
        elif act in ("relabel", "verb"):
            for e in v2.edges:
                if e.id == tgt:
                    before = e.label or e.verb
                    e.label = val
                    _merge_ed_sources(e)
                    allowed_ids.update({f"rel-{tgt}", f"lbl-rel-{tgt}", f"text-rel-{tgt}"})
                    edit_log.append({
                        "line_no": ed.line_no, "action": act, "target": tgt,
                        "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                    })
                    break
        elif act == "remove":
            v2.nodes = [n for n in v2.nodes if n.id != tgt]
            v2.edges = [e for e in v2.edges if e.id != tgt and e.src != tgt and e.dst != tgt]
            allowed_ids.update({f"node-{tgt}", f"rel-{tgt}"})
            edit_log.append({
                "line_no": ed.line_no, "action": act, "target": tgt,
                "before": tgt, "after": "(removed)", "reason": reason, "sources": list(ed.sources),
            })
        elif act == "caption":
            before = v2.caption_text()
            if v2.captions:
                v2.captions[0].text = val
            allowed_ids.add("figure-caption")
            edit_log.append({
                "line_no": ed.line_no, "action": act, "target": "caption",
                "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
            })

    return v2, edit_log, allowed_ids


def layout_figure(
    ledger: Ledger,
    locked_positions: Optional[dict[str, tuple[float, float, float, float]]] = None,
    locked_canvas_w: Optional[float] = None,
    locked_schematic_y2: Optional[float] = None,
    target_max_height_mm: Optional[float] = None,
    target_min_font_pt: float = 6.0,
    panel_label_upper: bool = False,
    _compact_level: int = 0,
    _h_compact_level: int = 0,
) -> FigureLayout:
    """Compute a complete, deterministic FigureLayout from a parsed Ledger."""
    fig = ledger.figure
    kind = fig.kind
    font_family = fig.font or "Arial"
    base_width_mm = fig.width_mm if fig.width_mm else SIZE_WIDTH_MM.get(fig.size, 180.0)
    is_narrow = base_width_mm <= 105.0
    v_scale = 1.0 if _compact_level == 0 else (0.76 if _compact_level == 1 else 0.56)
    h_scale = 1.0 if _h_compact_level == 0 else (0.72 if _h_compact_level == 1 else 0.52)

    # Typography tuned to exact final print size (points). Sized with margin so <=1.18x fit stays >=6.0 pt printed,
    # while sprawling 6-7+ column grids (>240 mm fit to 180 mm) still strictly fail printed LY6.
    f_shrink = 1.0 if _compact_level < 2 else 0.90
    title_font = (10.0 if is_narrow else 11.5) * f_shrink
    node_title_font = (7.0 if is_narrow else 8.2) * f_shrink
    node_detail_font = (6.4 if is_narrow else 7.4) * f_shrink
    group_font = (7.0 if is_narrow else 8.0) * f_shrink
    edge_font = (6.4 if is_narrow else 7.4) * f_shrink
    caption_font = (6.6 if is_narrow else 7.4) * f_shrink
    legend_font = (6.6 if is_narrow else 7.4) * f_shrink

    margin_x = 11.0 if is_narrow else 14.0
    margin_top = (12.0 if is_narrow else 15.0) * (1.0 if _compact_level == 0 else 0.72)
    margin_bottom = (12.0 if is_narrow else 15.0) * (1.0 if _compact_level == 0 else 0.72)

    grid_pos, n_rows, n_cols = _assign_grid(ledger)
    gmap = ledger.group_map()

    # Canvas width in pt: keep 2-4 col layouts strictly inside target width_mm so PDF scaling stays ~1.0x
    # (preserving true >=6.0 pt printed fonts); only widen if >=5 columns genuinely need extra room.
    target_w_pt = base_width_mm * MM_TO_PT
    if n_cols >= 5:
        min_col_w = 58.0 if is_narrow else 74.0
        col_gap_est = 16.0 if is_narrow else 24.0
        min_needed_w = 2.0 * margin_x + n_cols * min_col_w + max(0, n_cols - 1) * col_gap_est + 28.0
        if min_needed_w > target_w_pt:
            target_w_pt = min_needed_w
    canvas_w = locked_canvas_w if (locked_canvas_w and locked_canvas_w > 0) else target_w_pt
    usable_w = canvas_w - 2.0 * margin_x

    # 1. Title header
    cursor_y = margin_top
    title_lines: list[str] = []
    title_rect: Optional[Rect] = None
    if fig.title:
        title_lines = wrap_plain_text(fig.title, title_font, usable_w, bold=True)
        th = len(title_lines) * (title_font * 1.28)
        title_rect = Rect(margin_x, cursor_y, usable_w, th)
        cursor_y += th + ((8.0 if is_narrow else 12.0) * v_scale)

    # Panel letter for schematic when both schematic nodes and data panels exist; skip empty schematic on data-only figures
    has_schematic = bool(ledger.nodes or ledger.groups)
    has_panels = len(ledger.panels) > 0
    schematic_letter = "a" if (has_schematic and has_panels) else ""
    schematic_top_y = cursor_y
    if schematic_letter:
        cursor_y += 14.0

    # Reserve horizontal gutter space on left & right of grid for bypass corridors
    corridor_pad_x = (12.0 if is_narrow else 14.0) * (1.0 if _h_compact_level == 0 else (0.70 if _h_compact_level == 1 else 0.48))
    grid_usable_w = max(120.0, usable_w - 2.0 * corridor_pad_x)

    # 2. Compute column widths, node wrapping, and row heights
    placed_nodes: list[PlacedNode] = []
    placed_groups: list[PlacedGroup] = []
    node_by_id: dict[str, PlacedNode] = {}

    if locked_positions:
        # Locked-layout mode (W7 version 2 edits): preserve existing node coordinates
        slab_idx = 0
        for node in ledger.nodes:
            r, c = grid_pos.get(node.id, (0, 0))
            fill, stroke, accent, text_c, rx, is_slab, accent_bar = _resolve_node_style(node, kind, slab_idx)
            if is_slab:
                slab_idx += 1
            n_title_f = node_title_font
            n_detail_f = node_detail_font
            is_dia_l = (node.shape or "").lower() == "diamond" or node.ntype in ("checkpoint", "decision")
            inf_ic_l = infer_node_icon(node.ntype, node.label, node.shape, getattr(node, "icon", ""))
            if node.id in locked_positions:
                lx, ly, lw, lh = locked_positions[node.id]
                # Preserve exact v1 icon presence & clearance so v1 -> v2 locked edits never add/drop icon-node-*!
                use_ic_l = inf_ic_l if (inf_ic_l and not is_dia_l and lw >= 56.0) else ""
                ic_pad_l = (13.5 if (is_narrow or n_cols >= 4) else 15.0) if use_ic_l else 0.0
                pad_x = 7.0 if (kind == "workflow" and n_cols < 4) else (6.0 if n_cols >= 4 else 7.0)
                lines = wrap_node_label(node.label, n_title_f, n_detail_f, max(24.0, lw - 2.0 * pad_x - ic_pad_l))
                line_h = n_title_f * 1.30
                # Keep exact locked box height whenever tighter padding/leading fits cleanly at full font size first
                if len(lines) * line_h + 2.0 > lh:
                    for scale_f, px_try in ((1.0, 4.5), (0.96, 4.2), (0.94, 4.0), (0.92, 4.0), (0.89, 3.8), (0.86, 3.8), (0.80, 3.6), (0.74, 3.5)):
                        tf_try = max(5.1, node_title_font * scale_f)
                        df_try = max(5.0, node_detail_font * scale_f)
                        l_try = wrap_node_label(node.label, tf_try, df_try, max(24.0, lw - 2.0 * px_try - ic_pad_l))
                        lh_try = tf_try * 1.08
                        if len(l_try) * lh_try + 2.0 <= lh:
                            n_title_f, n_detail_f, lines, line_h = tf_try, df_try, l_try, lh_try
                            break
                req_h = lh if (len(lines) * line_h + 2.0 <= lh) else max(lh, len(lines) * line_h + 6.0)
                rect = Rect(lx, ly, lw, req_h)
            else:
                # Newly added node in v2: place below existing nodes
                max_y = max((v[1] + v[3] for v in locked_positions.values()), default=cursor_y)
                lw = 120.0
                use_ic_l = inf_ic_l if (inf_ic_l and not is_dia_l) else ""
                ic_pad_l = (14.5 if is_narrow else 16.5) if use_ic_l else 0.0
                lines = wrap_node_label(node.label, n_title_f, n_detail_f, max(24.0, lw - 16.0 - ic_pad_l))
                line_h = n_title_f * 1.28
                rect = Rect(margin_x + corridor_pad_x, max_y + 24.0, lw, max(26.0, len(lines) * line_h + 12.0))
            pn = PlacedNode(
                spec=node,
                row=r,
                col=c,
                rect=rect,
                lines=lines,
                font_size=n_title_f,
                detail_font_size=n_detail_f,
                line_height=line_h,
                fill=fill,
                stroke=stroke,
                accent=accent,
                text_color=text_c,
                rx=rx,
                is_slab=is_slab,
                show_accent_bar=accent_bar,
                icon=use_ic_l,
                icon_pad_l=ic_pad_l,
            )
            placed_nodes.append(pn)
            node_by_id[node.id] = pn
    elif n_rows > 0 and n_cols > 0:
        # Compute generous per-column gap (extra clearance for inter-group borders, horizontal edge labels,
        # parallel horizontal edges, and structure-stack side carrier arrows — P2/P4/P14)
        base_col_gap = (22.0 if (is_narrow or n_cols >= 4) else (28.0 if kind == "workflow" else 34.0)) * h_scale
        grp_box_spans: dict[str, tuple[int, int, int, int]] = {}
        for _g in ledger.groups:
            _gm = [grid_pos[n.id] for n in ledger.nodes if _g.id in _group_ancestors(n.group, gmap)]
            if _gm:
                grp_box_spans[_g.id] = (
                    min(p[0] for p in _gm),
                    max(p[0] for p in _gm),
                    min(p[1] for p in _gm),
                    max(p[1] for p in _gm),
                )
        occ_rc = {grid_pos[n.id] for n in ledger.nodes}
        col_gaps: list[float] = []
        for c in range(n_cols - 1):
            # Use true per-group bounding spans so empty ragged cells never hallucinate phantom +22/+13 pt gutters!
            has_distinct_both = False
            has_distinct_one = False
            for rr in range(n_rows):
                left_closes = any(r1 <= rr <= r2 and c2 == c for r1, r2, _c1, c2 in grp_box_spans.values())
                right_opens = any(r1 <= rr <= r2 and c1 == c + 1 for r1, r2, c1, _c2 in grp_box_spans.values())
                if left_closes and right_opens:
                    has_distinct_both = True
                elif (left_closes and (rr, c + 1) in occ_rc) or (right_opens and (rr, c) in occ_rc):
                    has_distinct_one = True
            if has_distinct_both:
                extra = 30.0 * h_scale  # Two group boxes literally meet between col c and c+1 on row rr
            elif has_distinct_one:
                extra = 22.0 * h_scale  # One group box meets an occupied node across col c / c+1 on row rr
            else:
                extra = 0.0
            # Structure stacks route vertical carrier arrows along the right side of col c
            if kind == "structure":
                has_same_col_edges = any(
                    e.src in grid_pos and e.dst in grid_pos
                    and grid_pos[e.src][1] == c and grid_pos[e.dst][1] == c
                    for e in ledger.edges
                )
                if has_same_col_edges:
                    extra = max(extra, 48.0 * h_scale)
            # Ensure horizontal edges between col c and c+1 have room for their true wrapped pill width (P14/P15)
            lbl_need = 0.0
            horiz_pair_counts: dict[int, int] = {}
            if n_cols <= 5:
                max_lbl_gap = (92.0 if n_cols >= 4 else 104.0) * h_scale
                grp_pad_bonus = (20.0 if has_distinct_both else (13.0 if has_distinct_one else 0.0)) * h_scale
                for e in ledger.edges:
                    if e.src in grid_pos and e.dst in grid_pos:
                        sr, sc = grid_pos[e.src]
                        dr, dc = grid_pos[e.dst]
                        if sr == dr and min(sc, dc) == c and max(sc, dc) == c + 1:
                            horiz_pair_counts[sr] = horiz_pair_counts.get(sr, 0) + 1
                            et = _format_edge_label(e)
                            if et:
                                words_e = et.split()
                                w_floor = max((measure_text_pt(w, edge_font) for w in words_e), default=20.0) + 1.5
                                w_lines = wrap_plain_text(et, edge_font, max(56.0 * h_scale, w_floor), bold=False)
                                pill_w = max((measure_text_pt(ln, edge_font) for ln in w_lines), default=20.0) + 6.5
                                lw_est = min(max_lbl_gap, pill_w + 13.5 * h_scale + grp_pad_bonus)
                                lbl_need = max(lbl_need, lw_est)
                if any(cnt >= 2 for cnt in horiz_pair_counts.values()):
                    lbl_need = max(lbl_need, 74.0 * h_scale)
            col_gaps.append(max(base_col_gap + extra, lbl_need))
        total_col_gaps = sum(col_gaps)
        min_col_slot = 54.0 if _h_compact_level >= 2 else (60.0 if _h_compact_level == 1 else 68.0)
        avail_for_cols = max(min_col_slot * n_cols, grid_usable_w - total_col_gaps)

        # Estimate label width demand per column (including vector icon clearance so NO single
        # scientific word is ever split mid-word, and single-col group headers avoid 3-line wrapping!)
        col_demand: list[float] = []
        col_min_word: list[float] = []
        ic_est_pad = 13.5 if (is_narrow or n_cols >= 4) else 15.0
        for c in range(n_cols):
            cnodes = [n for n in ledger.nodes if grid_pos[n.id][1] == c]
            if not cnodes:
                col_demand.append(72.0)
                col_min_word.append(54.0)
            else:
                def _node_ic_pad(nd: NodeSpec) -> float:
                    is_d = (nd.shape or "").lower() == "diamond" or nd.ntype in ("checkpoint", "decision")
                    if is_d:
                        return 0.0
                    return ic_est_pad if infer_node_icon(nd.ntype, nd.label, nd.shape, getattr(nd, "icon", "")) else 0.0

                def _word_w(nd: NodeSpec) -> float:
                    toks = _split_wrappable_tokens(nd.label)
                    if not toks:
                        return 40.0
                    icp = _node_ic_pad(nd)
                    best = 40.0
                    in_detail = False
                    for ti, w in enumerate(toks):
                        if w.startswith("(") or w.startswith("（") or ti >= 2:
                            in_detail = True
                        fs = node_detail_font if in_detail else node_title_font
                        best = max(best, measure_text_pt(w, fs, bold=(not in_detail)) + icp)
                    return best

                max_lbl = max(measure_text_pt(n.label, node_title_font, bold=True) + _node_ic_pad(n) for n in cnodes)
                longest_word_w = max((_word_w(n) for n in cnodes), default=40.0)
                pad_x_est = 7.0 if (kind == "workflow" and n_cols < 4) else (6.0 if n_cols >= 4 else 7.0)
                min_w_for_word = min(148.0, longest_word_w + 2.0 * pad_x_est + 2.5)
                # Give single-column groups with long headers room to stay on <= 2 balanced lines
                for g in ledger.groups:
                    g_cols = {grid_pos[n.id][1] for n in ledger.nodes if g.id in _group_ancestors(n.group, gmap)}
                    if g_cols == {c}:
                        gw_half = measure_text_pt(g.label, group_font, bold=True) * 0.56 + 10.0
                        if gw_half > min_w_for_word:
                            min_w_for_word = max(min_w_for_word, min(124.0, gw_half))
                base_cw_floor = 58.0 if is_narrow else (62.0 if _h_compact_level >= 2 else 72.0)
                col_min_word.append(max(base_cw_floor, min_w_for_word))
                col_demand.append(max(min_w_for_word, min(186.0, max_lbl * 0.62 + 22.0)))

        # If total single-word floor exceeds available width, widen canvas cleanly rather than splitting words
        min_sum = sum(col_min_word)
        if min_sum > avail_for_cols:
            extra_w = min_sum - avail_for_cols
            canvas_w += extra_w
            usable_w = canvas_w - 2.0 * margin_x
            if title_rect:
                title_rect = Rect(margin_x, title_rect.y, usable_w, title_rect.h)
            avail_for_cols = min_sum

        demand_sum = sum(col_demand) or 1.0
        col_widths = [max(col_min_word[c], avail_for_cols * (col_demand[c] / demand_sum)) for c in range(n_cols)]
        # Re-normalize if clamping pushed sum slightly over avail_for_cols
        w_sum = sum(col_widths)
        if w_sum > avail_for_cols and w_sum > min_sum:
            excess = w_sum - avail_for_cols
            slack = [max(0.0, col_widths[c] - col_min_word[c]) for c in range(n_cols)]
            slack_sum = sum(slack) or 1.0
            col_widths = [col_widths[c] - excess * (slack[c] / slack_sum) for c in range(n_cols)]
        # Clamp widths cleanly so cards aren't over-stretched and side bypass corridors + labels stay inside width_mm
        max_card_w = (152.0 if (not is_narrow and n_cols >= 3) else (174.0 if not is_narrow else 138.0)) * (1.0 if _h_compact_level == 0 else (0.86 if _h_compact_level == 1 else 0.76))
        if kind == "structure":
            max_card_w = (156.0 if not is_narrow else 130.0) * (1.0 if _h_compact_level == 0 else 0.88)
        col_widths = [max(col_min_word[c], min(col_widths[c], max_card_w)) for c in range(n_cols)]

        # Center the grid horizontally inside usable_w
        total_grid_w = sum(col_widths) + total_col_gaps
        grid_x0 = margin_x + max(corridor_pad_x, (usable_w - total_grid_w) * 0.5)
        col_x: list[float] = []
        cx_acc = grid_x0
        for c in range(n_cols):
            col_x.append(cx_acc)
            cx_acc += col_widths[c] + (col_gaps[c] if c < n_cols - 1 else 0.0)

        # Proportional scale calculation for `qty=` nodes (e.g. structure thicknesses)
        qty_vals = [n.qty for n in ledger.nodes if n.qty is not None and n.qty > 0]
        max_qty = max(qty_vals) if qty_vals else 0.0

        # Pre-compute node text wrapping, vector icon reservation, and individual node heights
        node_lines_map: dict[str, list[str]] = {}
        node_h_map: dict[str, float] = {}
        node_w_map: dict[str, float] = {}
        node_icon_map: dict[str, str] = {}
        node_icon_pad_map: dict[str, float] = {}
        line_h = node_title_font * 1.30
        pad_y = (6.5 if is_narrow else 8.0) * (1.0 if _compact_level == 0 else (0.78 if _compact_level == 1 else 0.62))
        row_node_counts: dict[int, int] = {}
        for _n in ledger.nodes:
            _rr = grid_pos[_n.id][0]
            row_node_counts[_rr] = row_node_counts.get(_rr, 0) + 1
        g_row_spans_pre: dict[str, tuple[int, int]] = {}
        for _g in ledger.groups:
            _mems = [n for n in ledger.nodes if _g.id in _group_ancestors(n.group, gmap)]
            if _mems:
                g_row_spans_pre[_g.id] = (
                    min(grid_pos[n.id][0] for n in _mems),
                    max(grid_pos[n.id][0] for n in _mems),
                )
        node_lone_wide: set[str] = set()

        for node in ledger.nodes:
            r, c = grid_pos[node.id]
            cw = col_widths[c]
            pad_x = 7.0 if (kind == "workflow" and n_cols < 4) else (6.0 if n_cols >= 4 else 7.0)
            is_slab = kind == "structure" and (node.ntype in ("layer", "electrode") or node.qty is not None)
            is_diamond = (node.shape or "").lower() == "diamond" or node.ntype in ("checkpoint", "decision")
            is_hex = (node.shape or "").lower() == "hexagon" or node.ntype == "complex"
            # Allow lone-node single-row stage banners (grouped single-row banners or long workflow steps)
            # to breathe horizontally instead of wrapping into 4-5 tall skinny lines, while keeping
            # ungrouped mechanism cascades strictly aligned inside their column gutters!
            other_multirow_spans_r = any(
                gid != node.group and r1 <= r <= r2 and r2 > r1
                for gid, (r1, r2) in g_row_spans_pre.items()
            )
            can_lone_expand = (
                kind != "structure"
                and n_cols >= 2
                and row_node_counts.get(r, 0) == 1
                and not other_multirow_spans_r
                and len(node.label.strip()) >= 24
                and (
                    (bool(node.group) and g_row_spans_pre.get(node.group, (r, r)) == (r, r))
                    or kind == "workflow"
                )
            )
            eff_cw = min(max(cw, total_grid_w * 0.62), max(cw, usable_w - 36.0)) if can_lone_expand else cw
            # Infer domain/form scientific vector icon (skip inside narrow diamonds or ultra-tiny cells)
            inferred_ic = infer_node_icon(node.ntype, node.label, node.shape, getattr(node, "icon", ""))
            use_ic = inferred_ic if (inferred_ic and not is_diamond and eff_cw >= (52.0 if is_narrow else 56.0)) else ""
            ic_pad = (13.5 if (is_narrow or n_cols >= 4) else 15.0) if use_ic else 0.0
            node_icon_map[node.id] = use_ic
            node_icon_pad_map[node.id] = ic_pad

            lines = wrap_node_label(node.label, node_title_font, node_detail_font, max(28.0, eff_cw - 2.0 * pad_x - ic_pad))
            node_lines_map[node.id] = lines

            # Compute required text width so short labels don't sit in huge empty boxes (except structure slabs)
            max_line_w = max(
                measure_text_pt(ln, node_title_font if idx == 0 else node_detail_font, bold=(idx == 0))
                for idx, ln in enumerate(lines)
            )
            if is_slab:
                nw = cw
            else:
                min_nw = min(eff_cw, 70.0 if is_narrow else 92.0)
                extra_shape_w = 24.0 if is_diamond else (12.0 if is_hex else 0.0)
                nw = min(eff_cw, max(min_nw, max_line_w + 2.0 * pad_x + 6.0 + extra_shape_w + ic_pad))
                if can_lone_expand and nw > cw + 1.0:
                    node_lone_wide.add(node.id)
                # If clamping shrunk width too close to icon + text, drop icon gracefully so text never crowds
                if use_ic and (max_line_w + ic_pad + 10.0 > nw):
                    node_icon_map[node.id] = ""
                    node_icon_pad_map[node.id] = 0.0
            node_w_map[node.id] = nw

            text_h = len(lines) * line_h
            extra_shape_h = 12.0 if is_diamond else 0.0
            min_nh = max(21.0 if is_narrow else 26.0, text_h + 2.0 * pad_y + extra_shape_h)
            if (fig.scale == "proportional" or kind == "structure") and node.qty is not None and max_qty > 0:
                # Clamped-linear proportional height so ratios read visually while text stays legible
                prop_h = 16.0 + (node.qty / max_qty) * 56.0
                nh = max(min_nh, prop_h)
            else:
                nh = min_nh
            node_h_map[node.id] = nh

        # Tighten column widths to actual widest wrapped node box per column so outer bypass corridors
        # and edge labels fit cleanly inside target width_mm without dead column air (preserves printed LY6 >= 6 pt)
        if kind != "structure":
            for c in range(n_cols):
                cnodes = [n for n in ledger.nodes if grid_pos[n.id][1] == c and n.id not in node_lone_wide]
                if not cnodes:
                    cnodes = [n for n in ledger.nodes if grid_pos[n.id][1] == c]
                if cnodes:
                    col_widths[c] = max(node_w_map[n.id] for n in cnodes)
            total_grid_w = sum(col_widths) + total_col_gaps
            grid_x0 = margin_x + max(corridor_pad_x, (usable_w - total_grid_w) * 0.5)
            col_x = []
            cx_acc = grid_x0
            for c in range(n_cols):
                col_x.append(cx_acc)
                cx_acc += col_widths[c] + (col_gaps[c] if c < n_cols - 1 else 0.0)

        # Compute row heights & row gaps (extra vertical gap when entering a new group container)
        row_heights: list[float] = []
        for r in range(n_rows):
            rnodes = [n for n in ledger.nodes if grid_pos[n.id][0] == r]
            row_heights.append(max((node_h_map[n.id] for n in rnodes), default=28.0))

        # Determine which rows start or end a group to allocate group header/footer margins cleanly
        group_row_spans: dict[str, tuple[int, int]] = {}
        for g in ledger.groups:
            members = [n for n in ledger.nodes if g.id in _group_ancestors(n.group, gmap)]
            if members:
                group_row_spans[g.id] = (
                    min(grid_pos[n.id][0] for n in members),
                    max(grid_pos[n.id][0] for n in members),
                )
        group_starts_at = {r1 for r1, _ in group_row_spans.values()}
        group_ends_at = {r2 for _, r2 in group_row_spans.values()}

        base_row_gap = (34.0 if is_narrow else (40.0 if kind == "workflow" else 46.0)) * v_scale
        row_y: list[float] = []
        cy_acc = cursor_y + ((22.0 if 0 in group_starts_at else 4.0) * (1.0 if _compact_level == 0 else 0.85))
        for r in range(n_rows):
            row_y.append(cy_acc)
            if r < n_rows - 1:
                # Tight stack gap between adjacent structure slabs in the same group
                r_nodes = [n for n in ledger.nodes if grid_pos[n.id][0] == r]
                next_nodes = [n for n in ledger.nodes if grid_pos[n.id][0] == r + 1]
                both_slabs_same_grp = (
                    kind == "structure"
                    and any(n.ntype in ("layer", "electrode") for n in r_nodes)
                    and any(n.ntype in ("layer", "electrode") for n in next_nodes)
                    and r not in group_ends_at
                    and (r + 1) not in group_starts_at
                )
                if both_slabs_same_grp:
                    # Flush-bonded device cross-section interface (Nature Energy perovskite stack standard)
                    gap = 0.0
                else:
                    gap = base_row_gap
                    if r in group_ends_at:
                        gap += max(7.5, 14.0 * v_scale)
                    if (r + 1) in group_starts_at:
                        gap += max(10.5, 22.0 * v_scale)
                    # Give multi-line vertical edge labels between row r and r+1 generous breathing room (P14)
                    for e in ledger.edges:
                        if e.src in grid_pos and e.dst in grid_pos:
                            sr_e, sc_e = grid_pos[e.src]
                            dr_e, dc_e = grid_pos[e.dst]
                            if sc_e == dc_e and min(sr_e, dr_e) == r and max(sr_e, dr_e) == r + 1:
                                et = _format_edge_label(e)
                                if et:
                                    v_lines = wrap_plain_text(et, edge_font, 82.0, bold=False)
                                    v_need = len(v_lines) * (edge_font * 1.25) + (26.0 * v_scale)
                                    gap = max(gap, v_need)
                cy_acc += row_heights[r] + gap
            else:
                cy_acc += row_heights[r] + ((14.0 if r in group_ends_at else 6.0) * (1.0 if _compact_level == 0 else 0.80))

        # Build PlacedNode objects (with continuous flush-bonded cross-section slabs on structure figures!)
        slab_idx = 0
        for node in ledger.nodes:
            r, c = grid_pos[node.id]
            fill, stroke, accent, text_c, rx, is_slab, accent_bar = _resolve_node_style(node, kind, slab_idx)
            if is_slab:
                slab_idx += 1
            nw = node_w_map[node.id]
            nh = node_h_map[node.id]
            if node.id in node_lone_wide:
                nx = min(max(grid_x0, col_x[c] + (col_widths[c] - nw) * 0.5), max(grid_x0, grid_x0 + total_grid_w - nw))
            else:
                nx = col_x[c] + (col_widths[c] - nw) * 0.5
            ny = row_y[r] + (row_heights[r] - nh) * 0.5
            pn = PlacedNode(
                spec=node,
                row=r,
                col=c,
                rect=Rect(nx, ny, nw, nh),
                lines=node_lines_map[node.id],
                font_size=node_title_font,
                detail_font_size=node_detail_font,
                line_height=line_h,
                fill=fill,
                stroke=stroke,
                accent=accent,
                text_color=text_c,
                rx=rx,
                is_slab=is_slab,
                show_accent_bar=accent_bar,
                icon=node_icon_map.get(node.id, ""),
                icon_pad_l=node_icon_pad_map.get(node.id, 0.0),
            )
            placed_nodes.append(pn)
            node_by_id[node.id] = pn

        # For structure diagrams, pack adjacent device slabs flush (gap=0) inside each stack column
        # and ensure non-slab annotation cards in side columns maintain generous >=16 pt vertical spacing!
        if kind == "structure":
            by_col_nodes: dict[int, list[PlacedNode]] = {}
            for pn in placed_nodes:
                by_col_nodes.setdefault(pn.col, []).append(pn)
            for _c_idx, c_list in by_col_nodes.items():
                c_list.sort(key=lambda p: (p.row, p.rect.y))
                slabs_in_col = [p for p in c_list if p.is_slab]
                if len(slabs_in_col) >= 2:
                    cur_sy = slabs_in_col[0].rect.y
                    prev_slab: Optional[PlacedNode] = None
                    for p in slabs_in_col:
                        if prev_slab is not None and p.spec.group != prev_slab.spec.group:
                            # Preserve vertical separation between slabs belonging to different device groups
                            cur_sy = max(cur_sy + 20.0, p.rect.y)
                        p.rect = Rect(p.rect.x, cur_sy, p.rect.w, p.rect.h)
                        cur_sy += p.rect.h
                        prev_slab = p
                non_slabs = [p for p in c_list if not p.is_slab]
                if len(non_slabs) >= 2:
                    min_card_gap = 18.0
                    for k_ns in range(1, len(non_slabs)):
                        prev_ns = non_slabs[k_ns - 1]
                        cur_ns = non_slabs[k_ns]
                        if cur_ns.rect.y < prev_ns.rect.y2 + min_card_gap:
                            cur_ns.rect = Rect(cur_ns.rect.x, prev_ns.rect.y2 + min_card_gap, cur_ns.rect.w, cur_ns.rect.h)

    # 3. Compute Group bounding boxes bottom-up around their members
    placed_groups = _place_groups(ledger, placed_nodes, node_by_id, group_font, is_narrow, compact_level=_compact_level)

    # Ensure schematic stays right of left margin even if a group padded slightly outward
    min_elem_x = min(
        [n.rect.x for n in placed_nodes] + [g.rect.x for g in placed_groups],
        default=margin_x,
    )
    if min_elem_x < margin_x + 4.0:
        shift_x = (margin_x + 4.0) - min_elem_x
        for n in placed_nodes:
            n.rect = Rect(n.rect.x + shift_x, n.rect.y, n.rect.w, n.rect.h)
        for g in placed_groups:
            g.rect = Rect(g.rect.x + shift_x, g.rect.y, g.rect.w, g.rect.h)
            g.header_rect = Rect(g.header_rect.x + shift_x, g.header_rect.y, g.header_rect.w, g.header_rect.h)

    max_elem_x = max(
        [n.rect.x2 for n in placed_nodes] + [g.rect.x2 for g in placed_groups],
        default=canvas_w - margin_x,
    )
    if max_elem_x > canvas_w - margin_x - 4.0 and not (locked_canvas_w and max_elem_x <= canvas_w - margin_x + 1.0):
        canvas_w = max_elem_x + margin_x + 12.0
        usable_w = canvas_w - 2.0 * margin_x

    # 4. Route obstacle-avoiding orthogonal edges & place collision-free labels
    placed_edges = _route_edges(
        ledger,
        placed_nodes,
        placed_groups,
        node_by_id,
        edge_font,
        canvas_w,
        margin_x,
    )

    # Expand canvas width slightly if an outer bypass corridor or edge label reached near edges
    all_x1 = [n.rect.x for n in placed_nodes] + [g.rect.x for g in placed_groups]
    all_x2 = [n.rect.x2 for n in placed_nodes] + [g.rect.x2 for g in placed_groups]
    all_y1 = [n.rect.y for n in placed_nodes] + [g.rect.y for g in placed_groups]
    all_y2 = [n.rect.y2 for n in placed_nodes] + [g.rect.y2 for g in placed_groups]
    for pe in placed_edges:
        for px, py in pe.points:
            all_x1.append(px - 6.0)
            all_x2.append(px + 6.0)
            all_y1.append(py - 6.0)
            all_y2.append(py + 6.0)
        if pe.label_rect:
            all_x1.append(pe.label_rect.x)
            all_x2.append(pe.label_rect.x2)
            all_y1.append(pe.label_rect.y)
            all_y2.append(pe.label_rect.y2)

    if all_x1 and min(all_x1) < margin_x:
        dx = margin_x - min(all_x1) + 4.0
        _shift_schematic(placed_nodes, placed_groups, placed_edges, dx, 0.0)
        all_x2 = [x + dx for x in all_x2]
    if all_x2 and max(all_x2) > canvas_w - margin_x and not (locked_canvas_w and max(all_x2) <= canvas_w - margin_x + 1.0):
        canvas_w = max(all_x2) + margin_x + 4.0
        usable_w = canvas_w - 2.0 * margin_x
        if title_rect:
            title_rect = Rect(margin_x, title_rect.y, usable_w, title_rect.h)

    min_sy = min(all_y1, default=schematic_top_y)
    # Keep generous clearance below title and panel letter 'a' so group borders never crowd 'a' (P13)
    if schematic_letter:
        need_dy = 0.0
        panel_a_clear_y = schematic_top_y + 21.0
        panel_a_zone = Rect(margin_x, schematic_top_y, 32.0, 21.0)
        for rect_el in (
            [g.rect for g in placed_groups]
            + [n.rect for n in placed_nodes]
            + [pe.label_rect for pe in placed_edges if pe.label_rect is not None]
        ):
            if rect_el.intersects(panel_a_zone):
                need_dy = max(need_dy, panel_a_clear_y - rect_el.y)
        if min_sy < schematic_top_y + 10.0 - 0.01:
            need_dy = max(need_dy, (schematic_top_y + 10.0) - min_sy)
        if need_dy > 0.01:
            _shift_schematic(placed_nodes, placed_groups, placed_edges, 0.0, need_dy)
            all_y2 = [y + need_dy for y in all_y2]
    elif title_rect and min_sy < title_rect.y2 + 6.0 - 0.01:
        dy = (title_rect.y2 + 6.0) - min_sy
        _shift_schematic(placed_nodes, placed_groups, placed_edges, 0.0, dy)
        all_y2 = [y + dy for y in all_y2]

    schematic_bot_y = max(all_y2, default=cursor_y + 40.0)
    if locked_schematic_y2 is not None and not ledger.panels:
        if schematic_bot_y + 6.0 <= locked_schematic_y2 + 0.1:
            schematic_bot_y = locked_schematic_y2 - 6.0

    # 5 & 6. Visual Grammar Legend + Data Panels (P6: when data panels exist, keep the
    # schematic grammar legend inside Panel a directly below Panel a's schematic, above Panel b).
    legend_rect: Optional[Rect] = None
    legend_items: list[LegendItem] = []
    placed_panels: list[PlacedPanel] = []

    if ledger.panels:
        if has_schematic:
            legend_rect, legend_items = _layout_legend(
                ledger,
                margin_x + 10.0,
                schematic_bot_y + 8.0,
                max(80.0, usable_w - 20.0),
                legend_font,
            )
            panel_a_bot = (legend_rect.y2 + 8.0) if legend_rect else (schematic_bot_y + 6.0)
            schematic_rect = Rect(margin_x, schematic_top_y, usable_w, max(20.0, panel_a_bot - schematic_top_y))
            cursor_y = schematic_rect.y2 + ((10.0 if is_narrow else 12.0) * v_scale)
        else:
            schematic_rect = Rect(margin_x, schematic_top_y, usable_w, 0.0)
            cursor_y = schematic_top_y

        base_letter_ord = ord("b") if has_schematic else ord("a")
        any_panel_at = any(p.at is not None for p in ledger.panels)
        if not any_panel_at:
            for idx, pspec in enumerate(ledger.panels):
                letter = pspec.id.lower() if len(pspec.id) == 1 else chr(base_letter_ord + idx)
                p_sf = 1.0 if _compact_level == 0 else (0.86 if _compact_level == 1 else 0.74)
                panel_h = (174.0 if not is_narrow else 138.0) * p_sf
                prect = Rect(margin_x, cursor_y, usable_w, panel_h)
                ptitle = pspec.title or (f"{pspec.y} vs {pspec.x}" if pspec.y and pspec.x else f"Data panel {letter}")
                placed_panels.append(PlacedPanel(spec=pspec, rect=prect, letter=letter, title=ptitle))
                cursor_y = prect.y2 + (10.0 * v_scale)
        else:
            # 2D Multi-Panel Grid Composition (e.g. a / (b | c) or 2x2) honoring PanelSpec.at!
            # Compress sparse grid row coordinates into logical vertical bands so e.g. at=5-8,1-6 + at=5-8,7-12
            # occupies ONE balanced chart row (~156pt) instead of 4 redundant stacked row heights (~640pt).
            panel_gutter = (10.0 if is_narrow else 14.0)
            placed_specs: list[tuple[int, PanelSpec, int, int, int, int]] = []
            max_spec_r = max((p.at.row_end for p in ledger.panels if p.at is not None), default=0)
            auto_r = max_spec_r + 1
            for idx, pspec in enumerate(ledger.panels):
                if pspec.at is not None:
                    r1, r2, c1, c2 = pspec.at.row_start, pspec.at.row_end, pspec.at.col_start, pspec.at.col_end
                else:
                    r1 = r2 = auto_r
                    c1 = c2 = 1
                    auto_r += 1
                placed_specs.append((idx, pspec, r1, r2, c1, c2))

            r_cuts = sorted({cut for _, _, r1, r2, _, _ in placed_specs for cut in (r1, r2 + 1)})
            # Keep only logical row bands that actually contain at least one panel
            active_bands: list[tuple[int, int]] = []
            for bi in range(len(r_cuts) - 1):
                b_lo, b_hi = r_cuts[bi], r_cuts[bi + 1]
                if any(r1 < b_hi and (r2 + 1) > b_lo for _, _, r1, r2, _, _ in placed_specs):
                    active_bands.append((b_lo, b_hi))

            # Map each panel's (r1, r2) to compressed logical band indices [br1..br2]
            band_specs: list[tuple[int, PanelSpec, int, int, int, int]] = []
            for idx, pspec, r1, r2, c1, c2 in placed_specs:
                br_idxs = [bi for bi, (b_lo, b_hi) in enumerate(active_bands) if r1 < b_hi and (r2 + 1) > b_lo]
                br1, br2 = (br_idxs[0], br_idxs[-1]) if br_idxs else (0, 0)
                band_specs.append((idx, pspec, br1, br2, c1, c2))

            has_band_span = any(br2 > br1 for _, _, br1, br2, _, _ in band_specs)
            global_max_c = max((c2 for _, _, _, _, _, c2 in band_specs), default=1)
            band_max_c: dict[int, int] = {}
            band_panel_cnt: dict[int, int] = {}
            for bi in range(len(active_bands)):
                in_b = [bs for bs in band_specs if bs[2] <= bi <= bs[3]]
                band_panel_cnt[bi] = len(in_b)
                if has_band_span:
                    band_max_c[bi] = global_max_c
                else:
                    band_max_c[bi] = max((bs[5] for bs in in_b), default=1)

            band_top: dict[int, float] = {}
            band_bot: dict[int, float] = {}
            p_sf = 1.0 if _compact_level == 0 else (0.86 if _compact_level == 1 else 0.74)
            for bi in range(len(active_bands)):
                in_b = [bs for bs in band_specs if bs[2] <= bi <= bs[3]]
                nc_r = max(1, band_max_c.get(bi, 1))
                n_side = band_panel_cnt.get(bi, 1)
                # Proportional Nature-grade panel height bounded cleanly by side-by-side column width
                unit_w_b = (usable_w - max(0, nc_r - 1) * panel_gutter) / nc_r
                min_pw = min(((bs[5] - bs[4] + 1) * unit_w_b + (bs[5] - bs[4]) * panel_gutter) for bs in in_b) if in_b else usable_w
                base_h = (156.0 if n_side >= 2 else 166.0) if not is_narrow else 132.0
                if n_side >= 2 and not is_narrow:
                    base_h = min(base_h, max(136.0, min_pw * 0.76))
                row_h = base_h * p_sf
                band_top[bi] = cursor_y
                band_bot[bi] = cursor_y + row_h
                cursor_y = band_bot[bi] + panel_gutter

            for idx, pspec, br1, br2, c1, c2 in band_specs:
                letter = pspec.id.lower() if len(pspec.id) == 1 else chr(base_letter_ord + idx)
                nc_r = max(1, band_max_c.get(br1, 1))
                # Preserve exact horizontal slot proportions while keeping a single uniform gutter between sibling panels
                in_same_row = [bs for bs in band_specs if bs[2] <= br1 <= bs[3]]
                distinct_col_slots = sorted({(bs[4], bs[5]) for bs in in_same_row})
                if not has_band_span and len(distinct_col_slots) >= 2 and (c1, c2) in distinct_col_slots:
                    total_span = sum(sc2 - sc1 + 1 for sc1, sc2 in distinct_col_slots)
                    avail_w = usable_w - (len(distinct_col_slots) - 1) * panel_gutter
                    slot_x = margin_x
                    px, pw = margin_x, usable_w
                    for sc1, sc2 in distinct_col_slots:
                        sw = avail_w * ((sc2 - sc1 + 1) / max(1, total_span))
                        if (sc1, sc2) == (c1, c2):
                            px, pw = slot_x, sw
                            break
                        slot_x += sw + panel_gutter
                else:
                    unit_w = (usable_w - max(0, nc_r - 1) * panel_gutter) / nc_r
                    px = margin_x + (c1 - 1) * (unit_w + panel_gutter)
                    pw = (c2 - c1 + 1) * unit_w + (c2 - c1) * panel_gutter
                py = band_top[br1]
                ph = band_bot[br2] - band_top[br1]
                prect = Rect(px, py, pw, ph)
                ptitle = pspec.title or (f"{pspec.y} vs {pspec.x}" if pspec.y and pspec.x else f"Data panel {letter}")
                placed_panels.append(PlacedPanel(spec=pspec, rect=prect, letter=letter, title=ptitle))
    else:
        if locked_schematic_y2 is not None and (schematic_bot_y + 6.0) <= locked_schematic_y2 + 0.1:
            schematic_rect = Rect(margin_x, schematic_top_y, usable_w, max(20.0, locked_schematic_y2 - schematic_top_y))
            cursor_y = locked_schematic_y2 + (10.0 if is_narrow else 14.0)
        else:
            schematic_rect = Rect(margin_x, schematic_top_y, usable_w, max(20.0, schematic_bot_y - schematic_top_y + 6.0))
            cursor_y = schematic_rect.y2 + (10.0 if is_narrow else 14.0)
        legend_rect, legend_items = _layout_legend(
            ledger,
            margin_x,
            cursor_y,
            usable_w,
            legend_font,
        )
        if legend_rect:
            cursor_y = legend_rect.y2 + 10.0

    # 7. Caption & Scale-ratio honesty check (SC1)
    qty_nodes = [n for n in placed_nodes if n.spec.qty is not None and n.spec.qty > 0]
    scale_true_ratio = 0.0
    scale_drawn_ratio = 0.0
    scale_distortion = 1.0
    if len(qty_nodes) >= 2:
        q_vals = [float(n.spec.qty) for n in qty_nodes if n.spec.qty is not None]
        h_vals = [n.rect.h for n in qty_nodes if n.rect.h > 0]
        if min(q_vals) > 0 and min(h_vals) > 0:
            scale_true_ratio = max(q_vals) / min(q_vals)
            scale_drawn_ratio = max(h_vals) / min(h_vals)
            scale_distortion = max(
                scale_true_ratio / max(1e-6, scale_drawn_ratio),
                scale_drawn_ratio / max(1e-6, scale_true_ratio),
            )

    scale_note = ""
    raw_caption = ledger.caption_text()
    has_scale_phrase = any(k in raw_caption.lower() for k in ("not to scale", "未按比例", "非按比例"))
    if fig.scale == "none" and not has_scale_phrase:
        scale_note = "示意图，未按比例绘制。" if _is_predominantly_cjk(ledger) else "Schematic, not to scale."
        raw_caption = f"{raw_caption} {scale_note}".strip() if raw_caption else scale_note
    elif fig.scale == "proportional":
        if scale_distortion > 1.5:
            scale_note = (
                f"Schematic, not to scale (true ratio {scale_true_ratio:.1f}:1 vs drawn "
                f"{scale_drawn_ratio:.1f}:1; nominal values labeled)."
            )
            if not has_scale_phrase:
                raw_caption = f"{raw_caption} {scale_note}".strip() if raw_caption else scale_note
        else:
            scale_note = "Layer heights drawn proportional to nominal values."

    caption_lines: list[str] = []
    caption_rect: Optional[Rect] = None
    if raw_caption:
        caption_lines = wrap_plain_text(raw_caption, caption_font, usable_w, bold=False)
        ch = len(caption_lines) * (caption_font * 1.32)
        caption_rect = Rect(margin_x, cursor_y, usable_w, ch)
        cursor_y += ch

    height_pt = cursor_y + margin_bottom
    width_mm = canvas_w / MM_TO_PT
    height_mm = height_pt / MM_TO_PT

    # 8. Mechanical layout verification metrics (LY1 - LY9)
    metrics = _compute_metrics(
        canvas_w,
        height_pt,
        placed_nodes,
        placed_groups,
        placed_edges,
        title_font if title_rect else 99.0,
        caption_font if caption_rect else 99.0,
        legend_font if legend_rect else 99.0,
        kind=kind,
    )

    result = FigureLayout(
        ledger=ledger,
        width_pt=canvas_w,
        height_pt=height_pt,
        width_mm=width_mm,
        height_mm=height_mm,
        font_family=font_family,
        title_lines=title_lines,
        title_rect=title_rect,
        title_font_size=title_font,
        schematic_rect=schematic_rect,
        schematic_letter=schematic_letter,
        nodes=placed_nodes,
        groups=placed_groups,
        edges=placed_edges,
        panels=placed_panels,
        legend_rect=legend_rect,
        legend_items=legend_items,
        caption_lines=caption_lines,
        caption_rect=caption_rect,
        caption_font_size=caption_font,
        scale_note=scale_note,
        metrics=metrics,
        grid_rows=n_rows,
        grid_cols=n_cols,
        scale_true_ratio=round(scale_true_ratio, 3),
        scale_drawn_ratio=round(scale_drawn_ratio, 3),
        scale_distortion=round(scale_distortion, 3),
        legend_font_size=legend_font,
        panel_label_upper=panel_label_upper,
    )

    # Width-aware horizontal compaction when spacing bloat widens SVG past target width_mm and shrinks printed font < LY6 floor (D25-10)
    if (
        _compact_level == 0
        and _h_compact_level == 0
        and not locked_positions
        and result.width_mm > base_width_mm * 1.04
    ):
        eff_scale_w = base_width_mm / max(1.0, result.width_mm)
        cur_printed_f = result.metrics.min_font_pt * eff_scale_w
        cur_printed_s = result.metrics.min_stroke_pt * eff_scale_w
        f_target = float(target_min_font_pt or 6.0)
        if cur_printed_f < f_target + 0.05 or cur_printed_s < 0.50:
            best_w = result
            best_pf = cur_printed_f
            best_ps = cur_printed_s
            for hlvl in (1, 2):
                cand = layout_figure(
                    ledger,
                    locked_positions=None,
                    locked_canvas_w=locked_canvas_w,
                    locked_schematic_y2=locked_schematic_y2,
                    target_max_height_mm=target_max_height_mm,
                    target_min_font_pt=target_min_font_pt,
                    panel_label_upper=panel_label_upper,
                    _compact_level=0,
                    _h_compact_level=hlvl,
                )
                c_scale_w = base_width_mm / max(1.0, cand.width_mm)
                c_pf = cand.metrics.min_font_pt * c_scale_w
                c_ps = cand.metrics.min_stroke_pt * c_scale_w
                c_clean = (
                    cand.metrics.node_overlaps <= best_w.metrics.node_overlaps
                    and cand.metrics.group_overlaps <= best_w.metrics.group_overlaps
                    and cand.metrics.label_overlaps <= best_w.metrics.label_overlaps
                    and cand.metrics.label_node_overlaps <= best_w.metrics.label_node_overlaps
                    and cand.metrics.edges_through_nodes <= best_w.metrics.edges_through_nodes
                    and cand.metrics.bounds_violations <= best_w.metrics.bounds_violations
                    and cand.metrics.text_overflows <= best_w.metrics.text_overflows
                    and cand.metrics.edges_through_group_headers <= best_w.metrics.edges_through_group_headers
                    and cand.metrics.squished_arrowheads <= best_w.metrics.squished_arrowheads
                )
                improves_font = c_pf > best_pf + 0.05
                improves_stroke = best_ps < 0.50 and c_ps > best_ps + 0.01 and c_pf >= best_pf - 0.02
                if c_clean and (improves_font or improves_stroke):
                    best_w = cand
                    best_pf = c_pf
                    best_ps = c_ps
                    if best_pf >= f_target + 0.05 and best_ps >= 0.50 and best_w.width_mm <= base_width_mm * 1.06:
                        break
            result = best_w

    # Height-aware vertical compaction when explicit journal/workorder target_max_height_mm is exceeded
    if (
        _compact_level == 0
        and target_max_height_mm is not None
        and target_max_height_mm > 20.0
        and not locked_positions
    ):
        eff_scale = base_width_mm / max(1.0, result.width_mm)
        eff_h_mm = result.height_mm * eff_scale
        if eff_h_mm > target_max_height_mm - 1.0:
            best = result
            best_h = eff_h_mm
            min_f_floor = max(5.2, float(target_min_font_pt or 6.0) - 0.15)
            # Deduplicate (compact_level, h_compact_level) pairs to eliminate redundant layout passes
            for lvl, h_lvl in dict.fromkeys(((1, _h_compact_level), (2, _h_compact_level), (2, max(1, _h_compact_level)))):
                cand = layout_figure(
                    ledger,
                    locked_positions=None,
                    locked_canvas_w=locked_canvas_w,
                    locked_schematic_y2=locked_schematic_y2,
                    target_max_height_mm=None,
                    target_min_font_pt=target_min_font_pt,
                    panel_label_upper=panel_label_upper,
                    _compact_level=lvl,
                    _h_compact_level=h_lvl,
                )
                c_scale = base_width_mm / max(1.0, cand.width_mm)
                c_h = cand.height_mm * c_scale
                c_clean = (
                    cand.metrics.node_overlaps <= best.metrics.node_overlaps
                    and cand.metrics.group_overlaps <= best.metrics.group_overlaps
                    and cand.metrics.label_overlaps <= best.metrics.label_overlaps
                    and cand.metrics.label_node_overlaps <= best.metrics.label_node_overlaps
                    and cand.metrics.edges_through_nodes <= best.metrics.edges_through_nodes
                    and cand.metrics.bounds_violations <= best.metrics.bounds_violations
                    and cand.metrics.text_overflows <= best.metrics.text_overflows
                    and cand.metrics.edges_through_group_headers <= best.metrics.edges_through_group_headers
                    and cand.metrics.squished_arrowheads <= best.metrics.squished_arrowheads
                    and cand.metrics.min_font_pt * c_scale >= min_f_floor
                )
                if c_clean and c_h < best_h:
                    best = cand
                    best_h = c_h
                    if best_h <= target_max_height_mm - 1.0:
                        break
            # Gated last-resort 2-row workflow snake fold for tall single-column 5..8-stage workflows
            root_grps = [g for g in ledger.groups if not g.parent]
            if (
                best_h > target_max_height_mm - 1.0
                and ledger.figure.kind == "workflow"
                and not ledger.panels
                and 5 <= len(root_grps) <= 8
                and all(not g.parent for g in ledger.groups)
            ):
                g_mems = {g.id: [n for n in ledger.nodes if n.group == g.id] for g in root_grps}
                all_grouped = all(bool(n.group) for n in ledger.nodes)
                max_per_g = max((len(v) for v in g_mems.values()), default=0)
                node_col_map = {pn.spec.id: pn.col for pn in best.nodes}
                is_single_col_stack = (
                    all_grouped
                    and 1 <= max_per_g <= 4
                    and bool(node_col_map)
                    and len(set(node_col_map.values())) == 1
                )
                if is_single_col_stack:
                    from copy import deepcopy
                    from .ledger import GridHint

                    sn_ledger = deepcopy(ledger)
                    sn_roots = [g for g in sn_ledger.groups if not g.parent]
                    top_k = math.ceil(len(sn_roots) / 2)
                    top_max_r = max((len([n for n in sn_ledger.nodes if n.group == g.id]) for g in sn_roots[:top_k]), default=1)
                    for gi, sg in enumerate(sn_roots):
                        mems_s = [n for n in sn_ledger.nodes if n.group == sg.id]
                        if gi < top_k:
                            col_i = gi + 1
                            r_base = 1
                        else:
                            col_i = (gi - top_k) + 1
                            r_base = top_max_r + 1
                        r_end = r_base + max(0, len(mems_s) - 1)
                        sg.at = GridHint(row_start=r_base, row_end=r_end, col_start=col_i, col_end=col_i)
                        for mi, mn in enumerate(mems_s):
                            mn.at = GridHint(row_start=r_base + mi, row_end=r_base + mi, col_start=col_i, col_end=col_i)
                    cand_sn = layout_figure(
                        sn_ledger,
                        locked_positions=None,
                        locked_canvas_w=locked_canvas_w,
                        locked_schematic_y2=locked_schematic_y2,
                        target_max_height_mm=None,
                        target_min_font_pt=target_min_font_pt,
                        panel_label_upper=panel_label_upper,
                        _compact_level=1,
                        _h_compact_level=1,
                    )
                    sn_scale = base_width_mm / max(1.0, cand_sn.width_mm)
                    sn_h = cand_sn.height_mm * sn_scale
                    sn_clean = (
                        cand_sn.metrics.node_overlaps == 0
                        and cand_sn.metrics.group_overlaps == 0
                        and cand_sn.metrics.label_overlaps == 0
                        and cand_sn.metrics.label_node_overlaps == 0
                        and cand_sn.metrics.edges_through_nodes == 0
                        and cand_sn.metrics.bounds_violations == 0
                        and cand_sn.metrics.text_overflows == 0
                        and cand_sn.metrics.edges_through_group_headers == 0
                        and cand_sn.metrics.squished_arrowheads == 0
                        and cand_sn.metrics.min_font_pt * sn_scale >= min_f_floor
                    )
                    if sn_clean and sn_h < best_h * 0.88:
                        cand_sn.ledger = ledger
                        best = cand_sn
            return best

    return result


def _shift_schematic(
    nodes: list[PlacedNode],
    groups: list[PlacedGroup],
    edges: list[PlacedEdge],
    dx: float,
    dy: float,
) -> None:
    for n in nodes:
        n.rect = Rect(n.rect.x + dx, n.rect.y + dy, n.rect.w, n.rect.h)
    for g in groups:
        g.rect = Rect(g.rect.x + dx, g.rect.y + dy, g.rect.w, g.rect.h)
        g.header_rect = Rect(g.header_rect.x + dx, g.header_rect.y + dy, g.header_rect.w, g.header_rect.h)
    for e in edges:
        e.points = [(px + dx, py + dy) for px, py in e.points]
        if e.label_rect:
            e.label_rect = Rect(e.label_rect.x + dx, e.label_rect.y + dy, e.label_rect.w, e.label_rect.h)
        if e.label_anchor:
            e.label_anchor = (e.label_anchor[0] + dx, e.label_anchor[1] + dy)


def _place_groups(
    ledger: Ledger,
    placed_nodes: list[PlacedNode],
    node_by_id: dict[str, PlacedNode],
    group_font: float,
    is_narrow: bool,
    compact_level: int = 0,
) -> list[PlacedGroup]:
    gmap = ledger.group_map()
    depths: dict[str, int] = {}
    for g in ledger.groups:
        depths[g.id] = len(_group_ancestors(g.parent, gmap))

    # Process deepest groups first so parent groups enclose child groups cleanly
    ordered = sorted(ledger.groups, key=lambda g: (-depths[g.id], ledger.groups.index(g)))
    placed_map: dict[str, PlacedGroup] = {}
    c_fac = 1.0 if compact_level == 0 else (0.76 if compact_level == 1 else 0.58)
    base_pad_x = (10.0 if is_narrow else 13.0) * (1.0 if compact_level == 0 else 0.85)
    base_pad_bottom = (10.0 if is_narrow else 13.0) * c_fac
    hdr_extra = 6.0 if compact_level == 0 else (4.0 if compact_level == 1 else 3.0)
    header_h = group_font * (1.35 if compact_level == 0 else 1.22) + hdr_extra

    _bio_ntypes = {
        "protein", "kinase", "enzyme", "phosphatase", "receptor", "gene", "tf",
        "cell", "phenotype", "clinical", "ligand", "drug", "metabolite", "antibody", "complex",
    }
    _non_bio_ntypes = {"catalyst", "electrode", "layer", "substrate", "material"}
    _bio_kw_re = re.compile(
        r"\b(?:cell|plasma|mitochondri\w*|nucleus|chromatin|cytoplasm|cytosol|lipid|phospholipid|"
        r"protein|kinase|enzyme|receptor|gene|mrna|apoptosis|ferroptosis|mitophagy|autophagy|"
        r"signaling|pathway|patient|tumor|cancer|lysosom\w*|endosom\w*|golgi|vesicle)\b|"
        r"细胞|线粒体|细胞核|胞质|蛋白|激酶|受体|基因|自噬|凋亡|信号通路",
        re.I,
    )
    _mat_kw_re = re.compile(
        r"\b(?:mof|cof|mxene|zeolite|ceramic|perovskite|electrolyte|electrode|cathode|anode|"
        r"catalyst|catalytic|osmotic|lamellar|nanosheet|nanochannel|pvdf|ptfe|solar|battery|"
        r"halide|graphene|tcpp|nafion|electrocataly\w*)\b|"
        r"层状膜|陶瓷膜|无机膜|渗透膜|纳米通道|多孔膜|电极|催化|电解质|电池|钙钛矿",
        re.I,
    )
    all_lbl_blob = " ".join(
        [ledger.figure.title] + [g.label for g in ledger.groups] + [n.label for n in ledger.nodes]
    )
    bio_score = sum(2 for n in ledger.nodes if (n.ntype or "").lower() in _bio_ntypes) + len(_bio_kw_re.findall(all_lbl_blob))
    mat_score = sum(2 for n in ledger.nodes if (n.ntype or "").lower() in _non_bio_ntypes) + len(_mat_kw_re.findall(all_lbl_blob))
    is_bio_ctx: Optional[bool] = (
        True if (bio_score > 0 and bio_score >= mat_score) else (False if mat_score > 0 else None)
    )

    for idx, g in enumerate(ordered):
        child_rects: list[Rect] = []
        has_child_ptm = False
        for n in placed_nodes:
            if n.spec.group == g.id:
                child_rects.append(n.rect)
                if getattr(n.spec, "ptm", ""):
                    has_child_ptm = True
        for cg in ledger.groups:
            if cg.parent == g.id and cg.id in placed_map:
                child_rects.append(placed_map[cg.id].rect)
        if not child_rects:
            continue

        motif = infer_group_motif(getattr(g, "style", ""), g.label, ledger.figure.kind, is_bio_context=is_bio_ctx)
        is_mem = motif == "membrane"
        is_cat = motif == "catalyst"
        pad_x = (base_pad_x + 2.5) if is_mem else base_pad_x
        pad_bottom = (base_pad_bottom + 2.0) if is_mem else ((base_pad_bottom + 11.0) if is_cat else base_pad_bottom)
        top_clear = ((10.5 if is_mem else 8.0) * c_fac) + (5.5 if has_child_ptm else 0.0)

        x1 = min(r.x for r in child_rects) - pad_x
        y1 = min(r.y for r in child_rects) - header_h - top_clear
        x2 = max(r.x2 for r in child_rects) + pad_x
        y2 = max(r.y2 for r in child_rects) + pad_bottom

        # Ensure header label fits inside group width (account for workflow stage badge when shown)
        gw = x2 - x1
        show_badge = (motif == "workflow_stage" and not has_explicit_stage_prefix(g.label))
        hdr_pad_extra = 18.0 if show_badge else 0.0
        lbl_lines = wrap_plain_text(g.label, group_font, max(50.0, gw - 12.0 - hdr_pad_extra), bold=True)
        real_header_h = max(header_h, len(lbl_lines) * (group_font * 1.22) + hdr_extra)
        if real_header_h > header_h:
            y1 -= real_header_h - header_h

        pal = GROUP_PALETTE[ledger.groups.index(g) % len(GROUP_PALETTE)]
        rect = Rect(x1, y1, x2 - x1, y2 - y1)
        hrect = Rect(x1, y1, x2 - x1, real_header_h)
        placed_map[g.id] = PlacedGroup(
            spec=g,
            rect=rect,
            header_rect=hrect,
            label_lines=lbl_lines,
            font_size=group_font,
            fill=g.color or pal["fill"],
            stroke=pal["stroke"],
            header_bg=pal["header_bg"],
            header_text=pal["header_text"],
            depth=depths[g.id],
            motif=motif,
        )

    # Return outer-to-inner drawing order so parent fills draw behind child groups
    return [placed_map[g.id] for g in sorted(ledger.groups, key=lambda g: (depths[g.id], ledger.groups.index(g))) if g.id in placed_map]


def _pick_sides(
    src: Rect,
    dst: Rect,
    kind: str,
    src_row: int,
    src_col: int,
    dst_row: int,
    dst_col: int,
    occupied_cells: Optional[set[tuple[int, int]]] = None,
) -> tuple[str, str]:
    """Choose natural departure/arrival faces between src and dst using open adjacent cells."""
    if src_row == dst_row:
        return ("right", "left") if dst_col >= src_col else ("left", "right")
    if src_col == dst_col:
        if kind == "structure":
            # Route carrier transport cleanly along the right edge of stacked slabs
            return ("right", "right")
        return ("bottom", "top") if dst_row > src_row else ("top", "bottom")
    if kind == "workflow" and dst_row > src_row and dst_col == 0 and (
        (src_col - dst_col) >= 2
        or (occupied_cells and src_col >= max((cc for rr, cc in occupied_cells if rr == src_row), default=src_col) and src_col > 0)
    ):
        # Workflow row-wrap: leave bottom of upper row's rightmost stage, wrap around left into lower row col 0 (P5)
        return ("bottom", "left")

    occ = occupied_cells or set()
    v_step = 1 if dst_row > src_row else -1
    h_step = 1 if dst_col > src_col else -1
    v_out = "bottom" if v_step > 0 else "top"
    h_out = "right" if h_step > 0 else "left"
    v_in = "top" if v_step > 0 else "bottom"
    h_in = "left" if h_step > 0 else "right"

    src_v_free = (src_row + v_step, src_col) not in occ
    src_h_free = (src_row, src_col + h_step) not in occ
    dst_v_free = (dst_row - v_step, dst_col) not in occ
    dst_h_free = (dst_row, dst_col - h_step) not in occ

    # Prefer exiting through an empty neighboring cell so we don't crowd adjacent nodes
    if src_v_free and not src_h_free:
        ss = v_out
    elif src_h_free and not src_v_free:
        ss = h_out
    elif kind == "workflow":
        ss = h_out if abs(dst.cx - src.cx) >= abs(dst.cy - src.cy) * 0.6 else v_out
    else:
        # Cross-row transitions in mechanisms/charts read most cleanly leaving vertically through row gutters
        ss = v_out

    if dst_h_free and not dst_v_free:
        ds = h_in
    elif dst_v_free and not dst_h_free:
        ds = v_in
    elif ss in ("top", "bottom"):
        ds = v_in
    else:
        ds = h_in
    return (ss, ds)


def _resolve_shape_kind(node: Optional[NodeSpec]) -> str:
    """Resolve rendered SVG shape kind identically to svgout._resolve_node_shape (P23)."""
    if node is None:
        return "rect"
    explicit = (node.shape or "").strip().lower()
    if explicit in ("rect", "pill", "capsule", "hexagon", "diamond", "ellipse"):
        return explicit
    nt = (node.ntype or "").strip().lower()
    if nt == "metabolite":
        return "pill"
    if nt in ("checkpoint", "decision"):
        return "diamond"
    if nt == "complex":
        return "hexagon"
    return "rect"


def _anchor_on_side(rect: Rect, side: str, frac: float, shape: str = "rect") -> tuple[float, float]:
    """Compute exact point on the visible perimeter of `shape` along `side` at fraction `frac` (P23)."""
    sh = (shape or "rect").strip().lower()
    f = max(0.14, min(0.86, frac)) if sh == "rect" else max(0.18, min(0.82, frac))
    u = abs(2.0 * f - 1.0)  # 0 at face midpoint, 1 at bounding-box corner

    if sh == "diamond":
        if side == "top":
            return (rect.x + rect.w * f, rect.y + u * (rect.h * 0.5))
        if side == "bottom":
            return (rect.x + rect.w * f, rect.y2 - u * (rect.h * 0.5))
        if side == "left":
            return (rect.x + u * (rect.w * 0.5), rect.y + rect.h * f)
        return (rect.x2 - u * (rect.w * 0.5), rect.y + rect.h * f)

    if sh == "ellipse":
        rx, ry = rect.w * 0.5, rect.h * 0.5
        s = math.sqrt(max(0.0, 1.0 - u * u))
        if side == "top":
            return (rect.x + rect.w * f, rect.cy - ry * s)
        if side == "bottom":
            return (rect.x + rect.w * f, rect.cy + ry * s)
        if side == "left":
            return (rect.cx - rx * s, rect.y + rect.h * f)
        return (rect.cx + rx * s, rect.y + rect.h * f)

    if sh == "hexagon":
        ch = min(9.0, rect.w * 0.16, rect.h * 0.46)
        if side in ("top", "bottom"):
            px = rect.x + rect.w * f
            d_edge = min(px - rect.x, rect.x2 - px)
            dy = ((1.0 - d_edge / ch) * (rect.h * 0.5)) if (ch > 1e-6 and d_edge < ch) else 0.0
            return (px, rect.y + dy) if side == "top" else (px, rect.y2 - dy)
        py = rect.y + rect.h * f
        dx = u * ch
        return (rect.x + dx, py) if side == "left" else (rect.x2 - dx, py)

    if sh in ("pill", "capsule"):
        pr = min(rect.h * 0.5, rect.w * 0.45)
        if side in ("top", "bottom"):
            px = rect.x + rect.w * f
            if px < rect.x + pr:
                dc = (rect.x + pr) - px
                dy = pr - math.sqrt(max(0.0, pr * pr - dc * dc))
            elif px > rect.x2 - pr:
                dc = px - (rect.x2 - pr)
                dy = pr - math.sqrt(max(0.0, pr * pr - dc * dc))
            else:
                dy = 0.0
            return (px, rect.y + dy) if side == "top" else (px, rect.y2 - dy)
        py = rect.y + rect.h * f
        dy_c = min(pr, abs(py - rect.cy))
        dx = pr - math.sqrt(max(0.0, pr * pr - dy_c * dy_c))
        return (rect.x + dx, py) if side == "left" else (rect.x2 - dx, py)

    if side == "top":
        return (rect.x + rect.w * f, rect.y)
    if side == "bottom":
        return (rect.x + rect.w * f, rect.y2)
    if side == "left":
        return (rect.x, rect.y + rect.h * f)
    return (rect.x2, rect.y + rect.h * f)


def _point_in_shape_shrunk(px: float, py: float, rect: Rect, shape: str, margin: float) -> bool:
    """Return True iff point (px, py) lies strictly inside `shape` shrunk inward by `margin`."""
    sh = (shape or "rect").strip().lower()
    if sh == "rect":
        return (rect.x + margin < px < rect.x2 - margin) and (rect.y + margin < py < rect.y2 - margin)
    rx = rect.w * 0.5
    ry = rect.h * 0.5
    if rx <= margin + 0.5 or ry <= margin + 0.5:
        return False
    dx = abs(px - rect.cx)
    dy = abs(py - rect.cy)
    if sh == "diamond":
        return (dx / (rx - margin) + dy / (ry - margin)) < 1.0
    if sh == "ellipse":
        return ((dx / (rx - margin)) ** 2 + (dy / (ry - margin)) ** 2) < 1.0
    if sh == "hexagon":
        if dy >= ry - margin or dx >= rx - margin:
            return False
        ch = min(9.0, rect.w * 0.16, rect.h * 0.46)
        x_lim = (rx - ch) + (1.0 - dy / max(1.0, ry)) * ch - margin
        return dx < x_lim
    if sh in ("pill", "capsule"):
        if dy >= ry - margin or dx >= rx - margin:
            return False
        pr = min(rect.h * 0.5, rect.w * 0.45)
        flat_half = max(0.0, rx - pr)
        if dx <= flat_half:
            return True
        return math.hypot(dx - flat_half, dy) < max(0.5, pr - margin)
    return (rect.x + margin < px < rect.x2 - margin) and (rect.y + margin < py < rect.y2 - margin)


def _seg_intersects_shape_interior(
    a: tuple[float, float],
    b: tuple[float, float],
    rect: Rect,
    shape: str,
    margin: float,
) -> bool:
    """Shape-aware interior intersection check so wires landing on sloped diamond/ellipse edges never false-hit (P23)."""
    inner_box = rect.inflated(-margin)
    if inner_box.w <= 0 or inner_box.h <= 0:
        return False
    if not _seg_intersects_rect(a, b, inner_box):
        return False
    sh = (shape or "rect").strip().lower()
    if sh == "rect":
        return True
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    t_star = 0.5 if l2 < 1e-9 else max(0.0, min(1.0, ((rect.cx - a[0]) * vx + (rect.cy - a[1]) * vy) / l2))
    for t in (t_star, 0.08, 0.20, 0.35, 0.50, 0.65, 0.80, 0.92):
        if _point_in_shape_shrunk(a[0] + t * vx, a[1] + t * vy, rect, sh, margin):
            return True
    return False


def _stub_point(pt: tuple[float, float], side: str, dist: float) -> tuple[float, float]:
    if side == "top":
        return (pt[0], pt[1] - dist)
    if side == "bottom":
        return (pt[0], pt[1] + dist)
    if side == "left":
        return (pt[0] - dist, pt[1])
    return (pt[0] + dist, pt[1])


def _route_edges(
    ledger: Ledger,
    placed_nodes: list[PlacedNode],
    placed_groups: list[PlacedGroup],
    node_by_id: dict[str, PlacedNode],
    edge_font: float,
    canvas_w: float,
    margin_x: float,
) -> list[PlacedEdge]:
    if not ledger.edges:
        return []

    group_rect_map = {g.spec.id: g.rect for g in placed_groups}
    kind = ledger.figure.kind

    def get_rect_and_rc(eid: str) -> tuple[Optional[Rect], int, int]:
        if eid in node_by_id:
            pn = node_by_id[eid]
            return pn.rect, pn.row, pn.col
        if eid in group_rect_map:
            return group_rect_map[eid], 0, 0
        return None, 0, 0

    # Pre-compute per-group candidate header text boxes (start/end/middle) so vertical cross-group edges
    # can drop straight down into top ports whenever at least one header alignment remains clear (P5/D45).
    group_by_id = {g.spec.id: g for g in placed_groups}
    group_hdr_cands: dict[str, list[tuple[str, Rect]]] = {}
    for g in placed_groups:
        hr = g.header_rect
        tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0)
        extra_b = 18.0 if (getattr(g, "motif", "") == "workflow_stage" and not has_explicit_stage_prefix(g.spec.label)) else 0.0
        w_eff = min(hr.w - 4.0, tw + 18.0 + extra_b)
        group_hdr_cands[g.spec.id] = [
            ("start", Rect(max(hr.x, hr.x + 2.0), hr.y, w_eff, hr.h)),
            ("end", Rect(max(hr.x, hr.x2 - w_eff - 2.0), hr.y, w_eff, hr.h)),
            ("middle", Rect(max(hr.x, hr.cx - w_eff * 0.5), hr.y, w_eff, hr.h)),
        ]

    # Pre-choose sides so we can distribute ports evenly on multi-edge faces
    occupied_cells = {(n.row, n.col) for n in placed_nodes}
    edge_sides: list[tuple[str, str]] = []
    port_buckets: dict[tuple[str, str], list[tuple[tuple[float, float], int, str]]] = {}

    def _shape_of(eid: str) -> str:
        pn_s = node_by_id.get(eid)
        return _resolve_shape_kind(pn_s.spec) if pn_s is not None else "rect"

    for idx, e in enumerate(ledger.edges):
        sr, srow, scol = get_rect_and_rc(e.src)
        dr, drow, dcol = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            edge_sides.append(("right", "left"))
            continue
        if e.src == e.dst:
            edge_sides.append(("right", "top"))
            continue
        ss, ds = _pick_sides(sr, dr, kind, srow, scol, drow, dcol, occupied_cells)
        # Only switch same-column multi-row edges to side bypass when an intermediate cell is ACTUALLY occupied
        if scol == dcol and abs(drow - srow) > 1 and kind != "structure":
            has_mid_blocker = any(
                (rm, scol) in occupied_cells
                for rm in range(min(srow, drow) + 1, max(srow, drow))
            )
            if has_mid_blocker:
                side = "right" if scol >= max((n.col for n in placed_nodes), default=0) else "left"
                ss, ds = side, side
        # Only redirect vertical top entry to a horizontal side if ALL 3 header alignments block dr.cx (narrow 1-col group)
        if ds == "top" and e.dst in node_by_id:
            dst_grp = node_by_id[e.dst].spec.group
            src_grp = node_by_id[e.src].spec.group if e.src in node_by_id else None
            if dst_grp and dst_grp != src_grp and dst_grp in group_by_id:
                dg = group_by_id[dst_grp]
                drop_seg = ((dr.cx, dg.rect.y - 2.0), (dr.cx, dr.y))
                has_clear_hdr = any(
                    not _seg_intersects_rect(drop_seg[0], drop_seg[1], hrect)
                    for _, hrect in group_hdr_cands[dst_grp]
                )
                if not has_clear_hdr:
                    if dg.motif == "workflow_stage" and sr.cx >= dr.cx - 4.0:
                        ds = "right"
                    else:
                        ds = "left" if sr.cx <= dr.cx else "right"
        edge_sides.append((ss, ds))

        # Sort key along the face axis with secondary perpendicular tie-breaker so nested corners don't cross
        s_sort = (dr.cx, dr.cy) if ss in ("top", "bottom") else (dr.cy, dr.cx)
        d_sort = (sr.cx, sr.cy) if ds in ("top", "bottom") else (sr.cy, sr.cx)
        port_buckets.setdefault((e.src, ss), []).append((s_sort, idx, "src"))
        port_buckets.setdefault((e.dst, ds), []).append((d_sort, idx, "dst"))

    # Assign fraction along each face for every (edge_idx, end)
    port_frac: dict[tuple[int, str], float] = {}
    for (nid_b, _side), items in port_buckets.items():
        items.sort(key=lambda t: (t[0], t[1]))
        k = len(items)
        is_diam_b = (_shape_of(nid_b) == "diamond")
        for pos_i, (_, eidx, end_kind) in enumerate(items):
            if k == 1:
                frac = 0.5
            elif is_diam_b:
                frac = 0.36 + 0.28 * (pos_i / (k - 1))
            elif k >= 3 and _shape_of(nid_b) == "rect":
                frac = 0.15 + 0.70 * (pos_i / (k - 1))
            else:
                frac = 0.24 + 0.52 * (pos_i / (k - 1))
            port_frac[(eidx, end_kind)] = frac

    # Straighten opposing adjacent edges when one side has a single port so arrows stay laser-straight.
    # For pointed/curved shapes (diamond, ellipse), NEVER shift a single-port vertex off 0.5; instead align
    # the opposite flat box port to the vertex center whenever it stays >= 14 pt clear of sibling ports (P23).

    def _can_shift_sibling_port(eid: str, side: str, edge_idx: int, end_kind: str, new_f: float, span: float) -> bool:
        if not (0.18 <= new_f <= 0.82):
            return False
        for _, other_i, other_k in port_buckets.get((eid, side), []):
            if other_i == edge_idx and other_k == end_kind:
                continue
            other_f = port_frac.get((other_i, other_k), 0.5)
            if abs(new_f - other_f) * span < 14.0:
                return False
        return True

    for idx, e in enumerate(ledger.edges):
        sr, srow, scol = get_rect_and_rc(e.src)
        dr, drow, dcol = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            continue
        ss, ds = edge_sides[idx]
        s_sh, d_sh = _shape_of(e.src), _shape_of(e.dst)
        s_cnt = len(port_buckets.get((e.src, ss), []))
        d_cnt = len(port_buckets.get((e.dst, ds), []))
        if ss in ("right", "left") and ds in ("right", "left") and ss != ds and srow == drow:
            if s_cnt > 1 and d_cnt == 1 and dr.h > 1.0:
                if d_sh in ("diamond", "ellipse"):
                    f_src = (dr.cy - sr.y) / max(1.0, sr.h)
                    if s_sh not in ("diamond", "ellipse") and _can_shift_sibling_port(e.src, ss, idx, "src", f_src, sr.h):
                        port_frac[(idx, "src")] = f_src
                else:
                    sy = _anchor_on_side(sr, ss, port_frac[(idx, "src")], s_sh)[1]
                    f = (sy - dr.y) / dr.h
                    if 0.18 <= f <= 0.82:
                        port_frac[(idx, "dst")] = f
            elif d_cnt > 1 and s_cnt == 1 and sr.h > 1.0:
                if s_sh in ("diamond", "ellipse"):
                    f_dst = (sr.cy - dr.y) / max(1.0, dr.h)
                    if d_sh not in ("diamond", "ellipse") and _can_shift_sibling_port(e.dst, ds, idx, "dst", f_dst, dr.h):
                        port_frac[(idx, "dst")] = f_dst
                else:
                    dy = _anchor_on_side(dr, ds, port_frac[(idx, "dst")], d_sh)[1]
                    f = (dy - sr.y) / sr.h
                    if 0.18 <= f <= 0.82:
                        port_frac[(idx, "src")] = f
        elif ss in ("bottom", "top") and ds in ("bottom", "top") and ss != ds and scol == dcol:
            if s_cnt > 1 and d_cnt == 1 and dr.w > 1.0:
                if d_sh in ("diamond", "ellipse"):
                    f_src = (dr.cx - sr.x) / max(1.0, sr.w)
                    if s_sh not in ("diamond", "ellipse") and _can_shift_sibling_port(e.src, ss, idx, "src", f_src, sr.w):
                        port_frac[(idx, "src")] = f_src
                else:
                    sx = _anchor_on_side(sr, ss, port_frac[(idx, "src")], s_sh)[0]
                    f = (sx - dr.x) / dr.w
                    if 0.18 <= f <= 0.82:
                        port_frac[(idx, "dst")] = f
                    elif s_sh not in ("diamond", "ellipse") and sr.w > 1.0:
                        f_cl = max(0.20, min(0.80, f))
                        f_src = ((dr.x + f_cl * dr.w) - sr.x) / sr.w
                        if _can_shift_sibling_port(e.src, ss, idx, "src", f_src, sr.w):
                            port_frac[(idx, "src")] = f_src
                            port_frac[(idx, "dst")] = f_cl
            elif d_cnt > 1 and s_cnt == 1 and sr.w > 1.0:
                if s_sh in ("diamond", "ellipse"):
                    f_dst = (sr.cx - dr.x) / max(1.0, dr.w)
                    if d_sh not in ("diamond", "ellipse") and _can_shift_sibling_port(e.dst, ds, idx, "dst", f_dst, dr.w):
                        port_frac[(idx, "dst")] = f_dst
                else:
                    dx = _anchor_on_side(dr, ds, port_frac[(idx, "dst")], d_sh)[0]
                    f = (dx - sr.x) / sr.w
                    if 0.18 <= f <= 0.82:
                        port_frac[(idx, "src")] = f
                    elif d_sh not in ("diamond", "ellipse") and dr.w > 1.0:
                        f_cl = max(0.20, min(0.80, f))
                        f_dst = ((sr.x + f_cl * sr.w) - dr.x) / dr.w
                        if _can_shift_sibling_port(e.dst, ds, idx, "dst", f_dst, dr.w):
                            port_frac[(idx, "dst")] = f_dst
                            port_frac[(idx, "src")] = f_cl

    # Global bounding box of all nodes AND groups so outer bypass corridors clear group borders (P4)
    min_nx = min([n.rect.x for n in placed_nodes] + [g.rect.x for g in placed_groups], default=margin_x)
    max_nx = max([n.rect.x2 for n in placed_nodes] + [g.rect.x2 for g in placed_groups], default=canvas_w - margin_x)
    min_ny = min([n.rect.y for n in placed_nodes] + [g.rect.y for g in placed_groups], default=20.0)
    max_ny = max([n.rect.y2 for n in placed_nodes] + [g.rect.y2 for g in placed_groups], default=120.0)

    # Group perimeter segments so no edge runs collinearly on top of a group border (P4)
    group_border_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for g in placed_groups:
        gr = g.rect
        group_border_segments.extend([
            ((gr.x, gr.y), (gr.x2, gr.y)),
            ((gr.x, gr.y2), (gr.x2, gr.y2)),
            ((gr.x, gr.y), (gr.x, gr.y2)),
            ((gr.x2, gr.y), (gr.x2, gr.y2)),
        ])

    # Pre-compute open horizontal and vertical gutter coordinates between rows/cols
    row_ranges: dict[int, tuple[float, float]] = {}
    col_ranges: dict[int, tuple[float, float]] = {}
    for n in placed_nodes:
        ry1, ry2 = row_ranges.get(n.row, (n.rect.y, n.rect.y2))
        row_ranges[n.row] = (min(ry1, n.rect.y), max(ry2, n.rect.y2))
        cx1, cx2 = col_ranges.get(n.col, (n.rect.x, n.rect.x2))
        col_ranges[n.col] = (min(cx1, n.rect.x), max(cx2, n.rect.x2))

    y_corridors: list[float] = [min_ny - 14.0, max_ny + 14.0]
    sorted_rows = sorted(row_ranges)
    for i in range(len(sorted_rows) - 1):
        y_mid = 0.5 * (row_ranges[sorted_rows[i]][1] + row_ranges[sorted_rows[i + 1]][0])
        y_corridors.append(y_mid)

    x_corridors: list[float] = [min_nx - 16.0, max_nx + 16.0]
    sorted_cols = sorted(col_ranges)
    for i in range(len(sorted_cols) - 1):
        x_mid = 0.5 * (col_ranges[sorted_cols[i]][1] + col_ranges[sorted_cols[i + 1]][0])
        x_corridors.append(x_mid)

    # Add dual parallel outer bypass corridors around every group bounding box so multiple edges
    # bypassing the same side take separate parallel rails with zero collinear wire overlap
    for g in placed_groups:
        x_corridors.extend([g.rect.x - 10.0, g.rect.x - 22.0, g.rect.x2 + 10.0, g.rect.x2 + 22.0])
        y_corridors.extend([g.rect.y - 10.0, g.rect.y - 22.0, g.rect.y2 + 10.0, g.rect.y2 + 22.0])

    node_group_map = {n.spec.id: (n.spec.group or "") for n in placed_nodes}
    node_spec_by_id = {n.spec.id: n.spec for n in placed_nodes}
    group_parent_map = {g.spec.id: (g.spec.parent or "") for g in placed_groups}

    def _group_ancestors(gid: str) -> set[str]:
        anc: set[str] = set()
        cur = gid
        while cur and cur not in anc:
            anc.add(cur)
            cur = group_parent_map.get(cur, "")
        return anc

    routed_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    group_hdr_avail: dict[str, set[str]] = {g.spec.id: {"start", "end", "middle"} for g in placed_groups}
    placed_edges_by_idx: dict[int, PlacedEdge] = {}

    # Route shorter-span edges first so direct inner links claim clean rails and long jumps detour cleanly
    def _edge_span_key(item: tuple[int, EdgeSpec]) -> tuple[int, int]:
        i_e, ee = item
        sr_k, r1_k, c1_k = get_rect_and_rc(ee.src)
        dr_k, r2_k, c2_k = get_rect_and_rc(ee.dst)
        if sr_k is None or dr_k is None:
            return (999, i_e)
        return (abs(r2_k - r1_k) + abs(c2_k - c1_k), i_e)

    for idx, e in sorted(enumerate(ledger.edges), key=_edge_span_key):
        sr, _, _ = get_rect_and_rc(e.src)
        dr, _, _ = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            continue
        ss, ds = edge_sides[idx]
        s_sh = _shape_of(e.src)
        d_sh = _shape_of(e.dst)
        if e.src == e.dst:
            p_start = _anchor_on_side(sr, "right", 0.35, s_sh)
            p_end = _anchor_on_side(sr, "top", 0.65, s_sh)
            chosen = [
                p_start,
                (sr.x2 + 16.0, p_start[1]),
                (sr.x2 + 16.0, sr.y - 14.0),
                (p_end[0], sr.y - 14.0),
                p_end,
            ]
            for seg in zip(chosen[:-1], chosen[1:]):
                routed_segments.append(seg)
            estyle = EDGE_STYLES.get(e.op, EDGE_STYLES["->"])
            dash = estyle["dash"]
            if e.basis == "hedged" and not dash:
                dash = "4,3"
            lbl_text = _format_edge_label(e, src_node=node_spec_by_id.get(e.src))
            placed_edges_by_idx[idx] = PlacedEdge(
                spec=e,
                points=chosen,
                src_side="right",
                dst_side="top",
                label_text=lbl_text,
                label_lines=[],
                label_rect=None,
                label_font_size=edge_font,
                stroke=estyle["stroke"],
                stroke_width=float(estyle["width"]),
                dash=dash,
            )
            continue
        p_start = _anchor_on_side(sr, ss, port_frac.get((idx, "src"), 0.5), s_sh)
        p_end = _anchor_on_side(dr, ds, port_frac.get((idx, "dst"), 0.5), d_sh)

        # Groups NOT owning either endpoint — penalize traversing their interior when an outer corridor exists
        own_groups = _group_ancestors(node_group_map.get(e.src, "")) | _group_ancestors(node_group_map.get(e.dst, "")) | {e.src, e.dst}
        unrelated_group_rects = [g.rect for g in placed_groups if g.spec.id not in own_groups]

        # Obstacles: all other nodes inflated slightly
        obs_rects = [
            n.rect.inflated(2.5)
            for n in placed_nodes
            if n.spec.id != e.src and n.spec.id != e.dst
        ]

        # Give every orthogonal edge a generous destination lead-in (>= 15 pt, 22 pt on same-side U-brackets)
        # so 90-degree bends NEVER crowd or collide with arrowheads (P2, P8).
        if ss == ds:
            stub_src = 22.0
            stub_dst = 22.0
        else:
            stub_src = 10.0
            stub_dst = 15.0
            # Favor the arrowhead lead-in segment (>= 12.2 pt) on directed edges in tight 19-28 pt gaps so LY10 passes
            is_bidir = (e.op == "<->")
            def _fit_opposing_stubs(gap_d: float) -> tuple[float, float]:
                if gap_d >= 28.0:
                    return 10.0, 15.0
                if (not is_bidir) and gap_d >= 19.0:
                    sd = min(15.0, max(12.2, gap_d - 8.5))
                    ss_f = max(5.5, gap_d - sd - 2.0)
                    return ss_f, sd
                s_sym = max(6.0, gap_d * 0.42)
                return s_sym, s_sym

            if ss == "right" and ds == "left" and dr.x > sr.x2:
                stub_src, stub_dst = _fit_opposing_stubs(dr.x - sr.x2)
            elif ss == "left" and ds == "right" and sr.x > dr.x2:
                stub_src, stub_dst = _fit_opposing_stubs(sr.x - dr.x2)
            elif ss == "bottom" and ds == "top" and dr.y > sr.y2:
                stub_src, stub_dst = _fit_opposing_stubs(dr.y - sr.y2)
            elif ss == "top" and ds == "bottom" and sr.y > dr.y2:
                stub_src, stub_dst = _fit_opposing_stubs(sr.y - dr.y2)
        s1 = _stub_point(p_start, ss, stub_src)
        e1 = _stub_point(p_end, ds, stub_dst)

        candidates: list[list[tuple[float, float]]] = []

        # Candidate 1: Straight line (if faces oppose and aligned)
        if (ss == "right" and ds == "left" and p_start[0] < p_end[0] and abs(p_start[1] - p_end[1]) < 1.5) or (
            ss == "left" and ds == "right" and p_start[0] > p_end[0] and abs(p_start[1] - p_end[1]) < 1.5
        ) or (
            ss == "bottom" and ds == "top" and p_start[1] < p_end[1] and abs(p_start[0] - p_end[0]) < 1.5
        ) or (
            ss == "top" and ds == "bottom" and p_start[1] > p_end[1] and abs(p_start[0] - p_end[0]) < 1.5
        ):
            candidates.append([p_start, p_end])

        # Candidate 2: Orthogonal Z-paths through midpoints, arrowhead-preserving e1[0], and shifted offsets
        if ss in ("right", "left") and ds in ("right", "left"):
            if ss != ds:
                if min(p_start[0], p_end[0]) + 4.5 <= e1[0] <= max(p_start[0], p_end[0]) - 4.5 and abs(e1[0] - p_start[0]) >= 5.0:
                    candidates.append([p_start, (e1[0], p_start[1]), e1, p_end])
                xm = 0.5 * (s1[0] + e1[0])
                lo_x, hi_x = min(s1[0], e1[0]) + 4.0, max(s1[0], e1[0]) - 4.0
                for off in (0.0, -6.0, 6.0, -12.0, 12.0, -20.0, 20.0):
                    x_c = xm + off
                    if off == 0.0 or (lo_x <= x_c <= hi_x):
                        candidates.append([p_start, s1, (x_c, s1[1]), (x_c, e1[1]), e1, p_end])
            # Vertical U-bracket / bypass corridors: try direct inter-column lane first (without s1/e1 hairpin!), then outer group bypass (P2, P4)
            inner_x = max(s1[0], e1[0]) if ss == "right" else min(s1[0], e1[0])
            inner_cands_x = [inner_x + off_in for off_in in (0.0, 3.0, 4.0, -3.0, -4.0)]
            if ss == ds:
                # Also try 14.5-18.0 pt U-bracket lanes: honors P2 (>= 14 pt standoff) while clearing neighbor nodes in 22 pt gutters!
                ref_x = max(sr.x2, dr.x2) if ss == "right" else min(sr.x, dr.x)
                for d_u in (14.5, 16.0, 18.0):
                    inner_cands_x.append(ref_x + d_u if ss == "right" else ref_x - d_u)
            for xc_in in inner_cands_x:
                if (ss == "right" and xc_in >= sr.x2 + 6.0 and xc_in >= dr.x2 + 6.0) or (
                    ss == "left" and xc_in <= sr.x - 6.0 and xc_in <= dr.x - 6.0
                ):
                    candidates.append([p_start, (xc_in, p_start[1]), (xc_in, p_end[1]), p_end])
            base_x = max(s1[0], e1[0]) + 4.0 if ss == "right" else min(s1[0], e1[0]) - 4.0
            for g in placed_groups:
                if ss == "right" and (g.rect.contains(sr) or g.rect.contains(dr)):
                    base_x = max(base_x, g.rect.x2 + 16.0)
                elif ss == "left" and (g.rect.contains(sr) or g.rect.contains(dr)):
                    base_x = min(base_x, g.rect.x - 16.0)
            for off in (0.0, 6.0, 12.0, 18.0, 24.0):
                xc = base_x + (off if ss == "right" else -off)
                candidates.append([p_start, s1, (xc, s1[1]), (xc, e1[1]), e1, p_end])
            for xc in x_corridors:
                for off in (0.0, -6.0, 6.0):
                    candidates.append([p_start, s1, (xc + off, s1[1]), (xc + off, e1[1]), e1, p_end])
            # Horizontal corridor hop (e.g. skipping an intermediate node in the same row)
            for yc in y_corridors:
                for off in (0.0, -6.0, 6.0):
                    candidates.append([p_start, s1, (s1[0], yc + off), (e1[0], yc + off), e1, p_end])

        elif ss in ("bottom", "top") and ds in ("bottom", "top"):
            if ss != ds:
                ym = 0.5 * (s1[1] + e1[1])
                for off in (0.0, -6.0, 6.0, -12.0, 12.0):
                    candidates.append([p_start, s1, (s1[0], ym + off), (e1[0], ym + off), e1, p_end])
            for yc in y_corridors:
                for off in (0.0, -6.0, 6.0):
                    candidates.append([p_start, s1, (s1[0], yc + off), (e1[0], yc + off), e1, p_end])
            for xc in x_corridors:
                for off in (0.0, -6.0, 6.0):
                    candidates.append([p_start, s1, (xc + off, s1[1]), (xc + off, e1[1]), e1, p_end])
        else:
            # Mixed perpendicular faces: L-path, corridor, and clean workflow row-wrap variants (P5)
            candidates.append([p_start, s1, (e1[0], s1[1]), e1, p_end])
            candidates.append([p_start, s1, (s1[0], e1[1]), e1, p_end])
            for yc in y_corridors:
                candidates.append([p_start, s1, (s1[0], yc), (e1[0], yc), e1, p_end])
                if ds == "left":
                    for shift in (16.0, 23.0):
                        lx = min(min_nx - shift, e1[0] - 8.0)
                        candidates.append([p_start, s1, (s1[0], yc), (lx, yc), (lx, e1[1]), e1, p_end])
                elif ds == "right":
                    for shift in (16.0, 23.0):
                        rx = max(max_nx + shift, e1[0] + 8.0)
                        candidates.append([p_start, s1, (s1[0], yc), (rx, yc), (rx, e1[1]), e1, p_end])
            for xc in x_corridors:
                candidates.append([p_start, s1, (xc, s1[1]), (xc, e1[1]), e1, p_end])

        # Guaranteed outer-lane fallback channels (clear of all nodes AND groups)
        for k_lane in range(4):
            shift = 16.0 + k_lane * 7.0
            candidates.append([p_start, s1, (min_nx - shift, s1[1]), (min_nx - shift, e1[1]), e1, p_end])
            candidates.append([p_start, s1, (max_nx + shift, s1[1]), (max_nx + shift, e1[1]), e1, p_end])
            candidates.append([p_start, s1, (s1[0], min_ny - shift), (e1[0], min_ny - shift), e1, p_end])
            candidates.append([p_start, s1, (s1[0], max_ny + shift), (e1[0], max_ny + shift), e1, p_end])
            candidates.append([p_start, s1, (max_nx + shift, s1[1]), (max_nx + shift, max_ny + shift), (e1[0], max_ny + shift), e1, p_end])
            candidates.append([p_start, s1, (min_nx - shift, s1[1]), (min_nx - shift, max_ny + shift), (e1[0], max_ny + shift), e1, p_end])

        # Also offer clean elbow candidates entering directly into p_end along valid approach side (prevents 180-deg folded stubs!)
        for xc in x_corridors:
            for off in (0.0, -6.0, 6.0):
                x_try = xc + off
                if ds == "left" and x_try <= p_end[0] - 11.5:
                    candidates.append([p_start, s1, (x_try, s1[1]), (x_try, p_end[1]), p_end])
                elif ds == "right" and x_try >= p_end[0] + 11.5:
                    candidates.append([p_start, s1, (x_try, s1[1]), (x_try, p_end[1]), p_end])
        for yc in y_corridors:
            for off in (0.0, -6.0, 6.0):
                y_try = yc + off
                if ds == "top" and y_try <= p_end[1] - 11.5:
                    candidates.append([p_start, s1, (s1[0], y_try), (p_end[0], y_try), p_end])
                elif ds == "bottom" and y_try >= p_end[1] + 11.5:
                    candidates.append([p_start, s1, (s1[0], y_try), (p_end[0], y_try), p_end])

        def _has_hairpin_fold(pts_chk: list[tuple[float, float]]) -> bool:
            """Return True if any consecutive segments reverse 180 degrees along the same line (folded stub)."""
            for k in range(len(pts_chk) - 2):
                x0, y0 = pts_chk[k]
                x1, y1 = pts_chk[k + 1]
                x2, y2 = pts_chk[k + 2]
                dx1, dy1 = x1 - x0, y1 - y0
                dx2, dy2 = x2 - x1, y2 - y1
                # Opposite direction along horizontal or vertical axis
                if abs(dy1) < 1e-3 and abs(dy2) < 1e-3 and (dx1 * dx2) < -1e-4:
                    return True
                if abs(dx1) < 1e-3 and abs(dx2) < 1e-3 and (dy1 * dy2) < -1e-4:
                    return True
            return False

        def _score_cand(raw_cand: list[tuple[float, float]]) -> tuple[float, list[tuple[float, float]]]:
            pts = _clean_polyline(raw_cand)
            if len(pts) < 2:
                return float("inf"), pts
            hairpin = 1 if _has_hairpin_fold(pts) else 0
            # Also reject short final lead-in (< 11.5 pt) on bent edges so arrowheads never crowd elbows (P8)
            short_lead = 0
            if len(pts) >= 3:
                end_len = math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
                if end_len < 11.5:
                    short_lead = 1
            segs = list(zip(pts[:-1], pts[1:]))
            obs_hits = 0
            for a, b in segs:
                for orect in obs_rects:
                    if _seg_intersects_rect(a, b, orect):
                        obs_hits += 1
                if _seg_intersects_shape_interior(a, b, sr, s_sh, 1.5):
                    obs_hits += 1
                if _seg_intersects_shape_interior(a, b, dr, d_sh, 1.5):
                    obs_hits += 1
            crossings = 0
            mid_cross_pen = 0.0
            collinear = 0
            border_overlap = 0
            header_hits = 0
            for a, b in segs:
                for ra, rb in routed_segments:
                    if _segs_properly_cross(a, b, ra, rb):
                        crossings += 1
                        # Gentle tie-breaker (< bend cost): keep unavoidable crossings off dead-center of long spans so labels fit cleanly
                        r_len = math.hypot(rb[0] - ra[0], rb[1] - ra[1])
                        if r_len >= 45.0:
                            if abs(ra[1] - rb[1]) < 1e-3 and abs(a[0] - b[0]) < 1e-3:
                                frac = abs(a[0] - ra[0]) / r_len
                                mid_cross_pen += max(0.0, 0.5 - abs(frac - 0.5)) * 12.0
                            elif abs(ra[0] - rb[0]) < 1e-3 and abs(a[1] - b[1]) < 1e-3:
                                frac = abs(a[1] - ra[1]) / r_len
                                mid_cross_pen += max(0.0, 0.5 - abs(frac - 0.5)) * 12.0
                    elif _segs_collinear_overlap(a, b, ra, rb):
                        collinear += 1
                for ga, gb in group_border_segments:
                    if _segs_collinear_overlap(a, b, ga, gb, tol=6.0):
                        border_overlap += 1
            for g in placed_groups:
                avail = group_hdr_avail.get(g.spec.id) or {"start", "end", "middle"}
                cands_g = [rect_h for al, rect_h in group_hdr_cands[g.spec.id] if al in avail]
                if not cands_g:
                    cands_g = [rect_h for _, rect_h in group_hdr_cands[g.spec.id]]
                # Only penalize if EVERY surviving header alignment for this group would be crossed (P5/D45)
                if all(any(_seg_intersects_rect(a, b, rect_h) for a, b in segs) for rect_h in cands_g):
                    header_hits += 1
            unrelated_grp_hits = sum(
                1 for gr in unrelated_group_rects if any(_seg_intersects_rect(a, b, gr) for a, b in segs)
            )
            bends = max(0, len(pts) - 2)
            length = _polyline_length(pts)
            return (
                hairpin * 30000.0
                + obs_hits * 10000.0
                + header_hits * 4000.0
                + collinear * 2800.0
                + short_lead * 2500.0
                + unrelated_grp_hits * 1600.0
                + border_overlap * 700.0
                + crossings * 260.0
                + mid_cross_pen
                + bends * 14.0
                + length * 0.08
            ), pts

        best_pts: Optional[list[tuple[float, float]]] = None
        best_cost = float("inf")
        for raw_cand in candidates:
            cost, pts = _score_cand(raw_cand)
            if cost < best_cost - 1e-5:
                best_cost = cost
                best_pts = pts

        # Only expand 2-corridor wrap search when basic/outer candidates still intersect an obstacle
        if best_cost >= 10000.0:
            for xc in x_corridors:
                for yc in y_corridors:
                    for raw_cand in (
                        [p_start, s1, (xc, s1[1]), (xc, yc), (e1[0], yc), e1, p_end],
                        [p_start, s1, (s1[0], yc), (xc, yc), (xc, e1[1]), e1, p_end],
                    ):
                        cost, pts = _score_cand(raw_cand)
                        if cost < best_cost - 1e-5:
                            best_cost = cost
                            best_pts = pts

        chosen = best_pts or [p_start, p_end]
        chosen_segs = list(zip(chosen[:-1], chosen[1:]))
        for seg in chosen_segs:
            routed_segments.append(seg)
        # Narrow surviving unobstructed header alignments for each group so _align_group_headers achieves 0 hits
        for g in placed_groups:
            gid_cur = g.spec.id
            surv = {
                al for al, rect_h in group_hdr_cands[gid_cur]
                if al in group_hdr_avail[gid_cur]
                and not any(_seg_intersects_rect(a, b, rect_h) for a, b in chosen_segs)
            }
            if surv:
                group_hdr_avail[gid_cur] = surv

        # Style & label text
        estyle = EDGE_STYLES.get(e.op, EDGE_STYLES["->"])
        dash = estyle["dash"]
        if e.basis == "hedged" and not dash:
            dash = "4,3"

        lbl_text = _format_edge_label(e, src_node=node_spec_by_id.get(e.src))
        placed_edges_by_idx[idx] = PlacedEdge(
            spec=e,
            points=chosen,
            src_side=ss,
            dst_side=ds,
            label_text=lbl_text,
            label_lines=[],
            label_rect=None,
            label_font_size=edge_font,
            stroke=estyle["stroke"],
            stroke_width=float(estyle["width"]),
            dash=dash,
        )

    placed_edges = [placed_edges_by_idx[i] for i in sorted(placed_edges_by_idx)]
    _align_group_headers(placed_groups, placed_edges)
    _place_edge_labels(placed_edges, placed_nodes, placed_groups)
    return placed_edges


def _align_group_headers(placed_groups: list[PlacedGroup], placed_edges: list[PlacedEdge]) -> None:
    """Choose start/end/middle alignment for each group header with generous +-7pt lateral clearance from arrows (P5)."""
    all_segs = [seg for pe in placed_edges for seg in zip(pe.points[:-1], pe.points[1:])]
    for g in placed_groups:
        hr = g.header_rect
        extra_b = 18.0 if (g.motif == "workflow_stage" and not has_explicit_stage_prefix(g.spec.label)) else 0.0
        tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0) + extra_b
        w_buf = min(hr.w - 4.0, tw + 18.0)
        cands = [
            ("start", Rect(hr.x + 2.0, hr.y, w_buf, hr.h)),
            ("end", Rect(max(hr.x + 2.0, hr.x2 - w_buf - 2.0), hr.y, w_buf, hr.h)),
            ("middle", Rect(max(hr.x + 2.0, hr.cx - w_buf * 0.5), hr.y, w_buf, hr.h)),
        ]
        best_align = "start"
        best_hits = 10**9
        for align, rect in cands:
            hits = sum(1 for a, b in all_segs if _seg_intersects_rect(a, b, rect))
            if hits < best_hits:
                best_hits = hits
                best_align = align
            if hits == 0:
                break
        g.header_align = best_align


_PERT_POS_PREFIXES = (
    "promot", "increas", "enhanc", "elevat", "activat", "aggravat",
    "accelerat", "induc", "stimulat", "upregulat", "rais", "driv", "boost",
)
_PERT_NEG_PREFIXES = (
    "reduc", "decreas", "inhibit", "abolish", "suppress", "lower",
    "downregulat", "impair", "attenuat", "block", "repress", "diminish", "silenc",
)


_LOSS_PERT_LABEL_RE = re.compile(
    r"(?:\b(?:deplet\w*|knockout|knock-?out|knockdown|knock-?down|dko|ko|deletion|deleted|"
    r"inhibit(?:or|ion)|antagonist|deficien\w*|silenc\w*|ablat\w*|blockade|loss\s+of|"
    r"sh[a-z][a-z0-9]+|si[a-z][a-z0-9]+)\b|敲除|敲低|缺失|抑制剂|阻断剂|失活)",
    re.IGNORECASE,
)


def _format_edge_label(e: EdgeSpec, src_node: Optional[Any] = None) -> str:
    if e.show == "none":
        return ""
    if e.label:
        return e.label.strip()
    base = e.verb.strip()
    # For loss-of-function perturbation edges on a WILD-TYPE source node, never print an inverted positive verb
    # directly on `-|` or negative verb on `->`. If the source node itself IS a KO/depletion/inhibitor node,
    # keep its real verbatim verb instead of overwriting with repetitive "promotes (LOF)" / "inhibits (LOF)".
    ns = getattr(src_node, "spec", src_node)
    src_is_loss = bool(ns is not None and _LOSS_PERT_LABEL_RE.search(f"{getattr(ns, 'label', '')} {getattr(ns, 'aka', '')}"))
    if e.basis == "perturbation" and base and e.op in ("-|", "->") and not src_is_loss:
        first_w = re.sub(r"[^a-z]", "", base.lower().split()[0]) if base.split() else ""
        if e.op == "-|" and any(first_w.startswith(p) for p in _PERT_POS_PREFIXES):
            base = "inhibits (LOF)"
        elif e.op == "->" and any(first_w.startswith(p) for p in _PERT_NEG_PREFIXES):
            base = "promotes (LOF)"
    if e.show == "cond" and e.cond:
        return f"{base} ({e.cond})".strip() if base else e.cond.strip()
    return base


def _rect_to_seg_dist_and_anchor(
    r: Rect,
    a: tuple[float, float],
    b: tuple[float, float],
) -> tuple[float, tuple[float, float]]:
    """Return (min_distance_pt, nearest_point_on_segment) from rectangle `r` to segment `(a, b)`."""
    if _seg_intersects_rect(a, b, r):
        if abs(a[1] - b[1]) <= 1e-4:
            xlo, xhi = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
            ax = min(max(r.cx, xlo), xhi)
            return 0.0, (ax, a[1])
        if abs(a[0] - b[0]) <= 1e-4:
            ylo, yhi = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
            ay = min(max(r.cy, ylo), yhi)
            return 0.0, (a[0], ay)
        return 0.0, ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)

    if abs(a[1] - b[1]) <= 1e-4:
        y = a[1]
        xlo, xhi = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
        dy = max(0.0, r.y - y, y - r.y2)
        dx = max(0.0, r.x - xhi, xlo - r.x2)
        if dx == 0.0:
            ax = min(max(r.cx, xlo), xhi)
        elif xhi < r.x:
            ax = xhi
        else:
            ax = xlo
        return math.hypot(dx, dy), (ax, y)

    if abs(a[0] - b[0]) <= 1e-4:
        x = a[0]
        ylo, yhi = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
        dx = max(0.0, r.x - x, x - r.x2)
        dy = max(0.0, r.y - yhi, ylo - r.y2)
        if dy == 0.0:
            ay = min(max(r.cy, ylo), yhi)
        elif yhi < r.y:
            ay = yhi
        else:
            ay = ylo
        return math.hypot(dx, dy), (x, ay)

    # Generic fallback for non-orthogonal segments
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    t = 0.0 if l2 < 1e-9 else max(0.0, min(1.0, ((r.cx - a[0]) * vx + (r.cy - a[1]) * vy) / l2))
    px, py = a[0] + t * vx, a[1] + t * vy
    dx = max(0.0, r.x - px, px - r.x2)
    dy = max(0.0, r.y - py, py - r.y2)
    return math.hypot(dx, dy), (px, py)


def _rect_to_polyline_min_dist(
    r: Rect,
    segs: list[tuple[tuple[float, float], tuple[float, float]]],
) -> tuple[float, Optional[tuple[float, float]]]:
    best_d = float("inf")
    best_pt: Optional[tuple[float, float]] = None
    for a, b in segs:
        d, pt = _rect_to_seg_dist_and_anchor(r, a, b)
        if d < best_d:
            best_d = d
            best_pt = pt
            if best_d <= 0.0:
                break
    return best_d, best_pt


def _place_edge_labels(
    placed_edges: list[PlacedEdge],
    placed_nodes: list[PlacedNode],
    placed_groups: list[PlacedGroup],
) -> None:
    """Place each edge label tightly on/beside an isolated segment of its own wire (P9/P12/P13/P14)."""
    raw_node_rects: list[Rect] = [n.rect for n in placed_nodes]
    pad_node_rects: list[Rect] = [n.rect.inflated(3.5) for n in placed_nodes]
    header_blockers: list[Rect] = [g.header_rect.inflated(2.0) for g in placed_groups]
    head_blockers: list[Rect] = []
    for pe in placed_edges:
        if len(pe.points) >= 2:
            px, py = pe.points[-2]
            ex, ey = pe.points[-1]
            perp_r = 5.4 if pe.spec.op == "-|" else 4.6
            if abs(ex - px) >= abs(ey - py):
                if ex >= px:
                    head_blockers.append(Rect(ex - 8.5, ey - perp_r, 10.0, 2.0 * perp_r))
                else:
                    head_blockers.append(Rect(ex - 1.5, ey - perp_r, 10.0, 2.0 * perp_r))
            else:
                if ey >= py:
                    head_blockers.append(Rect(ex - perp_r, ey - 8.5, 2.0 * perp_r, 10.0))
                else:
                    head_blockers.append(Rect(ex - perp_r, ey - 1.5, 2.0 * perp_r, 10.0))
            if pe.spec.op in ("<->", "--"):
                sx0, sy0 = pe.points[0]
                head_blockers.append(Rect(sx0 - 6.0, sy0 - 6.0, 12.0, 12.0))

    placed_label_rects: list[Rect] = []
    edge_seg_lists = [list(zip(pe.points[:-1], pe.points[1:])) for pe in placed_edges]
    group_border_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    motif_band_rects: list[Rect] = []
    grp_node_cys: dict[str, list[float]] = {}
    for pn in placed_nodes:
        if pn.spec.group:
            grp_node_cys.setdefault(pn.spec.group, []).append(pn.rect.cy)
    for g in placed_groups:
        gr = g.rect
        group_border_segs.extend([
            ((gr.x, gr.y), (gr.x2, gr.y)),
            ((gr.x, gr.y2), (gr.x2, gr.y2)),
            ((gr.x, gr.y), (gr.x, gr.y2)),
            ((gr.x2, gr.y), (gr.x2, gr.y2)),
        ])
        g_motif = getattr(g, "motif", "")
        if g_motif == "membrane":
            cys = grp_node_cys.get(g.spec.id)
            y_mid = (sum(cys) / len(cys)) if cys else (gr.y + g.header_rect.h + (gr.h - g.header_rect.h) * 0.52)
            min_mid = gr.y + g.header_rect.h + 9.5
            max_mid = gr.y2 - 9.5
            if min_mid < max_mid:
                y_mid = max(min_mid, min(max_mid, y_mid))
            # Exact hydrophilic head-bead band [y_mid - 9.2, y_mid + 9.2] so edge labels float cleanly above/below the bilayer
            motif_band_rects.append(Rect(gr.x + 2.0, y_mid - 9.2, max(4.0, gr.w - 4.0), 18.4))
        elif g_motif == "catalyst":
            # Keep edge labels clear of the 2-row metallic atomic-lattice substrate band along the bottom
            motif_band_rects.append(Rect(gr.x + 2.0, gr.y2 - 12.2, max(4.0, gr.w - 4.0), 12.2))

    for pe_idx, pe in enumerate(placed_edges):
        if not pe.label_text:
            continue

        # Never split single words mid-word (e.g. "crosslin/king", "ubiquitin/ates") when generating wrap widths
        words = _split_wrappable_tokens(pe.label_text)
        min_word_w = max((measure_text_pt(w, pe.label_font_size) for w in words), default=20.0)
        word_floor = min(32.0 if _has_cjk(pe.label_text) else 98.0, min_word_w + 1.5)

        wrap_variants: list[list[str]] = []
        seen_variants: set[tuple[str, ...]] = set()
        for raw_w in (82.0, 56.0, 42.0, 30.0):
            eff_w = max(raw_w, word_floor)
            cand_lines = wrap_plain_text(pe.label_text, pe.label_font_size, eff_w, bold=False)
            if cand_lines:
                key = tuple(cand_lines)
                if key not in seen_variants:
                    seen_variants.add(key)
                    wrap_variants.append(cand_lines)
        if not wrap_variants:
            continue

        segs = edge_seg_lists[pe_idx]
        other_edge_segs = [osegs for oidx, osegs in enumerate(edge_seg_lists) if oidx != pe_idx]
        segs_sorted = sorted(
            segs,
            key=lambda s: -round(math.hypot(s[1][0] - s[0][0], s[1][1] - s[0][1]), 3),
        )

        best_rect: Optional[Rect] = None
        best_lines: list[str] = wrap_variants[0]
        best_anchor: Optional[tuple[float, float]] = None
        best_drift: float = 0.0
        best_min_other: float = 999.0
        best_vertical: bool = False
        best_score = float("inf")

        for lines in wrap_variants:
            lw = max(measure_text_pt(ln, pe.label_font_size) for ln in lines) + 6.5
            lh = len(lines) * (pe.label_font_size * 1.22) + 3.0
            wrap_pen = max(0, len(lines) - len(wrap_variants[0])) * 2.2

            for seg_idx, (a, b) in enumerate(segs_sorted):
                seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
                if seg_len < 6.0 and len(segs_sorted) > 1:
                    continue
                is_horiz = abs(b[1] - a[1]) <= abs(b[0] - a[0])
                can_straddle = seg_len >= ((lw if is_horiz else lh) + 14.0)
                # Never rotate CJK/Chinese labels sideways (+90 deg is for long ASCII vertical corridors only, P15/P16/D25-20)
                allow_vertical_pill = (not is_horiz) and (not _has_cjk(pe.label_text)) and (len(lines) == 1) and (seg_len >= max(70.0, lw + 22.0))

                # Build orientation passes: on long vertical segments try sleek rotated +90 deg (top-to-bottom) pills FIRST (P15/P16)
                orient_passes: list[tuple[bool, float, float, list[tuple[float, float]]]] = []
                if allow_vertical_pill:
                    v_w, v_h = lh, lw  # Rotated +90 deg bounding box
                    orient_passes.append((
                        True,
                        v_w,
                        v_h,
                        [
                            (0.0, 0.0),
                            (-v_w * 0.5 - 3.0, 0.0),
                            (v_w * 0.5 + 3.0, 0.0),
                            (-v_w * 0.5 - 6.0, 0.0),
                            (v_w * 0.5 + 6.0, 0.0),
                        ],
                    ))

                if is_horiz:
                    h_shifts = [
                        (0.0, -lh * 0.5 - 2.6),
                        (0.0, lh * 0.5 + 2.6),
                        (0.0, 0.0),
                        (0.0, -lh * 0.5 - 5.2),
                        (0.0, lh * 0.5 + 5.2),
                        (0.0, -lh * 0.5 - 8.2),
                        (0.0, lh * 0.5 + 8.2),
                        (0.0, -lh * 0.5 - 10.2),
                        (0.0, lh * 0.5 + 10.2),
                        (0.0, -lh * 0.5 - 12.2),
                        (0.0, lh * 0.5 + 12.2),
                        (0.0, -lh * 0.5 - 15.5),
                        (0.0, lh * 0.5 + 15.5),
                        (4.5, 0.0),
                        (-4.5, 0.0),
                        (4.5, -lh * 0.5 - 2.6),
                        (-4.5, -lh * 0.5 - 2.6),
                        (10.0, -lh * 0.5 - 2.6),
                        (-10.0, -lh * 0.5 - 2.6),
                        (10.0, lh * 0.5 + 2.6),
                        (-10.0, lh * 0.5 + 2.6),
                        (0.0, -lh * 0.5 - 21.0),
                        (0.0, lh * 0.5 + 21.0),
                        (0.0, -lh * 0.5 - 27.5),
                        (0.0, lh * 0.5 + 27.5),
                    ]
                else:
                    h_shifts = [
                        (lw * 0.5 + 3.0, 0.0),
                        (-lw * 0.5 - 3.0, 0.0),
                        (0.0, 0.0),
                        (lw * 0.5 + 6.0, 0.0),
                        (-lw * 0.5 - 6.0, 0.0),
                        (lw * 0.5 + 9.5, 0.0),
                        (-lw * 0.5 - 9.5, 0.0),
                        (lw * 0.5 + 13.5, 0.0),
                        (-lw * 0.5 - 13.5, 0.0),
                        (lw * 0.5 + 19.0, 0.0),
                        (-lw * 0.5 - 19.0, 0.0),
                        (lw * 0.5 + 25.0, 0.0),
                        (-lw * 0.5 - 25.0, 0.0),
                        (lw * 0.5 + 3.0, -lh * 0.5 - 4.0),
                        (lw * 0.5 + 3.0, lh * 0.5 + 4.0),
                        (-lw * 0.5 - 3.0, -lh * 0.5 - 4.0),
                        (-lw * 0.5 - 3.0, lh * 0.5 + 4.0),
                    ]
                orient_passes.append((False, lw, lh, h_shifts))

                # Also compute open inter-group gutter midpoints along this segment when it crosses group borders
                gutter_ts: list[float] = []
                if group_border_segs and seg_len >= 18.0:
                    cross_ts: list[float] = []
                    if is_horiz and abs(b[0] - a[0]) > 1e-4:
                        seg_y = a[1]
                        for g in placed_groups:
                            if g.rect.y <= seg_y <= g.rect.y2:
                                for gx in (g.rect.x, g.rect.x2):
                                    t_c = (gx - a[0]) / (b[0] - a[0])
                                    if 0.04 < t_c < 0.96:
                                        cross_ts.append(t_c)
                    elif (not is_horiz) and abs(b[1] - a[1]) > 1e-4:
                        seg_x = a[0]
                        for g in placed_groups:
                            if g.rect.x <= seg_x <= g.rect.x2:
                                for gy in (g.rect.y, g.rect.y2):
                                    t_c = (gy - a[1]) / (b[1] - a[1])
                                    if 0.04 < t_c < 0.96:
                                        cross_ts.append(t_c)
                    if len(cross_ts) >= 2:
                        cross_ts.sort()
                        for ci in range(len(cross_ts) - 1):
                            if cross_ts[ci + 1] - cross_ts[ci] >= 0.05:
                                gutter_ts.append(0.5 * (cross_ts[ci] + cross_ts[ci + 1]))

                for is_vert, bw, bh, shifts in orient_passes:
                    base_ts = (0.50, 0.42, 0.58, 0.34, 0.66, 0.25, 0.75, 0.18, 0.82) if is_vert else (0.50, 0.44, 0.56, 0.38, 0.62, 0.30, 0.70, 0.22, 0.78, 0.14, 0.86)
                    t_samples = tuple(gutter_ts) + base_ts if gutter_ts else base_ts
                    for t in t_samples:
                        mx = a[0] + (b[0] - a[0]) * t
                        my = a[1] + (b[1] - a[1]) * t
                        for sx, sy in shifts:
                            is_on_wire = (sx == 0.0 and sy == 0.0)
                            if is_on_wire and not is_vert and not can_straddle:
                                if seg_len < ((bw if is_horiz else bh) + 5.0):
                                    continue
                            cand = Rect(mx + sx - bw * 0.5, my + sy - bh * 0.5, bw, bh)
                            cand_pad = cand.inflated(3.5)
                            hits_raw_node = sum(1 for nr in raw_node_rects if cand.intersects(nr))
                            hits_pad_node = sum(1 for nr in pad_node_rects if cand.intersects(nr))
                            hits_hdr = sum(1 for hr in header_blockers if cand.intersects(hr))
                            hits_head = sum(1 for hb in head_blockers if cand.intersects(hb))
                            hits_lbl = sum(1 for lr in placed_label_rects if cand.intersects(lr))
                            hits_other_edge = 0
                            min_other_dist = 999.0
                            crowded_other_wires = 0
                            for osegs in other_edge_segs:
                                od, _ = _rect_to_polyline_min_dist(cand, osegs)
                                if od <= 0.01:
                                    hits_other_edge += 1
                                if od < min_other_dist:
                                    min_other_dist = od
                                if od < 12.0:
                                    crowded_other_wires += 1
                            hits_gborder = sum(1 for ga, gb in group_border_segs if _seg_intersects_rect(ga, gb, cand))
                            hits_gborder_pad = sum(1 for ga, gb in group_border_segs if _seg_intersects_rect(ga, gb, cand_pad))
                            hits_motif = sum(1 for mr in motif_band_rects if cand.intersects(mr))
                            d_own, anchor_pt = _rect_to_seg_dist_and_anchor(cand, a, b)
                            hits_self_bend = sum(
                                1 for sa, sb in segs
                                if (sa, sb) != (a, b) and _seg_intersects_rect(sa, sb, cand)
                            )

                            # Attribution ambiguity & multi-stem crowding penalty: prefer isolated segments over bundled stems (P13/P14)
                            ambig_pen = 0.0
                            if min_other_dist < d_own + 3.0:
                                ambig_pen += 800.0 + max(0.0, (d_own + 3.0) - min_other_dist) * 40.0
                            elif min_other_dist < 5.0:
                                ambig_pen += (5.0 - min_other_dist) * 95.0
                            crowd_pen = crowded_other_wires * 55.0

                            drift_pen = d_own * 11.0 + (max(0.0, d_own - 7.0) * 85.0)
                            if is_vert:
                                # On long vertical segments (>=70pt), centered vertical pill cleanly fills vertical corridors (P15)
                                on_wire_pen = -3.0 if is_on_wire else -1.5
                            else:
                                on_wire_pen = (1.6 if can_straddle else 14.0) if is_on_wire else 0.0
                                if is_on_wire and min_other_dist < 9.0:
                                    on_wire_pen = 0.4

                            score = (
                                hits_raw_node * 18000.0
                                + hits_lbl * 12000.0
                                + hits_other_edge * 4800.0
                                + hits_pad_node * 2200.0
                                + hits_hdr * 2000.0
                                + hits_head * 1500.0
                                + hits_gborder * 1800.0
                                + hits_motif * 720.0
                                + hits_gborder_pad * 450.0
                                + hits_self_bend * 120.0
                                + ambig_pen
                                + crowd_pen
                                + drift_pen
                                + on_wire_pen
                                + wrap_pen
                                + seg_idx * 4.5
                                + abs(t - 0.5) * 4.0
                            )
                            if score < best_score - 1e-5:
                                best_score = score
                                best_rect = cand
                                best_lines = lines
                                best_anchor = anchor_pt
                                best_drift = d_own
                                best_min_other = min_other_dist
                                best_vertical = is_vert
                            if (
                                hits_raw_node == 0
                                and hits_pad_node == 0
                                and hits_hdr == 0
                                and hits_head == 0
                                and hits_lbl == 0
                                and hits_other_edge == 0
                                and hits_gborder == 0
                                and hits_motif == 0
                                and hits_gborder_pad == 0
                                and hits_self_bend == 0
                                and ambig_pen == 0.0
                                and crowded_other_wires == 0
                                and d_own <= 3.2
                                and best_score < (0.0 if allow_vertical_pill else 32.0)
                            ):
                                break
                        if best_score < (0.0 if allow_vertical_pill else 32.0):
                            break
                    if best_score < (0.0 if allow_vertical_pill else 32.0):
                        break
                if best_score < (0.0 if allow_vertical_pill else 32.0):
                    break
            if best_score < 0.0:
                break

        pe.label_lines = best_lines
        if best_rect is not None:
            pe.label_rect = best_rect
            pe.label_anchor = best_anchor
            pe.label_drift_pt = round(best_drift, 2)
            pe.label_vertical = best_vertical
            # Suppress unnecessary dangling leader stems: only enable when label drifted > 10.5 pt
            # AND a competing edge wire is nearby (< 16 pt) AND anchor stays well clear of arrowheads (>= 11 pt) (P14)
            anchor_clear = False
            if best_anchor is not None and pe.points:
                d_end = math.hypot(best_anchor[0] - pe.points[-1][0], best_anchor[1] - pe.points[-1][1])
                d_start = math.hypot(best_anchor[0] - pe.points[0][0], best_anchor[1] - pe.points[0][1])
                anchor_clear = (d_end >= 11.5) and (d_start >= 8.0)
            pe.label_needs_leader = bool(best_drift > 10.5 and best_min_other < 16.0 and anchor_clear)
            # CNS borderless minimalism: show hairline colored/dashed pill border ONLY when crowded or hedged
            pe.label_needs_border = bool(pe.dash) or (best_min_other < 10.0) or pe.label_needs_leader
            # Track whether label actually straddles its own wire (needs white knockout halo) vs floats cleanly in open space (transparent fill!)
            own_segs_check = list(zip(pe.points[:-1], pe.points[1:]))
            pe.label_on_wire = any(_seg_intersects_rect(sa, sb, best_rect) for sa, sb in own_segs_check)
            placed_label_rects.append(best_rect)


_HEDGED_LEGEND_LABELS = {
    "->": "Proposed / hedged activation",
    "-|": "Proposed / hedged inhibition",
    "--": "Proposed / hedged binding",
    "=>": "Proposed / hedged conversion",
    "<->": "Proposed / hedged mutual",
    "..>": "Proposed / hedged",
}

_EDGE_LEGEND_LABELS_ZH = {
    "->": "激活 / 促进",
    "-|": "抑制 / 阻断",
    "--": "结合 / 互作",
    "=>": "转化 / 下一步",
    "..>": "推测 / 待验证",
    "<->": "相互作用",
}

_HEDGED_LEGEND_LABELS_ZH = {
    "->": "推测 / 潜在激活",
    "-|": "推测 / 潜在抑制",
    "--": "推测 / 潜在结合",
    "=>": "推测 / 潜在转化",
    "<->": "推测 / 潜在互作",
    "..>": "推测 / 待验证",
}


def _is_predominantly_cjk(ledger: Ledger) -> bool:
    """Return True iff the schematic's visible titles/labels are predominantly Chinese (keeps EN & bilingual unchanged)."""
    parts = [ledger.figure.title] + [n.label for n in ledger.nodes] + [g.label for g in ledger.groups]
    blob = " ".join(p for p in parts if p)
    cjk_n = len(re.findall(r"[\u4e00-\u9fff]", blob))
    latin_n = len(re.findall(r"[A-Za-z]", blob))
    return cjk_n >= 6 and (cjk_n / max(1, cjk_n + latin_n)) >= 0.60


def _layout_legend(
    ledger: Ledger,
    x0: float,
    y0: float,
    usable_w: float,
    font_size: float,
) -> tuple[Optional[Rect], list[LegendItem]]:
    """Build a compact visual grammar legend matching exact drawn operators AND dashed hedged encoding."""
    used_keys: list[tuple[str, bool]] = []
    for e in ledger.edges:
        is_hedged_dashed = (e.basis == "hedged" and e.op != "..>")
        key = (e.op, is_hedged_dashed)
        if key not in used_keys:
            used_keys.append(key)
    if not used_keys:
        return None, []

    use_zh = _is_predominantly_cjk(ledger)
    entries: list[tuple[str, str, str, str, str]] = []
    for op, is_hedged_dashed in used_keys:
        st = EDGE_STYLES.get(op, EDGE_STYLES["->"])
        if is_hedged_dashed:
            lbl = (
                _HEDGED_LEGEND_LABELS_ZH.get(op, f"推测 ({_EDGE_LEGEND_LABELS_ZH.get(op, st['legend'])})")
                if use_zh
                else _HEDGED_LEGEND_LABELS.get(op, f"Proposed / hedged ({st['legend']})")
            )
            entries.append(("edge", op, lbl, str(st["stroke"]), "4,3"))
        else:
            lbl = _EDGE_LEGEND_LABELS_ZH.get(op, str(st["legend"])) if use_zh else str(st["legend"])
            entries.append(("edge", op, lbl, str(st["stroke"]), str(st["dash"])))

    pad_x = 8.0
    pad_y = 6.0
    base_row_h = font_size * 1.45 + 4.0
    line_step = font_size * 1.2
    swatch_w = 22.0
    item_gap = 12.0
    inner_w = max(60.0, usable_w - 2.0 * pad_x)

    cur_x = x0 + pad_x
    cur_y = y0 + pad_y
    cur_row_h = base_row_h
    items: list[LegendItem] = []

    for kind_i, op, lbl, stroke, dash in entries:
        sw = swatch_w if kind_i == "edge" else 10.0
        max_lbl_w = max(40.0, inner_w - sw - 6.0)
        raw_text_w = measure_text_pt(lbl, font_size)
        if raw_text_w <= max_lbl_w:
            item_lines = [lbl]
            text_w = raw_text_w
        else:
            item_lines = wrap_plain_text(lbl, font_size, max_lbl_w, bold=False) or [lbl]
            text_w = max(measure_text_pt(ln, font_size) for ln in item_lines)
        iw = sw + text_w + 6.0
        ih = max(base_row_h, len(item_lines) * line_step + 4.0)
        if cur_x > x0 + pad_x and cur_x + iw > x0 + usable_w - pad_x:
            cur_x = x0 + pad_x
            cur_y += cur_row_h
            cur_row_h = ih
        else:
            cur_row_h = max(cur_row_h, ih)
        items.append(
            LegendItem(
                kind=kind_i,
                op=op,
                label=lbl,
                stroke=stroke,
                dash=dash,
                rect=Rect(cur_x, cur_y, iw, ih),
                lines=item_lines,
            )
        )
        cur_x += iw + item_gap

    total_h = (cur_y - y0) + cur_row_h + pad_y
    return Rect(x0, y0, usable_w, total_h), items


def attach_fill_legend(
    layout: FigureLayout,
    fill_groups: list[tuple[str, list[tuple[str, str, str]]]],
) -> None:
    """Idempotently append `data ... map=fill` color swatches to the schematic legend strip and shift downstream rects."""
    if not fill_groups or layout.fill_legend_attached:
        return
    font_size = float(getattr(layout, "legend_font_size", 0.0) or (6.6 if layout.width_mm <= 105.0 else 7.2))
    pad_x = 8.0
    pad_y = 6.0
    base_row_h = font_size * 1.45 + 4.0
    line_step = font_size * 1.2
    item_gap = 12.0

    is_narrow = layout.width_mm <= 105.0
    margin_x = layout.schematic_rect.x
    usable_w = layout.schematic_rect.w

    if layout.legend_rect is not None:
        lr = layout.legend_rect
        lx, lw = lr.x, lr.w
        start_y = lr.y2 - 4.0
        creating_new = False
    else:
        creating_new = True
        if layout.panels:
            lx = margin_x + 10.0
            lw = max(80.0, usable_w - 20.0)
            ly = layout.schematic_rect.y2 + 2.0
        else:
            lx = margin_x
            lw = usable_w
            ly = layout.schematic_rect.y2 + (10.0 if is_narrow else 14.0)
        start_y = ly + pad_y

    inner_w = max(60.0, lw - 2.0 * pad_x)
    cur_x = lx + pad_x
    cur_y = start_y
    cur_row_h = base_row_h
    new_items: list[LegendItem] = []

    for g_idx, (title_s, swatches) in enumerate(fill_groups):
        if not swatches:
            continue
        if g_idx > 0 and cur_x > lx + pad_x:
            cur_x = lx + pad_x
            cur_y += cur_row_h
            cur_row_h = base_row_h
        if title_s.strip():
            tlbl = f"{title_s.strip()}:"
            max_tw = max(40.0, inner_w - 4.0)
            raw_tw = measure_text_pt(tlbl, font_size, bold=True)
            if raw_tw <= max_tw:
                t_lines = [tlbl]
                tw = raw_tw + 4.0
            else:
                t_lines = wrap_plain_text(tlbl, font_size, max_tw, bold=True) or [tlbl]
                tw = max(measure_text_pt(ln, font_size, bold=True) for ln in t_lines) + 4.0
            ih = max(base_row_h, len(t_lines) * line_step + 4.0)
            if cur_x > lx + pad_x and cur_x + tw > lx + lw - pad_x:
                cur_x = lx + pad_x
                cur_y += cur_row_h
                cur_row_h = ih
            else:
                cur_row_h = max(cur_row_h, ih)
            new_items.append(
                LegendItem(
                    kind="swatch_title",
                    op="",
                    label=tlbl,
                    stroke="#334155",
                    dash="",
                    rect=Rect(cur_x, cur_y, tw, ih),
                    lines=t_lines,
                    fill="",
                )
            )
            cur_x += tw + 6.0
        for cat_lbl, stroke_hex, fill_hex in swatches:
            sw = 12.0
            max_lbl_w = max(40.0, inner_w - sw - 6.0)
            raw_tw = measure_text_pt(cat_lbl, font_size)
            if raw_tw <= max_lbl_w:
                item_lines = [cat_lbl]
                text_w = raw_tw
            else:
                item_lines = wrap_plain_text(cat_lbl, font_size, max_lbl_w, bold=False) or [cat_lbl]
                text_w = max(measure_text_pt(ln, font_size) for ln in item_lines)
            iw = sw + text_w + 6.0
            ih = max(base_row_h, len(item_lines) * line_step + 4.0)
            if cur_x > lx + pad_x and cur_x + iw > lx + lw - pad_x:
                cur_x = lx + pad_x
                cur_y += cur_row_h
                cur_row_h = ih
            else:
                cur_row_h = max(cur_row_h, ih)
            new_items.append(
                LegendItem(
                    kind="swatch",
                    op="fill",
                    label=cat_lbl,
                    stroke=stroke_hex,
                    dash="",
                    rect=Rect(cur_x, cur_y, iw, ih),
                    lines=item_lines,
                    fill=fill_hex,
                )
            )
            cur_x += iw + item_gap

    if not new_items:
        return

    new_y2 = cur_y + cur_row_h + pad_y
    if creating_new:
        new_lr_h = new_y2 - (start_y - pad_y)
        layout.legend_rect = Rect(lx, start_y - pad_y, lw, new_lr_h)
        if layout.panels:
            delta_h = (layout.legend_rect.y2 + 8.0) - layout.schematic_rect.y2
        else:
            delta_h = (layout.legend_rect.y2 + 10.0) - (layout.schematic_rect.y2 + (10.0 if is_narrow else 14.0))
    else:
        assert layout.legend_rect is not None
        old_y2 = layout.legend_rect.y2
        delta_h = max(0.0, new_y2 - old_y2)
        layout.legend_rect = Rect(layout.legend_rect.x, layout.legend_rect.y, layout.legend_rect.w, layout.legend_rect.h + delta_h)

    layout.legend_items.extend(new_items)
    if delta_h > 0.0:
        if layout.panels:
            layout.schematic_rect = Rect(
                layout.schematic_rect.x,
                layout.schematic_rect.y,
                layout.schematic_rect.w,
                layout.schematic_rect.h + delta_h,
            )
            for pp in layout.panels:
                pp.rect = Rect(pp.rect.x, pp.rect.y + delta_h, pp.rect.w, pp.rect.h)
        if layout.caption_rect is not None:
            layout.caption_rect = Rect(
                layout.caption_rect.x,
                layout.caption_rect.y + delta_h,
                layout.caption_rect.w,
                layout.caption_rect.h,
            )
        layout.height_pt += delta_h
        layout.height_mm = layout.height_pt / MM_TO_PT
    if layout.metrics is not None and font_size > 0.0:
        if layout.metrics.min_font_pt <= 0.0 or font_size < layout.metrics.min_font_pt:
            layout.metrics.min_font_pt = font_size
    layout.fill_legend_attached = True


def _group_header_text_rect(g: PlacedGroup) -> Rect:
    """Return the exact bounding rect of a group's aligned header text for LY9 collision auditing."""
    hr = g.header_rect
    extra_b = 18.0 if g.motif == "workflow_stage" else 0.0
    tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0) + extra_b
    w = min(max(8.0, hr.w - 12.0), tw + 4.0)
    if g.header_align == "end":
        x = max(hr.x + 6.0, hr.x2 - tw - 10.0)
    elif g.header_align == "middle":
        x = max(hr.x + 6.0, hr.cx - tw * 0.5 - 2.0)
    else:
        x = hr.x + 6.0
    return Rect(x, hr.y, w, hr.h)


def _compute_metrics(
    canvas_w: float,
    canvas_h: float,
    nodes: list[PlacedNode],
    groups: list[PlacedGroup],
    edges: list[PlacedEdge],
    title_font: float,
    caption_font: float,
    legend_font: float,
    kind: str = "mechanism",
) -> LayoutMetrics:
    m = LayoutMetrics()
    canvas = Rect(0.0, 0.0, canvas_w, canvas_h)

    # LY1: pairwise node overlaps, non-nested sibling group overlaps, AND edge-label pill overlaps (P9)
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            if nodes[i].rect.intersects(nodes[j].rect):
                m.node_overlaps += 1

    gmap = {g.spec.id: g.spec for g in groups}
    for i in range(len(groups)):
        for j in range(i + 1, len(groups)):
            gi, gj = groups[i], groups[j]
            if gi.spec.id in _group_ancestors(gj.spec.parent, gmap) or gj.spec.id in _group_ancestors(gi.spec.parent, gmap):
                continue
            if gi.rect.intersects(gj.rect):
                m.group_overlaps += 1

    lbl_rects = [pe.label_rect for pe in edges if pe.label_rect is not None]
    for i in range(len(lbl_rects)):
        for j in range(i + 1, len(lbl_rects)):
            if lbl_rects[i].intersects(lbl_rects[j]):
                m.label_overlaps += 1
    # P12 & P13: edge-label pills must never overlap node boxes, other edges, or group borders, nor drift far from own edge
    all_edge_segs = [list(zip(pe.points[:-1], pe.points[1:])) for pe in edges]
    grp_border_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for g in groups:
        gr = g.rect
        grp_border_segs.extend([
            ((gr.x, gr.y), (gr.x2, gr.y)),
            ((gr.x, gr.y2), (gr.x2, gr.y2)),
            ((gr.x, gr.y), (gr.x, gr.y2)),
            ((gr.x2, gr.y), (gr.x2, gr.y2)),
        ])
    for pe_i, pe in enumerate(edges):
        lr = pe.label_rect
        if lr is None:
            continue
        for n in nodes:
            if lr.intersects(n.rect):
                m.label_node_overlaps += 1
        for pe_j, osegs in enumerate(all_edge_segs):
            if pe_j != pe_i and any(_seg_intersects_rect(a, b, lr) for a, b in osegs):
                m.label_other_edge_crossings += 1
                break
        if any(_seg_intersects_rect(ga, gb, lr) for ga, gb in grp_border_segs):
            m.label_group_border_overlaps += 1
        own_d, _ = _rect_to_polyline_min_dist(lr, all_edge_segs[pe_i])
        if own_d < 900.0 and own_d > m.label_max_drift_pt:
            m.label_max_drift_pt = round(own_d, 2)

    # LY10: bent orthogonal edges must have >= 11.5 pt final arrowhead lead-in segment AND zero 180-deg hairpin folds (P8/P14)
    for pe in edges:
        if len(pe.points) >= 3:
            folded = False
            for k in range(len(pe.points) - 2):
                dx1 = pe.points[k + 1][0] - pe.points[k][0]
                dy1 = pe.points[k + 1][1] - pe.points[k][1]
                dx2 = pe.points[k + 2][0] - pe.points[k + 1][0]
                dy2 = pe.points[k + 2][1] - pe.points[k + 1][1]
                if (abs(dy1) < 1e-3 and abs(dy2) < 1e-3 and (dx1 * dx2) < -1e-4) or (
                    abs(dx1) < 1e-3 and abs(dx2) < 1e-3 and (dy1 * dy2) < -1e-4
                ):
                    folded = True
                    break
            if folded:
                m.squished_arrowheads += 1
                m.squished_arrowhead_ids.append(pe.spec.id)
                continue
        if pe.spec.op in ("->", "=>", "..>", "<->", "-|") and len(pe.points) >= 3:
            end_seg = math.hypot(pe.points[-1][0] - pe.points[-2][0], pe.points[-1][1] - pe.points[-2][1])
            if end_seg < 11.5:
                m.squished_arrowheads += 1
                m.squished_arrowhead_ids.append(pe.spec.id)
            elif pe.spec.op == "<->":
                st_seg = math.hypot(pe.points[1][0] - pe.points[0][0], pe.points[1][1] - pe.points[0][1])
                if st_seg < 11.5:
                    m.squished_arrowheads += 1
                    m.squished_arrowhead_ids.append(pe.spec.id)

    # LY2: text overflow inside node boxes (honoring left vector icon clearance)
    for n in nodes:
        max_w = max(
            (measure_text_pt(ln, n.font_size if idx == 0 else n.detail_font_size, bold=(idx == 0)) for idx, ln in enumerate(n.lines)),
            default=0.0,
        )
        total_h = len(n.lines) * n.line_height
        if max_w > (n.rect.w - n.icon_pad_l - 2.0) or total_h > n.rect.h - 2.0:
            m.text_overflows += 1

    # LY3: edges passing through any node interior (shape-aware for diamond/ellipse/hexagon/pill, P23)
    for pe in edges:
        segs = list(zip(pe.points[:-1], pe.points[1:]))
        for n in nodes:
            margin = 2.0 if n.spec.id in (pe.spec.src, pe.spec.dst) else 1.0
            n_sh = _resolve_shape_kind(n.spec)
            if any(_seg_intersects_shape_interior(a, b, n.rect, n_sh, margin) for a, b in segs):
                m.edges_through_nodes += 1
                break

    # LY9: edges cutting across any group's final aligned header text rect (P5)
    header_rects = [_group_header_text_rect(g) for g in groups]
    for pe in edges:
        segs = list(zip(pe.points[:-1], pe.points[1:]))
        if any(_seg_intersects_rect(a, b, hrect) for a, b in segs for hrect in header_rects):
            m.edges_through_group_headers += 1

    # LY8: orphan nodes (0 incident edges) in connected mechanism/workflow diagrams
    if kind in ("mechanism", "workflow") and len(edges) >= 2:
        touched_ids: set[str] = set()
        for pe in edges:
            touched_ids.add(pe.spec.src)
            touched_ids.add(pe.spec.dst)
        for n in nodes:
            if n.spec.ntype in ("note", "annotation", "metric"):
                continue
            anc = _group_ancestors(n.spec.group, gmap)
            if n.spec.id not in touched_ids and not (anc & touched_ids):
                m.orphan_nodes += 1
                m.orphan_node_ids.append(n.spec.id)

    # LY4: edge crossings
    edge_segs = [list(zip(pe.points[:-1], pe.points[1:])) for pe in edges]
    for i in range(len(edge_segs)):
        for j in range(i + 1, len(edge_segs)):
            for a1, a2 in edge_segs[i]:
                for b1, b2 in edge_segs[j]:
                    if _segs_properly_cross(a1, a2, b1, b2):
                        m.edge_crossings += 1

    # LY5: canvas bounds
    for n in nodes:
        if not canvas.contains(n.rect):
            m.bounds_violations += 1
    for g in groups:
        if not canvas.contains(g.rect):
            m.bounds_violations += 1
    for pe in edges:
        if pe.label_rect and not canvas.contains(pe.label_rect):
            m.bounds_violations += 1

    # LY6 / LY7: smallest font and thinnest stroke
    fonts = [title_font, caption_font, legend_font]
    fonts.extend(n.detail_font_size if len(n.lines) > 1 else n.font_size for n in nodes)
    fonts.extend(g.font_size for g in groups)
    fonts.extend(pe.label_font_size for pe in edges if pe.label_lines)
    m.min_font_pt = min((f for f in fonts if f < 90.0), default=0.0)

    strokes = [0.80]  # CNS editorial node border stroke
    if groups:
        has_mem = any(getattr(g, "motif", "") == "membrane" for g in groups)
        strokes.append(0.62 if has_mem else 0.68)
    strokes.extend(pe.stroke_width for pe in edges)
    m.min_stroke_pt = min(strokes, default=0.0)

    return m


def render_text_map(layout: FigureLayout) -> str:
    """Return a compact grid map + layout metrics string for agent feedback."""
    lines: list[str] = []
    lines.append(
        f"Canvas: {layout.width_mm:.1f}x{layout.height_mm:.1f} mm ({layout.width_pt:.0f}x{layout.height_pt:.0f} pt), "
        f"grid {layout.grid_rows}x{layout.grid_cols}, {len(layout.nodes)} nodes, {len(layout.edges)} edges, {len(layout.groups)} groups"
    )
    if layout.grid_rows > 0 and layout.grid_cols > 0:
        grid: list[list[str]] = [["." for _ in range(layout.grid_cols)] for _ in range(layout.grid_rows)]
        for n in layout.nodes:
            if 0 <= n.row < layout.grid_rows and 0 <= n.col < layout.grid_cols:
                tag = f"{n.spec.id}({n.spec.group})" if n.spec.group else n.spec.id
                grid[n.row][n.col] = tag
        for r_idx, row_cells in enumerate(grid, 1):
            lines.append(f"  r{r_idx}: " + " | ".join(f"{c:<18}" for c in row_cells))
    mt = layout.metrics
    lines.append(
        f"Metrics: overlaps={mt.node_overlaps} group_ov={mt.group_overlaps} "
        f"text_ov={mt.text_overflows} edge_thru={mt.edges_through_nodes} "
        f"hdr_hits={mt.edges_through_group_headers} orphan={mt.orphan_nodes} "
        f"crossings={mt.edge_crossings} bounds={mt.bounds_violations} "
        f"min_font={mt.min_font_pt:.1f}pt min_stroke={mt.min_stroke_pt:.2f}pt"
    )
    return "\n".join(lines)

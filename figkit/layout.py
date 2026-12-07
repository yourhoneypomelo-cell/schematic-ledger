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
    resolve_journal_preset,
)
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
    text_overflows: int = 0
    edges_through_nodes: int = 0
    edges_through_group_headers: int = 0
    squished_arrowheads: int = 0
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
            "text_overflows": self.text_overflows,
            "edges_through_nodes": self.edges_through_nodes,
            "edges_through_group_headers": self.edges_through_group_headers,
            "squished_arrowheads": self.squished_arrowheads,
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
    fill_legend_attached: bool = False
    legend_font_size: float = 0.0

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


def _wrap_segment(text: str, font_size: float, max_w: float, bold: bool = False) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for word in words:
        cand = f"{cur} {word}".strip() if cur else word
        if measure_text_pt(cand, font_size, bold=bold) <= max_w:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ""
        # Word alone fits?
        if measure_text_pt(word, font_size, bold=bold) <= max_w:
            cur = word
            continue
        # Break long word cleanly on '-', '/', ';' or character chunks
        chunk = ""
        for ch in word:
            if chunk and measure_text_pt(chunk + ch, font_size, bold=bold) > max_w:
                lines.append(chunk)
                chunk = ch
            else:
                chunk += ch
        cur = chunk
    if cur:
        lines.append(cur)
    return lines


def wrap_node_label(
    label: str,
    title_font: float,
    detail_font: float,
    max_w: float,
) -> list[str]:
    """Wrap a node label cleanly, honoring explicit line breaks and preferring a split before parenthetical details."""
    if "\n" in label:
        raw_parts = [" ".join(seg.split()) for seg in label.splitlines()]
        raw_parts = [p for p in raw_parts if p]
        if raw_parts:
            out_lns: list[str] = []
            for idx_p, seg in enumerate(raw_parts):
                f_use = title_font if idx_p == 0 else detail_font
                out_lns.extend(_wrap_segment(seg, f_use, max_w, bold=(idx_p == 0)))
            return out_lns or raw_parts
    clean = " ".join(label.split())
    if not clean:
        return [""]
    if measure_text_pt(clean, title_font, bold=True) <= max_w:
        return [clean]

    # Prefer breaking cleanly before '(' when both parts are meaningful
    paren_idx = clean.find(" (")
    if paren_idx > 1 and clean.endswith(")"):
        head = clean[:paren_idx].strip()
        tail = clean[paren_idx + 1:].strip()
        head_lines = _wrap_segment(head, title_font, max_w, bold=True)
        tail_lines = _wrap_segment(tail, detail_font, max_w, bold=False)
        if head_lines and tail_lines:
            return head_lines + tail_lines

    all_lines = _wrap_segment(clean, title_font, max_w, bold=True)
    return all_lines or [clean]


def wrap_plain_text(text: str, font_size: float, max_w: float, bold: bool = False) -> list[str]:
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

_NAMED_GROUP_PASTELS: dict[str, dict[str, str]] = {
    "blue":    {"fill": "#EFF6FF", "stroke": "#2563EB", "header_bg": "#DBEAFE", "header_text": "#1E3A8A"},
    "cyan":    {"fill": "#ECFEFF", "stroke": "#0891B2", "header_bg": "#CFFAFE", "header_text": "#155E75"},
    "teal":    {"fill": "#F0FDFA", "stroke": "#0D9488", "header_bg": "#CCFBF1", "header_text": "#115E59"},
    "green":   {"fill": "#F0FDF4", "stroke": "#059669", "header_bg": "#DCFCE7", "header_text": "#065F46"},
    "purple":  {"fill": "#F5F3FF", "stroke": "#7C3AED", "header_bg": "#EDE9FE", "header_text": "#4C1D95"},
    "violet":  {"fill": "#F5F3FF", "stroke": "#7C3AED", "header_bg": "#EDE9FE", "header_text": "#4C1D95"},
    "red":     {"fill": "#FEF2F2", "stroke": "#DC2626", "header_bg": "#FEE2E2", "header_text": "#7F1D1D"},
    "pink":    {"fill": "#FDF2F8", "stroke": "#DB2777", "header_bg": "#FCE7F3", "header_text": "#831843"},
    "orange":  {"fill": "#FFF7ED", "stroke": "#EA580C", "header_bg": "#FFEDD5", "header_text": "#7C2D12"},
    "amber":   {"fill": "#FFFBEB", "stroke": "#D97706", "header_bg": "#FEF3C7", "header_text": "#78350F"},
    "yellow":  {"fill": "#FEFCE8", "stroke": "#CA8A04", "header_bg": "#FEF9C3", "header_text": "#713F12"},
    "gray":    {"fill": "#F8FAFC", "stroke": "#64748B", "header_bg": "#E2E8F0", "header_text": "#1E293B"},
    "grey":    {"fill": "#F8FAFC", "stroke": "#64748B", "header_bg": "#E2E8F0", "header_text": "#1E293B"},
    "slate":   {"fill": "#F8FAFC", "stroke": "#475569", "header_bg": "#E2E8F0", "header_text": "#0F172A"},
}


def _soften_group_color(color: Optional[str], default_pal: dict[str, str]) -> dict[str, str]:
    """Resolve group color= into a high-contrast pastel compartment palette (fixes V15-2 raw blue fill)."""
    if not color or not str(color).strip():
        return dict(default_pal)
    c = str(color).strip()
    cl = c.lower()
    if cl in _NAMED_GROUP_PASTELS:
        return dict(_NAMED_GROUP_PASTELS[cl])
    m = re.match(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$", c)
    if m:
        hx = m.group(1)
        if len(hx) == 3:
            hx = "".join(ch * 2 for ch in hx)
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
        chroma = max(r, g, b) - min(r, g, b)
        if lum >= 0.84 and chroma <= 45:
            return {
                "fill": f"#{hx.upper()}",
                "stroke": default_pal["stroke"],
                "header_bg": default_pal["header_bg"],
                "header_text": default_pal["header_text"],
            }
        # Blend saturated/dark hex softly toward white so edges inside group remain readable
        fr, fg, fb = int(r * 0.12 + 255 * 0.88), int(g * 0.12 + 255 * 0.88), int(b * 0.12 + 255 * 0.88)
        hr, hg, hb = int(r * 0.22 + 255 * 0.78), int(g * 0.22 + 255 * 0.78), int(b * 0.22 + 255 * 0.78)
        tr, tg, tb = int(r * 0.55), int(g * 0.55), int(b * 0.55)
        return {
            "fill": f"#{fr:02X}{fg:02X}{fb:02X}",
            "stroke": f"#{hx.upper()}",
            "header_bg": f"#{hr:02X}{hg:02X}{hb:02X}",
            "header_text": f"#{tr:02X}{tg:02X}{tb:02X}",
        }
    return dict(default_pal)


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
        rx = 2.0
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

        if act in ("rename", "set", "set_label"):
            found = False
            for n in v2.nodes:
                if n.id == tgt:
                    before = n.label
                    n.label = val
                    allowed_ids.update({f"node-{tgt}", f"label-node-{tgt}", f"text-node-{tgt}", f"box-node-{tgt}"})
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
                    allowed_ids.update({f"node-{tgt}", f"box-node-{tgt}", f"accent-node-{tgt}"})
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
                    allowed_ids.update({f"node-{tgt}", f"box-node-{tgt}"})
                    edit_log.append({
                        "line_no": ed.line_no, "action": act, "target": tgt,
                        "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                    })
                    break
        elif act in ("relabel", "verb"):
            found_rl = False
            for e in v2.edges:
                if e.id == tgt:
                    before = e.label or e.verb
                    e.label = val
                    allowed_ids.update({f"rel-{tgt}", f"lbl-rel-{tgt}", f"text-rel-{tgt}"})
                    edit_log.append({
                        "line_no": ed.line_no, "action": act, "target": tgt,
                        "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                    })
                    found_rl = True
                    break
            if not found_rl:
                for n in v2.nodes:
                    if n.id == tgt:
                        before = n.label
                        n.label = val
                        allowed_ids.update({f"node-{tgt}", f"text-node-{tgt}", f"label-node-{tgt}"})
                        edit_log.append({
                            "line_no": ed.line_no, "action": act, "target": tgt,
                            "before": before, "after": val, "reason": reason, "sources": list(ed.sources),
                        })
                        found_rl = True
                        break
            if not found_rl:
                for g in v2.groups:
                    if g.id == tgt:
                        before = g.label
                        g.label = val
                        allowed_ids.update({f"group-{tgt}", f"text-group-{tgt}"})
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


def _parse_panel_layout_expr(expr: str) -> list[list[tuple[str, float]]]:
    """Parse 2D multi-panel layout expression (e.g. 'a/(b|c)', 'a|b', '(a:3|b:2)/(c|d)')."""
    s = (expr or "").strip()
    if not s:
        return []
    raw_rows: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in s:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "/" and depth == 0:
            raw_rows.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    raw_rows.append("".join(buf).strip())

    out: list[list[tuple[str, float]]] = []
    for r in raw_rows:
        rr = r.strip()
        while rr.startswith("(") and rr.endswith(")"):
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
            continue
        row_items: list[tuple[str, float]] = []
        for tok in rr.split("|"):
            t = tok.strip()
            if not t:
                continue
            w = 1.0
            if ":" in t:
                pid_s, w_s = t.split(":", 1)
                pid_s = pid_s.strip().lower()
                try:
                    wv = float(w_s.strip())
                    if math.isfinite(wv) and wv > 0:
                        w = wv
                except ValueError:
                    pass
            else:
                pid_s = t.lower()
            if pid_s:
                row_items.append((pid_s, w))
        if row_items:
            out.append(row_items)
    return out


def layout_figure(
    ledger: Ledger,
    locked_positions: Optional[dict[str, tuple[float, float, float, float]]] = None,
    locked_canvas_w: Optional[float] = None,
    locked_schematic_y2: Optional[float] = None,
    locked_schematic_rect: Optional[Rect] = None,
) -> FigureLayout:
    """Compute a complete, deterministic FigureLayout from a parsed Ledger."""
    fig = ledger.figure
    kind = fig.kind
    font_family = fig.font or "Arial"
    j_preset = resolve_journal_preset(fig.journal, fig.size)
    if fig.width_mm:
        base_width_mm = fig.width_mm
    elif j_preset and j_preset.get("width_mm"):
        base_width_mm = float(j_preset["width_mm"])
    else:
        base_width_mm = SIZE_WIDTH_MM.get(fig.size, 180.0)
    is_narrow = base_width_mm <= 105.0
    p_style = str((j_preset or {}).get("panel_label_style") or "")
    panel_upper = ("uppercase" in p_style.lower()) or ("(A, B, C)" in p_style)

    # Typography tuned to exact final print size (points). Sized with margin so <=1.18x fit stays >=6.0 pt printed,
    # while sprawling 6-7+ column grids (>240 mm fit to 180 mm) still strictly fail printed LY6.
    title_font = 10.0 if is_narrow else 11.5
    node_title_font = 7.0 if is_narrow else 8.0
    node_detail_font = 6.4 if is_narrow else 7.2
    group_font = 7.0 if is_narrow else 7.8
    edge_font = 6.4 if is_narrow else 7.2
    caption_font = 6.6 if is_narrow else 7.2
    legend_font = 6.6 if is_narrow else 7.2

    margin_x = 11.0 if is_narrow else 14.0
    margin_top = 12.0 if is_narrow else 15.0
    margin_bottom = 12.0 if is_narrow else 15.0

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
        cursor_y += th + (8.0 if is_narrow else 12.0)

    # Panel letter for schematic if data panels also exist
    has_panels = len(ledger.panels) > 0
    schematic_letter = ("A" if panel_upper else "a") if has_panels else ""
    schematic_top_y = cursor_y
    if schematic_letter:
        cursor_y += 14.0

    # Parse optional 2D panel layout expression (e.g. "a/(b|c)", "a|b", "(a|b)/(c|d)")
    panels_rows = _parse_panel_layout_expr(getattr(fig, "panels", "") or "") if has_panels else []
    declared_panel_ids = {ps.id.lower() for ps in ledger.panels}
    panel_gutter = 8.0 if is_narrow else 10.0
    row0_clean: list[tuple[str, float]] = (
        [(pid, w) for pid, w in panels_rows[0] if pid == "a" or pid in declared_panel_ids]
        if panels_rows
        else []
    )
    a_side_row0 = bool(
        len(row0_clean) > 1
        and any(pid == "a" for pid, _ in row0_clean)
        and any(pid != "a" for pid, _ in row0_clean)
    )
    a_box_w = usable_w
    a_x0_init = margin_x
    if a_side_row0:
        row0_total_w = sum(w for _, w in row0_clean) or 1.0
        a_wt = next((w for pid, w in row0_clean if pid == "a"), 1.0)
        a_frac = a_wt / row0_total_w
        a_box_w = max(145.0, (usable_w - (len(row0_clean) - 1) * panel_gutter) * a_frac)
        other_wt0 = sum(w for pid, w in row0_clean if pid != "a") or 1.0
        sib_avail0 = max(
            140.0 * max(1, len(row0_clean) - 1),
            usable_w - a_box_w - (len(row0_clean) - 1) * panel_gutter,
        )
        for pid, w in row0_clean:
            if pid == "a":
                break
            a_x0_init += sib_avail0 * (w / other_wt0) + panel_gutter

    # Reserve horizontal gutter space on left & right of grid for bypass corridors
    corridor_pad_x = 12.0 if is_narrow else 14.0
    grid_usable_w = max(120.0, (a_box_w if a_side_row0 else usable_w) - 2.0 * corridor_pad_x)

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
            if node.id in locked_positions:
                lx, ly, lw, lh = locked_positions[node.id]
                pad_x = 9.0 if kind == "workflow" else 7.0
                lines = wrap_node_label(node.label, n_title_f, n_detail_f, max(24.0, lw - 2.0 * pad_x))
                line_h = n_title_f * 1.30
                # Keep exact locked box height whenever tighter padding/leading fits cleanly at full font size first
                if len(lines) * line_h + 2.0 > lh:
                    for scale_f, px_try in ((1.0, 4.5), (0.96, 4.5), (0.92, 5.0), (0.86, 4.5), (0.80, 4.0), (0.74, 3.5)):
                        tf_try = max(5.1, node_title_font * scale_f)
                        df_try = max(5.0, node_detail_font * scale_f)
                        l_try = wrap_node_label(node.label, tf_try, df_try, max(24.0, lw - 2.0 * px_try))
                        lh_try = tf_try * 1.14
                        if len(l_try) * lh_try + 2.0 <= lh:
                            n_title_f, n_detail_f, lines, line_h = tf_try, df_try, l_try, lh_try
                            break
                req_h = lh if (len(lines) * line_h + 2.0 <= lh) else max(lh, len(lines) * line_h + 6.0)
                rect = Rect(lx, ly, lw, req_h)
            else:
                # Newly added node in v2: place below existing nodes
                max_y = max((v[1] + v[3] for v in locked_positions.values()), default=cursor_y)
                lw = 120.0
                lines = wrap_node_label(node.label, n_title_f, n_detail_f, lw - 16.0)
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
            )
            placed_nodes.append(pn)
            node_by_id[node.id] = pn
    elif n_rows > 0 and n_cols > 0:
        # Compute per-column gap (extra gap for group boundaries, horizontal edge labels,
        # and structure-stack side carrier arrows with generous U-bracket standoff — P2/P4)
        base_col_gap = 18.0 if is_narrow else (24.0 if kind == "workflow" else 28.0)
        col_gaps: list[float] = []
        for c in range(n_cols - 1):
            g_left = {n.group for n in ledger.nodes if grid_pos[n.id][1] == c and n.group}
            g_right = {n.group for n in ledger.nodes if grid_pos[n.id][1] == c + 1 and n.group}
            extra = 10.0 if (g_left != g_right and (g_left or g_right)) else 0.0
            # Structure stacks route vertical carrier arrows along the right side of col c
            if kind == "structure":
                has_same_col_edges = any(
                    e.src in grid_pos and e.dst in grid_pos
                    and grid_pos[e.src][1] == c and grid_pos[e.dst][1] == c
                    for e in ledger.edges
                )
                if has_same_col_edges:
                    extra = max(extra, 48.0)
            # Ensure horizontal edges between col c and c+1 have room for their label pills
            lbl_need = 0.0
            if n_cols <= 5:
                max_lbl_gap = 52.0 if n_cols >= 4 else 62.0
                for e in ledger.edges:
                    if e.src in grid_pos and e.dst in grid_pos:
                        sr, sc = grid_pos[e.src]
                        dr, dc = grid_pos[e.dst]
                        if sr == dr and min(sc, dc) == c and max(sc, dc) == c + 1:
                            et = _format_edge_label(e)
                            if et:
                                lw_est = min(max_lbl_gap, measure_text_pt(et, edge_font) + 14.0)
                                lbl_need = max(lbl_need, lw_est)
            col_gaps.append(max(base_col_gap + extra, lbl_need))
        total_col_gaps = sum(col_gaps)
        avail_for_cols = max(72.0 * n_cols, grid_usable_w - total_col_gaps)

        # Estimate label width demand per column so wider columns get proportionally more space
        # and no single scientific word (e.g. "Immunopurification") is awkwardly broken mid-word.
        col_demand: list[float] = []
        col_min_word: list[float] = []
        for c in range(n_cols):
            cnodes = [n for n in ledger.nodes if grid_pos[n.id][1] == c]
            if not cnodes:
                col_demand.append(72.0)
                col_min_word.append(54.0)
            else:
                max_lbl = max(measure_text_pt(n.label, node_title_font, bold=True) for n in cnodes)
                longest_word_w = max(
                    (measure_text_pt(w, node_title_font, bold=True) for n in cnodes for w in n.label.split()),
                    default=40.0,
                )
                pad_x_est = 7.0 if kind == "workflow" else 6.0
                min_w_for_word = min(132.0, longest_word_w + 2.0 * pad_x_est + 4.0)
                col_min_word.append(max(56.0 if is_narrow else 66.0, min_w_for_word))
                col_demand.append(max(min_w_for_word, min(180.0, max_lbl * 0.58 + 20.0)))

        # If total single-word floor exceeds available width, widen canvas cleanly rather than splitting words
        min_sum = sum(col_min_word)
        if min_sum > avail_for_cols:
            extra_w = min_sum - avail_for_cols
            if a_side_row0:
                a_box_w += extra_w
                canvas_w += extra_w
                usable_w = canvas_w - 2.0 * margin_x
            else:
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
        max_card_w = 136.0 if (not is_narrow and n_cols >= 3) else (165.0 if not is_narrow else 132.0)
        if kind == "structure":
            max_card_w = 148.0 if not is_narrow else 124.0
        col_widths = [max(col_min_word[c], min(col_widths[c], max_card_w)) for c in range(n_cols)]

        # Center the grid horizontally inside usable_w (or a_box_w when side-by-side)
        total_grid_w = sum(col_widths) + total_col_gaps
        schem_ref_w = a_box_w if a_side_row0 else usable_w
        grid_x0 = margin_x + max(corridor_pad_x, (schem_ref_w - total_grid_w) * 0.5)
        col_x: list[float] = []
        cx_acc = grid_x0
        for c in range(n_cols):
            col_x.append(cx_acc)
            cx_acc += col_widths[c] + (col_gaps[c] if c < n_cols - 1 else 0.0)

        # Proportional scale calculation for `qty=` nodes (e.g. structure thicknesses)
        qty_vals = [n.qty for n in ledger.nodes if n.qty is not None and n.qty > 0]
        max_qty = max(qty_vals) if qty_vals else 0.0

        # Pre-compute node text wrapping and individual node heights
        node_lines_map: dict[str, list[str]] = {}
        node_h_map: dict[str, float] = {}
        node_w_map: dict[str, float] = {}
        line_h = node_title_font * 1.30
        pad_y = 6.5 if is_narrow else 8.0

        for node in ledger.nodes:
            r, c = grid_pos[node.id]
            cw = col_widths[c]
            pad_x = 9.0 if kind == "workflow" else 7.0
            lines = wrap_node_label(node.label, node_title_font, node_detail_font, max(28.0, cw - 2.0 * pad_x))
            node_lines_map[node.id] = lines

            # Compute required text width so short labels don't sit in huge empty boxes (except structure slabs)
            max_line_w = max(
                measure_text_pt(ln, node_title_font if idx == 0 else node_detail_font, bold=(idx == 0))
                for idx, ln in enumerate(lines)
            )
            is_slab = kind == "structure" and (node.ntype in ("layer", "electrode") or node.qty is not None)
            if is_slab:
                nw = cw
            else:
                min_nw = min(cw, 66.0 if is_narrow else 88.0)
                nw = min(cw, max(min_nw, max_line_w + 2.0 * pad_x + 6.0))
            node_w_map[node.id] = nw

            text_h = len(lines) * line_h
            min_nh = max(21.0 if is_narrow else 26.0, text_h + 2.0 * pad_y)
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
                cnodes = [n for n in ledger.nodes if grid_pos[n.id][1] == c]
                if cnodes:
                    col_widths[c] = max(node_w_map[n.id] for n in cnodes)
            total_grid_w = sum(col_widths) + total_col_gaps
            schem_ref_w = a_box_w if a_side_row0 else usable_w
            grid_x0 = margin_x + max(corridor_pad_x, (schem_ref_w - total_grid_w) * 0.5)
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

        base_row_gap = 28.0 if is_narrow else (34.0 if kind == "workflow" else 36.0)
        row_y: list[float] = []
        cy_acc = cursor_y + (22.0 if 0 in group_starts_at else 4.0)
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
                    gap = 6.0
                else:
                    gap = base_row_gap
                    if r in group_ends_at:
                        gap += 12.0
                    if (r + 1) in group_starts_at:
                        gap += 22.0
                cy_acc += row_heights[r] + gap
            else:
                cy_acc += row_heights[r] + (14.0 if r in group_ends_at else 6.0)

        # Build PlacedNode objects
        slab_idx = 0
        for node in ledger.nodes:
            r, c = grid_pos[node.id]
            fill, stroke, accent, text_c, rx, is_slab, accent_bar = _resolve_node_style(node, kind, slab_idx)
            if is_slab:
                slab_idx += 1
            nw = node_w_map[node.id]
            nh = node_h_map[node.id]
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
            )
            placed_nodes.append(pn)
            node_by_id[node.id] = pn

    # 3. Compute Group bounding boxes bottom-up around their members
    placed_groups = _place_groups(ledger, placed_nodes, node_by_id, group_font, is_narrow)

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

    # Detect when locked_positions already sit inside a side-by-side Panel a (e.g. panels="b|a", "b:1|a:3", "a:3|b:1" v2 edit)
    min_locked_x = min(
        [n.rect.x for n in placed_nodes] + [g.rect.x for g in placed_groups],
        default=margin_x,
    )
    if a_side_row0 and locked_positions and locked_schematic_rect is not None:
        locked_shifted_a = True
        a_anchor_x = locked_schematic_rect.x
        a_box_w = locked_schematic_rect.w
    else:
        locked_shifted_a = bool(
            a_side_row0
            and locked_positions
            and abs(a_x0_init - margin_x) > 0.1
            and min_locked_x >= min(a_x0_init, margin_x + 80.0) - 2.0
        )
        a_anchor_x = (
            (a_x0_init if min_locked_x >= a_x0_init - 2.0 else max(margin_x + 140.0 + panel_gutter, min_locked_x - corridor_pad_x))
            if locked_shifted_a
            else margin_x
        )
    max_elem_x = max(
        [n.rect.x2 for n in placed_nodes] + [g.rect.x2 for g in placed_groups],
        default=(a_anchor_x + a_box_w) if a_side_row0 else (canvas_w - margin_x),
    )
    if a_side_row0:
        if locked_shifted_a and locked_schematic_rect is None and row0_clean and row0_clean[-1][0] == "a":
            a_box_w = max(a_box_w, (margin_x + usable_w) - a_anchor_x)
        if max_elem_x > a_anchor_x + a_box_w - 4.0 and not (locked_schematic_rect is not None and max_elem_x <= a_anchor_x + a_box_w + 1.0):
            grow = max_elem_x - (a_anchor_x + a_box_w - 4.0) + 8.0
            a_box_w += grow
    elif max_elem_x > canvas_w - margin_x - 4.0 and not (locked_canvas_w and max_elem_x <= canvas_w - margin_x + 1.0):
        canvas_w = max_elem_x + margin_x + 12.0
        usable_w = canvas_w - 2.0 * margin_x

    # 4. Route obstacle-avoiding orthogonal edges & place collision-free labels
    route_w = (a_anchor_x + a_box_w + margin_x) if a_side_row0 else canvas_w
    route_left = a_anchor_x if locked_shifted_a else margin_x
    placed_edges = _route_edges(
        ledger,
        placed_nodes,
        placed_groups,
        node_by_id,
        edge_font,
        route_w,
        route_left,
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

    if all_x1 and min(all_x1) < margin_x and not locked_shifted_a:
        dx = margin_x - min(all_x1) + 4.0
        _shift_schematic(placed_nodes, placed_groups, placed_edges, dx, 0.0)
        all_x2 = [x + dx for x in all_x2]
    if a_side_row0:
        if all_x2 and max(all_x2) > a_anchor_x + a_box_w - 4.0 and not (locked_schematic_rect is not None and max(all_x2) <= a_anchor_x + a_box_w + 1.0):
            a_box_w = max(a_box_w, max(all_x2) - a_anchor_x + 8.0)
        n_sib = len(row0_clean) - 1
        min_needed_usable = a_box_w + n_sib * (panel_gutter + (145.0 if is_narrow else 170.0))
        if min_needed_usable > usable_w and not locked_canvas_w:
            canvas_w = min_needed_usable + 2.0 * margin_x
            usable_w = canvas_w - 2.0 * margin_x
            if title_rect:
                title_rect = Rect(margin_x, title_rect.y, usable_w, title_rect.h)
    elif all_x2 and max(all_x2) > canvas_w - margin_x and not (locked_canvas_w and max(all_x2) <= canvas_w - margin_x + 1.0):
        canvas_w = max(all_x2) + margin_x + 4.0
        usable_w = canvas_w - 2.0 * margin_x
        if title_rect:
            title_rect = Rect(margin_x, title_rect.y, usable_w, title_rect.h)

    min_sy = min(all_y1, default=schematic_top_y)
    if title_rect and min_sy < title_rect.y2 + (14.0 if schematic_letter else 6.0) - 0.01:
        dy = (title_rect.y2 + (14.0 if schematic_letter else 6.0)) - min_sy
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
        def _panel_letter(pspec: PanelSpec, fallback_idx: int) -> str:
            if len(pspec.id) == 1:
                return pspec.id.upper() if panel_upper else pspec.id.lower()
            return chr(ord("B") + fallback_idx) if panel_upper else chr(ord("b") + fallback_idx)

        def _panel_title(pspec: PanelSpec, letter: str) -> str:
            return pspec.title or (f"{pspec.y} vs {pspec.x}" if pspec.y and pspec.x else f"Data panel {letter}")

        has_2d_at = (not panels_rows) and any(ps.at is not None for ps in ledger.panels)
        use_2d = bool(panels_rows or has_2d_at)

        if not use_2d:
            legend_rect, legend_items = _layout_legend(
                ledger,
                margin_x + 10.0,
                schematic_bot_y + 8.0,
                max(80.0, usable_w - 20.0),
                legend_font,
            )
            panel_a_bot = (legend_rect.y2 + 8.0) if legend_rect else (schematic_bot_y + 6.0)
            schematic_rect = Rect(margin_x, schematic_top_y, usable_w, max(20.0, panel_a_bot - schematic_top_y))
            cursor_y = schematic_rect.y2 + (10.0 if is_narrow else 12.0)

            for idx, pspec in enumerate(ledger.panels):
                letter = _panel_letter(pspec, idx)
                panel_h = 155.0 if not is_narrow else 130.0
                prect = Rect(margin_x, cursor_y, usable_w, panel_h)
                placed_panels.append(PlacedPanel(spec=pspec, rect=prect, letter=letter, title=_panel_title(pspec, letter)))
                cursor_y = prect.y2 + 10.0
        else:
            pmap_low = {ps.id.lower(): (idx, ps) for idx, ps in enumerate(ledger.panels)}
            placed_ids_low: set[str] = set()
            row_specs: list[list[tuple[str, float]]] = []
            if panels_rows:
                row_specs = [list(r) for r in panels_rows]
            else:
                # Group panels with explicit at=r,c into logical rows (Panel a sits above)
                by_row: dict[int, list[tuple[int, str]]] = {}
                next_r = 1
                for idx, ps in enumerate(ledger.panels):
                    if ps.at is not None:
                        rr = ps.at.row_start
                        cc = ps.at.col_start
                    else:
                        rr = next_r
                        cc = 0
                    next_r = max(next_r, rr + 1)
                    by_row.setdefault(rr, []).append((cc, ps.id.lower()))
                row_specs.append([("a", 1.0)])
                for rr in sorted(by_row):
                    items_r = [pid_l for _, pid_l in sorted(by_row[rr])]
                    row_specs.append([(pid_l, 1.0) for pid_l in items_r])

            if a_side_row0:
                row0 = list(row0_clean)
                rem_rows = row_specs[1:]
                # Compute column widths for row 0 honoring expanded a_box_w (and locked Panel a anchor on b|a edits)
                if locked_shifted_a:
                    a_idx_r0 = next((i for i, (pid, _) in enumerate(row0) if pid == "a"), 0)
                    left_sibs = row0[:a_idx_r0]
                    right_sibs = row0[a_idx_r0 + 1:]
                    left_avail = max(40.0, a_anchor_x - margin_x - len(left_sibs) * panel_gutter)
                    left_wt = sum(w for _, w in left_sibs) or 1.0
                    right_avail = max(40.0, (margin_x + usable_w) - (a_anchor_x + a_box_w) - len(right_sibs) * panel_gutter)
                    right_wt = sum(w for _, w in right_sibs) or 1.0
                    col_widths_r0 = (
                        [(pid, left_avail * (wt / left_wt)) for pid, wt in left_sibs]
                        + [("a", a_box_w)]
                        + [(pid, right_avail * (wt / right_wt)) for pid, wt in right_sibs]
                    )
                    a_x0 = a_anchor_x
                else:
                    other_wt = sum(w for pid, w in row0 if pid != "a") or 1.0
                    sib_avail = max(140.0 * max(1, len(row0) - 1), usable_w - a_box_w - (len(row0) - 1) * panel_gutter)
                    col_widths_r0 = []
                    for pid, wt in row0:
                        if pid == "a":
                            col_widths_r0.append((pid, a_box_w))
                        else:
                            col_widths_r0.append((pid, sib_avail * (wt / other_wt)))
                    # Determine schematic x0 (supports both a|b and b|a)
                    a_x0 = margin_x
                    for pid, cw in col_widths_r0:
                        if pid == "a":
                            break
                        a_x0 += cw + panel_gutter
                    if abs(a_x0 - margin_x) > 0.1:
                        _shift_schematic(placed_nodes, placed_groups, placed_edges, a_x0 - margin_x, 0.0)
                legend_rect, legend_items = _layout_legend(
                    ledger,
                    a_x0 + 10.0,
                    schematic_bot_y + 8.0,
                    max(80.0, a_box_w - 20.0),
                    legend_font,
                )
                panel_a_bot = (legend_rect.y2 + 8.0) if legend_rect else (schematic_bot_y + 6.0)
                row0_h = max(155.0 if not is_narrow else 134.0, panel_a_bot - schematic_top_y)
                schematic_rect = Rect(a_x0, schematic_top_y, a_box_w, row0_h)
                cx_r0 = margin_x
                for pid, cw in col_widths_r0:
                    if pid != "a" and pid in pmap_low:
                        idx_p, pspec = pmap_low[pid]
                        placed_ids_low.add(pid)
                        letter = _panel_letter(pspec, idx_p)
                        prect = Rect(cx_r0, schematic_top_y, cw, row0_h)
                        placed_panels.append(PlacedPanel(spec=pspec, rect=prect, letter=letter, title=_panel_title(pspec, letter)))
                    cx_r0 += cw + panel_gutter
                cursor_y = schematic_rect.y2 + (10.0 if is_narrow else 12.0)
            else:
                legend_rect, legend_items = _layout_legend(
                    ledger,
                    margin_x + 10.0,
                    schematic_bot_y + 8.0,
                    max(80.0, usable_w - 20.0),
                    legend_font,
                )
                panel_a_bot = (legend_rect.y2 + 8.0) if legend_rect else (schematic_bot_y + 6.0)
                schematic_rect = Rect(margin_x, schematic_top_y, usable_w, max(20.0, panel_a_bot - schematic_top_y))
                cursor_y = schematic_rect.y2 + (10.0 if is_narrow else 12.0)
                rem_rows = [r for r in row_specs if not (len(r) == 1 and r[0][0] == "a")]

            for r_items in rem_rows:
                valid_cols = [(pid, wt) for pid, wt in r_items if pid in pmap_low and pid not in placed_ids_low]
                if not valid_cols:
                    continue
                n_c = len(valid_cols)
                w_tot = sum(wt for _, wt in valid_cols) or 1.0
                row_avail = max(120.0, usable_w - (n_c - 1) * panel_gutter)
                if is_narrow:
                    row_h = 134.0
                elif n_c == 1:
                    row_h = 155.0
                elif n_c == 2:
                    row_h = 165.0
                else:
                    row_h = 160.0
                cx_r = margin_x
                for pid, wt in valid_cols:
                    idx_p, pspec = pmap_low[pid]
                    placed_ids_low.add(pid)
                    letter = _panel_letter(pspec, idx_p)
                    cw = row_avail * (wt / w_tot)
                    prect = Rect(cx_r, cursor_y, cw, row_h)
                    placed_panels.append(PlacedPanel(spec=pspec, rect=prect, letter=letter, title=_panel_title(pspec, letter)))
                    cx_r += cw + panel_gutter
                cursor_y += row_h + 10.0

            # Append any declared panels not named in `panels=` so no panel is ever silently dropped
            for idx_p, pspec in enumerate(ledger.panels):
                pl = pspec.id.lower()
                if pl in placed_ids_low:
                    continue
                placed_ids_low.add(pl)
                letter = _panel_letter(pspec, idx_p)
                row_h = 155.0 if not is_narrow else 130.0
                prect = Rect(margin_x, cursor_y, usable_w, row_h)
                placed_panels.append(PlacedPanel(spec=pspec, rect=prect, letter=letter, title=_panel_title(pspec, letter)))
                cursor_y = prect.y2 + 10.0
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
    _is_cn_fig = _is_chinese_dominant(ledger)
    _has_scale_note = ("not to scale" in raw_caption.lower()) or any(
        k in raw_caption for k in ("非按比例", "不按比例", "未按比例")
    )
    if fig.scale == "none" and not _has_scale_note:
        scale_note = "示意图，非按比例绘制。" if _is_cn_fig else "Schematic, not to scale."
        raw_caption = f"{raw_caption} {scale_note}".strip() if raw_caption else scale_note
    elif fig.scale == "proportional":
        if scale_distortion > 1.5:
            scale_note = (
                f"示意图，非按比例绘制（真实比例 {scale_true_ratio:.1f}:1，图示 {scale_drawn_ratio:.1f}:1；已标注标称数值）。"
                if _is_cn_fig
                else f"Schematic, not to scale (true ratio {scale_true_ratio:.1f}:1 vs drawn "
                f"{scale_drawn_ratio:.1f}:1; nominal values labeled)."
            )
            if not _has_scale_note:
                raw_caption = f"{raw_caption} {scale_note}".strip() if raw_caption else scale_note
        else:
            scale_note = "层厚按标称数值比例绘制。" if _is_cn_fig else "Layer heights drawn proportional to nominal values."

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

    return FigureLayout(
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
        fill_legend_attached=False,
        legend_font_size=legend_font,
    )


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


def _place_groups(
    ledger: Ledger,
    placed_nodes: list[PlacedNode],
    node_by_id: dict[str, PlacedNode],
    group_font: float,
    is_narrow: bool,
) -> list[PlacedGroup]:
    gmap = ledger.group_map()
    depths: dict[str, int] = {}
    for g in ledger.groups:
        depths[g.id] = len(_group_ancestors(g.parent, gmap))

    # Process deepest groups first so parent groups enclose child groups cleanly
    ordered = sorted(ledger.groups, key=lambda g: (-depths[g.id], ledger.groups.index(g)))
    placed_map: dict[str, PlacedGroup] = {}
    pad_x = 8.0 if is_narrow else 11.0
    pad_bottom = 8.0 if is_narrow else 11.0
    header_h = group_font * 1.35 + 6.0

    for idx, g in enumerate(ordered):
        child_rects: list[Rect] = []
        for n in placed_nodes:
            if n.spec.group == g.id:
                child_rects.append(n.rect)
        for cg in ledger.groups:
            if cg.parent == g.id and cg.id in placed_map:
                child_rects.append(placed_map[cg.id].rect)
        if not child_rects:
            continue

        x1 = min(r.x for r in child_rects) - pad_x
        y1 = min(r.y for r in child_rects) - header_h - 6.0
        x2 = max(r.x2 for r in child_rects) + pad_x
        y2 = max(r.y2 for r in child_rects) + pad_bottom

        # Ensure header label fits inside group width (wrap to 2 lines if needed)
        gw = x2 - x1
        lbl_lines = wrap_plain_text(g.label, group_font, max(50.0, gw - 12.0), bold=True)
        real_header_h = max(header_h, len(lbl_lines) * (group_font * 1.25) + 6.0)
        if real_header_h > header_h:
            y1 -= real_header_h - header_h

        base_pal = GROUP_PALETTE[ledger.groups.index(g) % len(GROUP_PALETTE)]
        pal = _soften_group_color(g.color, base_pal)
        rect = Rect(x1, y1, x2 - x1, y2 - y1)
        hrect = Rect(x1, y1, x2 - x1, real_header_h)
        placed_map[g.id] = PlacedGroup(
            spec=g,
            rect=rect,
            header_rect=hrect,
            label_lines=lbl_lines,
            font_size=group_font,
            fill=pal["fill"],
            stroke=pal["stroke"],
            header_bg=pal["header_bg"],
            header_text=pal["header_text"],
            depth=depths[g.id],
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
    if kind == "workflow" and dst_row > src_row and dst_col < src_col:
        # Workflow row-wrap: leave bottom of upper row, wrap cleanly around left into lower row's input face (P5)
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


def _anchor_on_side(rect: Rect, side: str, frac: float) -> tuple[float, float]:
    f = max(0.18, min(0.82, frac))
    if side == "top":
        return (rect.x + rect.w * f, rect.y)
    if side == "bottom":
        return (rect.x + rect.w * f, rect.y2)
    if side == "left":
        return (rect.x, rect.y + rect.h * f)
    return (rect.x2, rect.y + rect.h * f)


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

    # Pre-choose sides so we can distribute ports evenly on multi-edge faces
    occupied_cells = {(n.row, n.col) for n in placed_nodes}
    edge_sides: list[tuple[str, str]] = []
    port_buckets: dict[tuple[str, str], list[tuple[float, int, str]]] = {}

    for idx, e in enumerate(ledger.edges):
        sr, srow, scol = get_rect_and_rc(e.src)
        dr, drow, dcol = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            edge_sides.append(("right", "left"))
            continue
        ss, ds = _pick_sides(sr, dr, kind, srow, scol, drow, dcol, occupied_cells)
        # If non-adjacent in same column (skipping intermediate node), use side bypass ports
        if scol == dcol and abs(drow - srow) > 1 and kind != "structure":
            side = "right" if scol >= max((n.col for n in placed_nodes), default=0) else "left"
            ss, ds = side, side
        edge_sides.append((ss, ds))

    # Coordinate external top-entry edges per target group (P5 / LY9):
    # keep ds="top" ONLY for edges that leave at least one group header alignment (start/end/middle)
    # completely unobstructed across ALL retained top-entry edges into that group.
    grp_top_candidates: dict[str, list[tuple[int, float, float]]] = {}
    for idx, e in enumerate(ledger.edges):
        ss, ds = edge_sides[idx]
        if ds == "top" and e.dst in node_by_id:
            dst_grp = node_by_id[e.dst].spec.group
            src_grp = node_by_id[e.src].spec.group if e.src in node_by_id else None
            if dst_grp and dst_grp != src_grp:
                sr = node_by_id[e.src].rect if e.src in node_by_id else None
                dr = node_by_id[e.dst].rect
                if sr is not None:
                    grp_top_candidates.setdefault(dst_grp, []).append((idx, sr.cx, dr.cx))
    for gid, entries in grp_top_candidates.items():
        pg_obj = next((g for g in placed_groups if g.spec.id == gid), None)
        if pg_obj is None:
            for eidx, scx, dcx in entries:
                ss, _ = edge_sides[eidx]
                edge_sides[eidx] = (ss, "left" if scx <= dcx else "right")
            continue
        hr = pg_obj.header_rect
        tw = max((measure_text_pt(ln, pg_obj.font_size, bold=True) for ln in pg_obj.label_lines), default=40.0)
        # Candidate header horizontal spans matching _align_group_headers with 8 pt safety clearance
        align_spans = [
            (hr.x + 6.0 - 8.0, min(hr.x2 - 6.0, hr.x + 6.0 + tw + 4.0) + 8.0),
            (max(hr.x + 6.0, hr.x2 - tw - 10.0) - 8.0, hr.x2 - 6.0 + 8.0),
            (max(hr.x + 6.0, hr.cx - tw * 0.5 - 2.0) - 8.0, min(hr.x2 - 6.0, hr.cx + tw * 0.5 + 2.0) + 8.0),
        ]
        # Pick the header alignment that clears the maximum number of top-entry edges (preferring start, then end, then middle)
        best_clear: set[int] = set()
        for span_l, span_r in align_spans:
            cleared = {eidx for eidx, _, dcx in entries if (dcx < span_l) or (dcx > span_r)}
            if len(cleared) > len(best_clear):
                best_clear = cleared
            if len(best_clear) == len(entries):
                break
        for eidx, scx, dcx in entries:
            if eidx not in best_clear:
                ss, _ = edge_sides[eidx]
                edge_sides[eidx] = (ss, "left" if scx <= dcx else "right")

    for idx, e in enumerate(ledger.edges):
        sr, srow, scol = get_rect_and_rc(e.src)
        dr, drow, dcol = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            continue
        ss, ds = edge_sides[idx]
        # Sort key along the face axis so ports don't twist/cross
        s_sort = dr.cx if ss in ("top", "bottom") else dr.cy
        d_sort = sr.cx if ds in ("top", "bottom") else sr.cy
        port_buckets.setdefault((e.src, ss), []).append((s_sort, idx, "src"))
        port_buckets.setdefault((e.dst, ds), []).append((d_sort, idx, "dst"))

    # Assign fraction along each face for every (edge_idx, end)
    port_frac: dict[tuple[int, str], float] = {}
    for (_, _side), items in port_buckets.items():
        items.sort(key=lambda t: (t[0], t[1]))
        k = len(items)
        for pos_i, (_, eidx, end_kind) in enumerate(items):
            frac = 0.5 if k == 1 else (0.24 + 0.52 * (pos_i / (k - 1)))
            port_frac[(eidx, end_kind)] = frac

    # Straighten opposing adjacent edges when one side has a single port so arrows stay laser-straight
    for idx, e in enumerate(ledger.edges):
        sr, srow, scol = get_rect_and_rc(e.src)
        dr, drow, dcol = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            continue
        ss, ds = edge_sides[idx]
        s_cnt = len(port_buckets.get((e.src, ss), []))
        d_cnt = len(port_buckets.get((e.dst, ds), []))
        if ss in ("right", "left") and ds in ("right", "left") and ss != ds and srow == drow:
            if s_cnt > 1 and d_cnt == 1 and dr.h > 1.0:
                sy = _anchor_on_side(sr, ss, port_frac[(idx, "src")])[1]
                f = (sy - dr.y) / dr.h
                if 0.18 <= f <= 0.82:
                    port_frac[(idx, "dst")] = f
            elif d_cnt > 1 and s_cnt == 1 and sr.h > 1.0:
                dy = _anchor_on_side(dr, ds, port_frac[(idx, "dst")])[1]
                f = (dy - sr.y) / sr.h
                if 0.18 <= f <= 0.82:
                    port_frac[(idx, "src")] = f
        elif ss in ("bottom", "top") and ds in ("bottom", "top") and ss != ds and scol == dcol:
            if s_cnt > 1 and d_cnt == 1 and dr.w > 1.0:
                sx = _anchor_on_side(sr, ss, port_frac[(idx, "src")])[0]
                f = (sx - dr.x) / dr.w
                if 0.18 <= f <= 0.82:
                    port_frac[(idx, "dst")] = f
            elif d_cnt > 1 and s_cnt == 1 and sr.w > 1.0:
                dx = _anchor_on_side(dr, ds, port_frac[(idx, "dst")])[0]
                f = (dx - sr.x) / sr.w
                if 0.18 <= f <= 0.82:
                    port_frac[(idx, "src")] = f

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

    routed_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    placed_edges: list[PlacedEdge] = []

    for idx, e in enumerate(ledger.edges):
        sr, _, _ = get_rect_and_rc(e.src)
        dr, _, _ = get_rect_and_rc(e.dst)
        if sr is None or dr is None:
            continue
        ss, ds = edge_sides[idx]
        p_start = _anchor_on_side(sr, ss, port_frac.get((idx, "src"), 0.5))
        p_end = _anchor_on_side(dr, ds, port_frac.get((idx, "dst"), 0.5))

        # Obstacles: all other nodes inflated slightly
        obs_rects = [
            n.rect.inflated(2.5)
            for n in placed_nodes
            if n.spec.id != e.src and n.spec.id != e.dst
        ]
        # Avoid cutting straight through src or dst interior either on bypass loops
        src_inner = sr.inflated(-1.5)
        dst_inner = dr.inflated(-1.5)

        # Give every orthogonal edge a generous destination lead-in (>= 15 pt, 22 pt on same-side U-brackets)
        # so 90-degree bends NEVER crowd or collide with arrowheads (P2, P8).
        if ss == ds:
            stub_src = 22.0
            stub_dst = 22.0
        else:
            stub_src = 10.0
            stub_dst = 15.0
            # Cap only if opposing faces are closer than 28 pt (straight-line candidate handles direct opposing faces)
            if ss == "right" and ds == "left" and dr.x > sr.x2:
                gap_d = dr.x - sr.x2
                if gap_d < 28.0:
                    stub_src = stub_dst = max(6.0, gap_d * 0.42)
            elif ss == "left" and ds == "right" and sr.x > dr.x2:
                gap_d = sr.x - dr.x2
                if gap_d < 28.0:
                    stub_src = stub_dst = max(6.0, gap_d * 0.42)
            elif ss == "bottom" and ds == "top" and dr.y > sr.y2:
                gap_d = dr.y - sr.y2
                if gap_d < 28.0:
                    stub_src = stub_dst = max(6.0, gap_d * 0.42)
            elif ss == "top" and ds == "bottom" and sr.y > dr.y2:
                gap_d = sr.y - dr.y2
                if gap_d < 28.0:
                    stub_src = stub_dst = max(6.0, gap_d * 0.42)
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

        # Candidate 2: Orthogonal Z-paths through midpoints + shifted offsets
        if ss in ("right", "left") and ds in ("right", "left"):
            if ss != ds:
                xm = 0.5 * (s1[0] + e1[0])
                for off in (0.0, -6.0, 6.0, -12.0, 12.0):
                    candidates.append([p_start, s1, (xm + off, s1[1]), (xm + off, e1[1]), e1, p_end])
            # Vertical U-bracket / bypass corridors clear of enclosing group borders (P2, P4)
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

        def _score_cand(raw_cand: list[tuple[float, float]]) -> tuple[float, list[tuple[float, float]]]:
            pts = _clean_polyline(raw_cand)
            if len(pts) < 2:
                return float("inf"), pts
            segs = list(zip(pts[:-1], pts[1:]))
            obs_hits = 0
            for a, b in segs:
                for orect in obs_rects:
                    if _seg_intersects_rect(a, b, orect):
                        obs_hits += 1
                if _seg_intersects_rect(a, b, src_inner):
                    obs_hits += 1
                if _seg_intersects_rect(a, b, dst_inner):
                    obs_hits += 1
            crossings = 0
            collinear = 0
            border_overlap = 0
            header_hits = 0
            for a, b in segs:
                for ra, rb in routed_segments:
                    if _segs_properly_cross(a, b, ra, rb):
                        crossings += 1
                    elif _segs_collinear_overlap(a, b, ra, rb):
                        collinear += 1
                for ga, gb in group_border_segments:
                    if _segs_collinear_overlap(a, b, ga, gb, tol=6.0):
                        border_overlap += 1
                for g in placed_groups:
                    tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0)
                    ht_rect = Rect(g.header_rect.x + 6.0, g.header_rect.y, min(g.header_rect.w - 12.0, tw + 6.0), g.header_rect.h)
                    if _seg_intersects_rect(a, b, ht_rect):
                        header_hits += 1
            bends = max(0, len(pts) - 2)
            length = _polyline_length(pts)
            return (
                obs_hits * 10000.0
                + header_hits * 4000.0
                + border_overlap * 700.0
                + collinear * 120.0
                + crossings * 55.0
                + bends * 14.0
                + length * 0.08
            ), pts

        best_pts: Optional[list[tuple[float, float]]] = None
        best_cost = float("inf")
        for raw_cand in candidates:
            cost, pts = _score_cand(raw_cand)
            if cost < best_cost:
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
                        if cost < best_cost:
                            best_cost = cost
                            best_pts = pts

        chosen = best_pts or [p_start, p_end]
        for seg in zip(chosen[:-1], chosen[1:]):
            routed_segments.append(seg)

        # Style & label text
        estyle = EDGE_STYLES.get(e.op, EDGE_STYLES["->"])
        dash = estyle["dash"]
        if e.basis == "hedged" and not dash:
            dash = "4,3"

        lbl_text = _format_edge_label(e)
        placed_edges.append(
            PlacedEdge(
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
        )

    _align_group_headers(placed_groups, placed_edges)
    _place_edge_labels(placed_edges, placed_nodes, placed_groups)
    return placed_edges


def _align_group_headers(placed_groups: list[PlacedGroup], placed_edges: list[PlacedEdge]) -> None:
    """Choose start/end/middle alignment for each group header so no edge crosses header text (P5)."""
    all_segs = [seg for pe in placed_edges for seg in zip(pe.points[:-1], pe.points[1:])]
    for g in placed_groups:
        hr = g.header_rect
        tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0)
        cands = [
            ("start", Rect(hr.x + 6.0, hr.y, min(hr.w - 12.0, tw + 4.0), hr.h)),
            ("end", Rect(max(hr.x + 6.0, hr.x2 - tw - 10.0), hr.y, min(hr.w - 12.0, tw + 4.0), hr.h)),
            ("middle", Rect(max(hr.x + 6.0, hr.cx - tw * 0.5 - 2.0), hr.y, min(hr.w - 12.0, tw + 4.0), hr.h)),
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


def _format_edge_label(e: EdgeSpec) -> str:
    if e.show == "none":
        return ""
    if e.label:
        return e.label.strip()
    base = e.verb.strip()
    # For loss-of-function perturbation edges, never print an inverted positive verb (e.g. "promotes")
    # directly on an inhibition bar (-|) or an inverted negative verb (e.g. "reduced") on an activation arrow (->).
    if e.basis == "perturbation" and base and e.op in ("-|", "->"):
        first_w = re.sub(r"[^a-z]", "", base.lower().split()[0]) if base.split() else ""
        if e.op == "-|" and any(first_w.startswith(p) for p in _PERT_POS_PREFIXES):
            base = "inhibits (LOF)"
        elif e.op == "->" and any(first_w.startswith(p) for p in _PERT_NEG_PREFIXES):
            base = "promotes (LOF)"
    if e.show == "cond" and e.cond:
        return f"{base} ({e.cond})".strip() if base else e.cond.strip()
    return base


def _place_edge_labels(
    placed_edges: list[PlacedEdge],
    placed_nodes: list[PlacedNode],
    placed_groups: list[PlacedGroup],
) -> None:
    """Place each edge label cleanly without colliding with nodes, headers, arrowheads, or other labels (P9/P12)."""
    raw_node_rects: list[Rect] = [n.rect for n in placed_nodes]
    pad_node_rects: list[Rect] = [n.rect.inflated(2.0) for n in placed_nodes]
    header_blockers: list[Rect] = [g.header_rect.inflated(1.5) for g in placed_groups]
    # Keep arrowheads clear (softer than hard node boxes so a pill never overlaps a node to dodge a halo)
    head_blockers: list[Rect] = []
    for pe in placed_edges:
        if pe.points:
            ex, ey = pe.points[-1]
            head_blockers.append(Rect(ex - 6.5, ey - 6.5, 13.0, 13.0))

    placed_label_rects: list[Rect] = []
    edge_seg_lists = [list(zip(pe.points[:-1], pe.points[1:])) for pe in placed_edges]
    group_border_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for g in placed_groups:
        gr = g.rect
        group_border_segs.extend([
            ((gr.x, gr.y), (gr.x2, gr.y)),
            ((gr.x, gr.y2), (gr.x2, gr.y2)),
            ((gr.x, gr.y), (gr.x, gr.y2)),
            ((gr.x2, gr.y), (gr.x2, gr.y2)),
        ])

    for pe_idx, pe in enumerate(placed_edges):
        if not pe.label_text:
            continue
        # Candidate wrappings: normal single/78pt width first, then tighter multi-line wraps for narrow gaps
        wrap_variants: list[list[str]] = []
        seen_variants: set[tuple[str, ...]] = set()
        for max_wrap_w in (78.0, 46.0, 34.0):
            cand_lines = wrap_plain_text(pe.label_text, pe.label_font_size, max_wrap_w, bold=False)
            if cand_lines:
                key = tuple(cand_lines)
                if key not in seen_variants:
                    seen_variants.add(key)
                    wrap_variants.append(cand_lines)
        if not wrap_variants:
            continue

        # Order segments longest-first (rounded to 1e-3 pt so locked-layout v1/v2 edits never tie-flip on ULP noise)
        segs = edge_seg_lists[pe_idx]
        segs_sorted = sorted(
            segs,
            key=lambda s: -round(math.hypot(s[1][0] - s[0][0], s[1][1] - s[0][1]), 3),
        )

        best_rect: Optional[Rect] = None
        best_lines: list[str] = wrap_variants[0]
        best_score = float("inf")

        for lines in wrap_variants:
            lw = max(measure_text_pt(ln, pe.label_font_size) for ln in lines) + 6.0
            lh = len(lines) * (pe.label_font_size * 1.22) + 3.0
            wrap_pen = max(0, len(lines) - len(wrap_variants[0])) * 2.5

            for seg_idx, (a, b) in enumerate(segs_sorted):
                seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
                if seg_len < 6.0 and len(segs_sorted) > 1:
                    continue
                is_horiz = abs(b[1] - a[1]) <= abs(b[0] - a[0])
                for t in (0.5, 0.35, 0.65, 0.22, 0.78, 0.14, 0.86):
                    mx = a[0] + (b[0] - a[0]) * t
                    my = a[1] + (b[1] - a[1]) * t
                    shifts = (
                        (0.0, -lh * 0.5 - 3.5),
                        (0.0, lh * 0.5 + 3.5),
                        (0.0, -lh - 7.5),
                        (0.0, lh + 7.5),
                        (0.0, -lh - 12.5),
                        (0.0, lh + 12.5),
                        (0.0, -lh - 18.0),
                        (0.0, lh + 18.0),
                        (0.0, -lh - 24.5),
                        (0.0, lh + 24.5),
                        (0.0, -lh - 31.0),
                        (0.0, lh + 31.0),
                        (0.0, 0.0),
                    ) if is_horiz else (
                        (lw * 0.5 + 4.5, 0.0),
                        (-lw * 0.5 - 4.5, 0.0),
                        (lw * 0.5 + 10.5, 0.0),
                        (-lw * 0.5 - 10.5, 0.0),
                        (lw * 0.5 + 16.0, 0.0),
                        (-lw * 0.5 - 16.0, 0.0),
                        (lw * 0.5 + 4.5, -lh - 6.0),
                        (lw * 0.5 + 4.5, lh + 6.0),
                        (-lw * 0.5 - 4.5, -lh - 6.0),
                        (-lw * 0.5 - 4.5, lh + 6.0),
                        (0.0, 0.0),
                    )
                    for sx, sy in shifts:
                        cand = Rect(mx + sx - lw * 0.5, my + sy - lh * 0.5, lw, lh)
                        hits_raw_node = sum(1 for nr in raw_node_rects if cand.intersects(nr))
                        hits_pad_node = sum(1 for nr in pad_node_rects if cand.intersects(nr))
                        hits_hdr = sum(1 for hr in header_blockers if cand.intersects(hr))
                        hits_head = sum(1 for hb in head_blockers if cand.intersects(hb))
                        hits_lbl = sum(1 for lr in placed_label_rects if cand.intersects(lr))
                        hits_other_edge = sum(
                            1
                            for oidx, osegs in enumerate(edge_seg_lists)
                            if oidx != pe_idx
                            and any(_seg_intersects_rect(oa, ob, cand) for oa, ob in osegs)
                        )
                        hits_self = 1 if any(_seg_intersects_rect(sa, sb, cand) for sa, sb in segs) else 0
                        hits_gborder = sum(1 for ga, gb in group_border_segs if _seg_intersects_rect(ga, gb, cand.inflated(2.5)))
                        score = (
                            hits_raw_node * 8000.0
                            + hits_lbl * 5000.0
                            + hits_pad_node * 1800.0
                            + hits_hdr * 1500.0
                            + hits_head * 650.0
                            + hits_other_edge * 350.0
                            + hits_gborder * 90.0
                            + hits_self * 18.0
                            + wrap_pen
                            + seg_idx * 5.0
                            + abs(t - 0.5) * 4.0
                            + (abs(sx) + abs(sy)) * 0.22
                        )
                        if score < best_score:
                            best_score = score
                            best_rect = cand
                            best_lines = lines
                        if (
                            hits_raw_node == 0
                            and hits_pad_node == 0
                            and hits_hdr == 0
                            and hits_head == 0
                            and hits_lbl == 0
                            and hits_other_edge == 0
                            and hits_gborder == 0
                            and hits_self == 0
                            and score < 3.5
                        ):
                            break
                    if best_score < 3.5:
                        break
                if best_score < 3.5:
                    break
            if best_score < 3.5:
                break

        pe.label_lines = best_lines
        if best_rect is not None:
            pe.label_rect = best_rect
            placed_label_rects.append(best_rect)


_HEDGED_LEGEND_LABELS = {
    "->": "Proposed / hedged activation",
    "-|": "Proposed / hedged inhibition",
    "--": "Proposed / hedged binding",
    "=>": "Proposed / hedged conversion",
    "<->": "Proposed / hedged mutual",
    "..>": "Proposed / hedged",
}

_HEDGED_LEGEND_LABELS_CN = {
    "->": "推测激活 / 待验证",
    "-|": "推测抑制 / 待验证",
    "--": "推测结合 / 待验证",
    "=>": "推测转化 / 待验证",
    "<->": "推测双向作用",
    "..>": "推测 / 待验证",
}


def _is_chinese_dominant(ledger: Ledger) -> bool:
    sample = " ".join(
        [ledger.figure.title]
        + [n.label for n in ledger.nodes]
        + [g.label for g in ledger.groups]
        + [e.verb for e in ledger.edges]
    )
    cjk_n = len(re.findall(r"[\u4e00-\u9fff]", sample))
    return cjk_n >= 4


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
    has_pert = any(e.basis == "perturbation" for e in ledger.edges)
    if not used_keys and not has_pert:
        return None, []

    is_cn = _is_chinese_dominant(ledger)
    entries: list[tuple[str, str, str, str, str]] = []
    for op, is_hedged_dashed in used_keys:
        st = EDGE_STYLES.get(op, EDGE_STYLES["->"])
        base_lbl = str(st.get("legend_cn", st["legend"]) if is_cn else st["legend"])
        if is_hedged_dashed:
            hmap = _HEDGED_LEGEND_LABELS_CN if is_cn else _HEDGED_LEGEND_LABELS
            lbl = hmap.get(op, f"推测（{base_lbl}）" if is_cn else f"Proposed / hedged ({base_lbl})")
            entries.append(("edge", op, lbl, str(st["stroke"]), "4,3"))
        else:
            entries.append(("edge", op, base_lbl, str(st["stroke"]), str(st["dash"])))
    if has_pert:
        pert_lbl = (
            "扰动推断关系（详见 content_map）"
            if is_cn
            else "Perturbation-inferred relation (recorded in content_map)"
        )
        entries.append(("note", "pert", pert_lbl, "#64748B", ""))

    pad_x = 8.0
    pad_y = 6.0
    row_h = font_size * 1.45 + 4.0
    swatch_w = 22.0
    item_gap = 12.0

    cur_x = x0 + pad_x
    cur_y = y0 + pad_y
    items: list[LegendItem] = []

    for kind_i, op, lbl, stroke, dash in entries:
        text_w = measure_text_pt(lbl, font_size)
        iw = (swatch_w if kind_i == "edge" else 10.0) + text_w + 6.0
        if cur_x > x0 + pad_x and cur_x + iw > x0 + usable_w - pad_x:
            cur_x = x0 + pad_x
            cur_y += row_h
        items.append(LegendItem(kind=kind_i, op=op, label=lbl, stroke=stroke, dash=dash, rect=Rect(cur_x, cur_y, iw, row_h)))
        cur_x += iw + item_gap

    total_h = (cur_y - y0) + row_h + pad_y
    return Rect(x0, y0, usable_w, total_h), items


def attach_fill_legend(
    layout: FigureLayout,
    fill_groups: list[tuple[str, list[tuple[str, str, str]]]],
) -> None:
    """Attach matched `map=fill` color swatches cleanly inside `legend-grammar` (2D-panel-safe & idempotent)."""
    if not fill_groups or layout.fill_legend_attached:
        return
    font_size = layout.legend_font_size or (6.6 if layout.width_mm <= 105.0 else 7.2)
    pad_x = 8.0
    pad_y = 6.0
    row_h = font_size * 1.45 + 4.0
    item_gap = 10.0
    sr = layout.schematic_rect
    old_schem_y2 = sr.y2
    had_legend = layout.legend_rect is not None

    if layout.legend_rect is not None:
        lr = layout.legend_rect
        x0 = lr.x
        usable_w = lr.w
        start_y = max((it.rect.y2 for it in layout.legend_items), default=lr.y + pad_y) + 2.0
    else:
        if layout.panels:
            x0 = sr.x + 10.0
            usable_w = max(80.0, sr.w - 20.0)
            content_y2s = [n.rect.y2 for n in layout.nodes] + [g.rect.y2 for g in layout.groups]
            for pe in layout.edges:
                for _, py in pe.points:
                    content_y2s.append(py + 6.0)
                if pe.label_rect:
                    content_y2s.append(pe.label_rect.y2)
            content_bot = max(content_y2s, default=sr.y + 24.0)
            y0 = max(sr.y + 24.0, min(sr.y2 - 2.0, content_bot + 8.0))
        else:
            margin_x = 11.0 if layout.width_mm <= 105.0 else 14.0
            x0 = margin_x
            usable_w = max(80.0, layout.width_pt - 2.0 * margin_x)
            y0 = sr.y2 + (10.0 if layout.width_mm <= 105.0 else 14.0)
        layout.legend_rect = Rect(x0, y0, usable_w, 0.0)
        start_y = y0 + pad_y

    cur_y = start_y
    new_items: list[LegendItem] = []
    for title_lbl, entries in fill_groups:
        if not entries:
            continue
        cur_x = x0 + pad_x
        if title_lbl:
            t_txt = f"{title_lbl}:" if not title_lbl.endswith(":") else title_lbl
            tw = measure_text_pt(t_txt, font_size, bold=True) + 6.0
            new_items.append(
                LegendItem(
                    kind="swatch_title",
                    op="fill",
                    label=t_txt,
                    stroke="#475569",
                    dash="",
                    rect=Rect(cur_x, cur_y, tw, row_h),
                )
            )
            cur_x += tw + 4.0
        for cat_lbl, stroke_hex, fill_hex in entries:
            iw = 12.5 + measure_text_pt(cat_lbl, font_size) + 6.0
            if cur_x > x0 + pad_x and cur_x + iw > x0 + usable_w - pad_x:
                cur_x = x0 + pad_x
                cur_y += row_h
            new_items.append(
                LegendItem(
                    kind="swatch",
                    op="fill",
                    label=cat_lbl,
                    stroke=stroke_hex,
                    dash="",
                    rect=Rect(cur_x, cur_y, iw, row_h),
                    fill=fill_hex,
                )
            )
            cur_x += iw + item_gap
        cur_y += row_h

    if not new_items:
        return

    layout.legend_items.extend(new_items)
    old_leg_h = layout.legend_rect.h
    new_leg_h = max(old_leg_h, (cur_y - layout.legend_rect.y) + pad_y)
    delta_leg = new_leg_h - old_leg_h
    layout.legend_rect = Rect(layout.legend_rect.x, layout.legend_rect.y, layout.legend_rect.w, new_leg_h)

    if layout.panels:
        old_row0_y2 = max(
            [old_schem_y2] + [pp.rect.y2 for pp in layout.panels if pp.rect.y < old_schem_y2 - 1.0]
        )
        new_schem_y2 = max(old_schem_y2, layout.legend_rect.y2 + 8.0)
        if new_schem_y2 > old_schem_y2 + 0.01:
            layout.schematic_rect = Rect(sr.x, sr.y, sr.w, new_schem_y2 - sr.y)
            # Match height of any side-by-side row-0 sibling panels (e.g. a|b) without shifting them downward
            for pp in layout.panels:
                if pp.rect.y < old_schem_y2 - 1.0 and pp.rect.y2 < new_schem_y2:
                    pp.rect = Rect(pp.rect.x, pp.rect.y, pp.rect.w, new_schem_y2 - pp.rect.y)
        row0_delta = max(0.0, new_schem_y2 - old_row0_y2)
        if row0_delta > 0.01:
            for pp in layout.panels:
                if pp.rect.y >= old_schem_y2 - 1.0:
                    pp.rect = Rect(pp.rect.x, pp.rect.y + row0_delta, pp.rect.w, pp.rect.h)
            if layout.caption_rect is not None:
                cr = layout.caption_rect
                layout.caption_rect = Rect(cr.x, cr.y + row0_delta, cr.w, cr.h)
            layout.height_pt += row0_delta
            layout.height_mm = layout.height_pt / MM_TO_PT
    else:
        shift_y = delta_leg + (10.0 if not had_legend else 0.0)
        if shift_y > 0.01:
            if layout.caption_rect is not None:
                cr = layout.caption_rect
                layout.caption_rect = Rect(cr.x, cr.y + shift_y, cr.w, cr.h)
            layout.height_pt += shift_y
            layout.height_mm = layout.height_pt / MM_TO_PT
    layout.fill_legend_attached = True


def _group_header_text_rect(g: PlacedGroup) -> Rect:
    """Return the exact bounding rect of a group's aligned header text for LY9 collision auditing."""
    hr = g.header_rect
    tw = max((measure_text_pt(ln, g.font_size, bold=True) for ln in g.label_lines), default=40.0)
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
    # P12: edge-label pills must never overlap node boxes
    for lr in lbl_rects:
        for n in nodes:
            if lr.intersects(n.rect):
                m.label_node_overlaps += 1

    # LY10: bent orthogonal edges must have >= 11.5 pt final arrowhead lead-in segment (P8)
    for pe in edges:
        if pe.spec.op in ("->", "=>", "..>", "<->", "-|") and len(pe.points) >= 3:
            end_seg = math.hypot(pe.points[-1][0] - pe.points[-2][0], pe.points[-1][1] - pe.points[-2][1])
            if end_seg < 11.5:
                m.squished_arrowheads += 1
            elif pe.spec.op == "<->":
                st_seg = math.hypot(pe.points[1][0] - pe.points[0][0], pe.points[1][1] - pe.points[0][1])
                if st_seg < 11.5:
                    m.squished_arrowheads += 1

    # LY2: text overflow inside node boxes
    for n in nodes:
        max_w = max(
            (measure_text_pt(ln, n.font_size if idx == 0 else n.detail_font_size, bold=(idx == 0)) for idx, ln in enumerate(n.lines)),
            default=0.0,
        )
        total_h = len(n.lines) * n.line_height
        if max_w > n.rect.w - 2.0 or total_h > n.rect.h - 2.0:
            m.text_overflows += 1

    # LY3: edges passing through any node interior (non-endpoint or stabbing own src/dst)
    for pe in edges:
        segs = list(zip(pe.points[:-1], pe.points[1:]))
        for n in nodes:
            pad = -2.0 if n.spec.id in (pe.spec.src, pe.spec.dst) else -1.0
            inner = n.rect.inflated(pad)
            if inner.w > 0 and inner.h > 0 and any(_seg_intersects_rect(a, b, inner) for a, b in segs):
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

    strokes = [0.95]  # node border stroke
    if groups:
        strokes.append(0.90)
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

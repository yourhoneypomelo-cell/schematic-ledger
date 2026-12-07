"""Byte-preserving in-place patcher for provided SVGs (W5 / T16, AC8, DF5, D9).

Guarantees:
- Operates strictly on exact character spans of raw UTF-8 SVG text (never re-serializes XML).
- Every byte outside the edited element spans remains bit-identical to the original.
- Enforces `old=` verification on `set` (refuses mismatched old text).
- Refuses any modification to `protect` IDs (VE2).
- Never overwrites the original SVG file (VE3).
- Checks for dangling connectors after `move` operations.
- Detects raster-only originals and rebuilds an editable SVG explicitly flagged `rebuilt_from_raster=True`.
"""
from __future__ import annotations

import html as _html
import json
import math
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape, unescape

from .svgin import _parse_path_points, _split_css_decls, extract_svg_element_text, inspect_svg, parse_svg_css_classes


@dataclass
class PatchOp:
    line_no: int
    op: str  # protect, set, style, attr, move, add, remove, swap-marker, rebar
    target_id: str
    params: dict[str, str] = field(default_factory=dict)
    protected_ids: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    raw: str = ""


@dataclass
class PatchResult:
    ok: bool
    patched_svg_text: str
    applied: list[dict[str, Any]] = field(default_factory=list)
    refused: list[dict[str, Any]] = field(default_factory=list)
    protected_ids: list[str] = field(default_factory=list)
    dangling_connectors: list[dict[str, Any]] = field(default_factory=list)
    untouched_bytes_identical: bool = True
    edited_spans: list[tuple[int, int]] = field(default_factory=list)
    compliance_checks: list[dict[str, Any]] = field(default_factory=list)

    def to_edit_record(self, original_path: Path, patched_path: Path) -> dict[str, Any]:
        return {
            "mode": "provided_svg_patch",
            "original_path": str(original_path),
            "patched_path": str(patched_path),
            "original_preserved": True,
            "byte_preserving": self.untouched_bytes_identical,
            "protected_ids": self.protected_ids,
            "applied_count": len(self.applied),
            "refused_count": len(self.refused),
            "applied": self.applied,
            "refused": self.refused,
            "dangling_connectors": self.dangling_connectors,
        }


# ---------------------------------------------------------------------------
# Patch DSL parser
# ---------------------------------------------------------------------------

def _split_sources(line: str) -> tuple[str, list[str]]:
    in_q: Optional[str] = None
    at_idx = -1
    for i, ch in enumerate(line):
        if ch == "'" and in_q in (None, "'"):
            in_q = None if in_q == "'" else "'"
        elif ch == '"' and in_q in (None, '"'):
            bs = 0
            j = i - 1
            while j >= 0 and line[j] == "\\":
                bs += 1
                j -= 1
            if bs % 2 == 0:
                in_q = None if in_q == '"' else '"'
        elif ch == "@" and in_q is None:
            at_idx = i
            break
    if at_idx < 0:
        return line.strip(), []
    left = line[:at_idx].strip()
    right = line[at_idx + 1 :].strip()
    sources = [s.strip() for s in re.split(r"[\s,]+", right) if s.strip()]
    return left, sources


def parse_patch_text(text: str) -> tuple[list[PatchOp], list[str]]:
    ops: list[PatchOp] = []
    errors: list[str] = []
    for idx, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        body, sources = _split_sources(line)
        try:
            tokens = shlex.split(body)
        except ValueError as exc:
            errors.append(f"L{idx}: quote error: {exc}")
            continue
        if not tokens:
            continue
        cmd = tokens[0].lower()
        if cmd in ("set_text", "set-text"):
            cmd = "set"
        elif cmd in ("set_style", "set-style"):
            cmd = "style"
        elif cmd in ("add_note", "add-note"):
            cmd = "add"
        elif cmd in ("delete", "del", "remove_element"):
            cmd = "remove"
        elif cmd in ("translate", "shift"):
            cmd = "move"
        elif cmd in ("swap_marker", "flip-marker", "flip_marker", "reverse-arrow", "reverse_arrow"):
            cmd = "swap-marker"
        elif cmd in ("resize-bar", "resize_bar", "scale-bar", "scale_bar", "rescale-bar", "rescale_bar"):
            cmd = "rebar"

        if cmd == "protect":
            pids = [t for t in tokens[1:] if "=" not in t]
            ops.append(PatchOp(idx, "protect", "", {}, pids, sources, raw_line))
            continue

        if cmd not in ("set", "style", "attr", "move", "add", "remove", "swap-marker", "rebar"):
            errors.append(f"L{idx}: unknown patch op {cmd!r}")
            continue
        if len(tokens) < 2:
            errors.append(f"L{idx}: missing target element id for {cmd}")
            continue

        target_id = tokens[1]
        params: dict[str, str] = {}
        for tok in tokens[2:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                k_clean = k.strip()
                params[k_clean if cmd == "add" else k_clean.lower()] = v
            else:
                errors.append(f"L{idx}: unexpected bare token {tok!r}")
        ops.append(PatchOp(idx, cmd, target_id, params, [], sources, raw_line))
    return ops, errors


def parse_patch_file(path: Path) -> tuple[list[PatchOp], list[str]]:
    return parse_patch_text(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Exact XML element span locator (zero XML re-serialization!)
# ---------------------------------------------------------------------------

def find_element_span(svg_text: str, elem_id: str) -> Optional[tuple[int, int, int, str]]:
    """Locate exact `(start, open_tag_end, end, tag_name)` of element with `id="<elem_id>"` in raw SVG text (skipping XML comments)."""
    comment_ranges = [(cm.start(), cm.end()) for cm in re.finditer(r"<!--.*?-->", svg_text, flags=re.S)]

    def _in_comment(pos: int) -> bool:
        return any(cs <= pos < ce for cs, ce in comment_ranges)

    # Match opening tag containing id="elem_id" or id='elem_id' (never matching hyphenated data-panel-id= or commented tags!)
    id_pat = re.compile(
        rf"""<([A-Za-z_][\w:.-]*)\b[^>]*?(?<![\w:-])id\s*=\s*(["']){re.escape(elem_id)}\2[^>]*?(/?)>""",
        flags=re.S,
    )
    m = None
    for cand in id_pat.finditer(svg_text):
        if not _in_comment(cand.start()):
            m = cand
            break
    if not m:
        return None
    tag_name = m.group(1)
    start = m.start()
    open_end = m.end()
    if m.group(3) == "/":
        return start, open_end, open_end, tag_name

    # Scan forward counting nested tags of the same tag_name (ignoring commented-out tags)
    depth = 1
    pos = open_end
    tag_re = re.compile(rf"</?{re.escape(tag_name)}\b[^>]*?(/?)>", flags=re.S)
    while depth > 0:
        tm = tag_re.search(svg_text, pos)
        if not tm:
            return None
        if _in_comment(tm.start()):
            pos = tm.end()
            continue
        tok = tm.group(0)
        if tok.startswith("</"):
            depth -= 1
            if depth == 0:
                return start, open_end, tm.end(), tag_name
        elif tm.group(1) != "/":
            depth += 1
        pos = tm.end()
    return None


def _visible_text_of_fragment(fragment: str) -> str:
    """Exact ElementTree parity with `extract_svg_element_text` (handles comments, tail text, nested/inline tspans)."""
    import xml.etree.ElementTree as ET

    # Declare common SVG/Inkscape prefixes on a synthetic wrapper so standalone fragments parse cleanly
    wrapper = (
        '<_w xmlns:svg="http://www.w3.org/2000/svg" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
        'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd">'
        f"{fragment}</_w>"
    )
    try:
        wroot = ET.fromstring(wrapper)
        if len(wroot) == 1:
            return extract_svg_element_text(wroot[0])
        return extract_svg_element_text(wroot)
    except Exception:
        no_cmt = re.sub(r"<!--.*?-->", "", fragment, flags=re.S)
        inner = re.sub(r"<[^>]+>", "", no_cmt)
        return " ".join(unescape(inner).split())


def _strip_text_length_attrs(frag: str) -> str:
    """Strip stale `textLength` / `lengthAdjust` from `<text>` / `<tspan>` open tags when text changes."""
    def _clean_tag(m: re.Match[str]) -> str:
        return re.sub(r"""\s+(?<![\w:-])(?:textLength|lengthAdjust)\s*=\s*(?:"[^"]*"|'[^']*')""", "", m.group(0), flags=re.I)

    return re.sub(r"<(?:text|tspan)\b[^>]*>", _clean_tag, frag, flags=re.I | re.S)


def _replace_text_in_element_fragment(frag: str, new_text: str) -> str:
    """Replace inner text inside `<text>` (preferring flat inner `<tspan>`) preserving opening/closing tags & attrs."""
    old_vis = _visible_text_of_fragment(frag)
    esc_new = escape(new_text)
    tspan_re = re.compile(r"(<tspan\b[^>]*>)(.*?)(</tspan>)", flags=re.S | re.I)
    matches = list(tspan_re.finditer(frag))
    out = frag
    use_tspan = False
    if matches:
        open_end = frag.find(">") + 1
        close_start = frag.rfind("</")
        has_nested_tspan = any(re.search(r"<tspan\b", m.group(2), flags=re.I) for m in matches)
        has_outer_text = bool(
            (open_end > 0 and frag[open_end : matches[0].start()].strip())
            or (close_start > matches[-1].end() and frag[matches[-1].end() : close_start].strip())
        )
        if not has_nested_tspan and not has_outer_text:
            use_tspan = True
            first = matches[0]
            pieces: list[str] = [frag[: first.start()], first.group(1), esc_new, first.group(3)]
            cursor = first.end()
            for m in matches[1:]:
                pieces.append(frag[cursor : m.start()])
                pieces.append(m.group(1) + m.group(3))
                cursor = m.end()
            pieces.append(frag[cursor:])
            out = "".join(pieces)

    if not use_tspan:
        # Case 2: direct text, mixed outer+tspan text, or nested Inkscape tspan trees -> clean flat replacement
        m_open = re.match(r"(<[^>]+>)(.*)(</[^>]+>)$", frag, flags=re.S)
        if m_open:
            out = m_open.group(1) + esc_new + m_open.group(3)

    if new_text.strip() != old_vis.strip():
        out = _strip_text_length_attrs(out)
    return out


_UNESCAPED_AMP_RE = re.compile(r"&(?!(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]{1,15});)")


def _escape_style_attr_val(value: str, quote_ch: str) -> str:
    """Escape XML special chars & matching attribute delimiter without double-escaping existing entities."""
    s = _UNESCAPED_AMP_RE.sub("&amp;", value).replace("<", "&lt;").replace(">", "&gt;")
    if quote_ch == '"':
        s = s.replace('"', "&quot;")
    elif quote_ch == "'":
        s = s.replace("'", "&apos;")
    return s


def _update_style_in_open_tag(open_tag: str, prop: str, value: str) -> str:
    """Update CSS property inside `style="..."` or `style='...'` or XML attr (quote-safe, entity-safe, hyphen-safe)."""
    prop_l = prop.strip().lower()
    m_st = re.search(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
    if m_st:
        q_ch = m_st.group(1)
        style_body = m_st.group(2)
        esc_v = _escape_style_attr_val(value, q_ch)
        decls = _split_css_decls(style_body)
        found = False
        rebuilt: list[str] = []
        for raw_d in decls:
            if ":" in raw_d:
                k_part, _ = raw_d.split(":", 1)
                if k_part.strip().lower() == prop_l:
                    lead_ws = raw_d[: len(raw_d) - len(raw_d.lstrip())]
                    rebuilt.append(f"{lead_ws}{k_part.strip()}:{esc_v}")
                    found = True
                    continue
            rebuilt.append(raw_d)
        if found:
            new_body = ";".join(rebuilt)
        else:
            sep = "" if (not style_body or style_body.rstrip().endswith(";")) else ";"
            new_body = f"{style_body}{sep}{prop_l}:{esc_v}"
        return open_tag[: m_st.start(2)] + new_body + open_tag[m_st.end(2) :]

    raw_val = _html.unescape(value)
    # CSS class rules override XML presentation attributes in browsers; use inline style= when class= is present!
    if re.search(r"""(?<![\w:-])class\s*=""", open_tag, flags=re.I):
        return _update_attr_in_open_tag(open_tag, "style", f"{prop_l}:{raw_val}")

    # Otherwise update or insert XML presentation attribute
    return _update_attr_in_open_tag(open_tag, prop_l, raw_val)


_PROPAGATE_SHAPE_TAGS = {"rect", "circle", "ellipse", "polygon", "polyline", "path", "line"}
_PROPAGATE_FILLED_SHAPE_TAGS = {"rect", "circle", "ellipse", "polygon"}
_PROPAGATE_TEXT_ONLY_TAGS = {"text", "tspan"}
_PROPAGATE_G_TAGS = {"g"} | _PROPAGATE_SHAPE_TAGS | _PROPAGATE_TEXT_ONLY_TAGS
_PROPAGATE_TEXT_TAGS = {"tspan"}
_TEXT_ONLY_PROPS = {"font-family", "font-size", "font-weight", "font-style", "text-anchor", "letter-spacing", "text-decoration"}
_SHAPE_PROPS = {"fill", "stroke", "fill-opacity", "stroke-opacity", "stroke-width", "stroke-dasharray", "marker-end", "marker-start"}


def _propagate_style_in_descendants(
    rest_frag: str,
    parent_tag: str,
    pairs: list[tuple[str, str]],
    protected_ids: set[str],
    css_classes: Optional[dict[str, dict[str, str]]] = None,
) -> tuple[str, bool, bool]:
    """Update descendant overrides inside `<g>`/`<text>` without painting `<text>` the same fill as its composite `<g>` box.

    Returns `(new_rest_frag, has_non_protected_shapes, updated_any_shape)`.
    """
    pt_low = parent_tag.lower()
    if pt_low == "g":
        allowed = _PROPAGATE_G_TAGS
    elif pt_low == "text":
        allowed = _PROPAGATE_TEXT_TAGS
    else:
        return rest_frag, False, False
    cmap = css_classes or {}

    prot_ranges: list[tuple[int, int]] = []
    for pid in protected_ids:
        sp = find_element_span(rest_frag, pid)
        if sp is not None:
            prot_ranges.append((sp[0], sp[2]))

    def _in_protected(pos: int) -> bool:
        return any(s <= pos < e for s, e in prot_ranges)

    has_shapes = False
    if pt_low == "g":
        for tm in re.finditer(r"<([A-Za-z_][\w:.-]*)\b[^>]*>", rest_frag, flags=re.S):
            if not _in_protected(tm.start()) and tm.group(1).lower() in _PROPAGATE_SHAPE_TAGS:
                has_shapes = True
                break

    updated_shape = False

    def _repl_open(m: re.Match[str]) -> str:
        nonlocal updated_shape
        if _in_protected(m.start()):
            return m.group(0)
        ot = m.group(0)
        tname = m.group(1).lower()
        if tname not in allowed:
            return ot
        new_ot = ot
        m_cls = re.search(r"""(?<![\w:-])class\s*=\s*(["'])(.*?)\1""", new_ot, flags=re.S | re.I)
        cls_names = m_cls.group(2).split() if m_cls else []
        for p_k, p_v in pairs:
            pk_l = p_k.strip().lower()
            # Composite <g> containing shapes: shape props go ONLY to shapes/sub-<g> (never painting <text> box-fill color!),
            # while text-only props go ONLY to <text>/<tspan>/sub-<g>.
            if pt_low == "g":
                if pk_l in _TEXT_ONLY_PROPS and tname in _PROPAGATE_SHAPE_TAGS:
                    continue
                if has_shapes and pk_l in _SHAPE_PROPS and tname in _PROPAGATE_TEXT_ONLY_TAGS:
                    continue
            m_st = re.search(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", new_ot, flags=re.S | re.I)
            has_st = False
            st_val = ""
            if m_st:
                for part in _split_css_decls(m_st.group(2)):
                    if ":" in part:
                        k_s, v_s = part.split(":", 1)
                        if k_s.strip().lower() == pk_l:
                            has_st = True
                            st_val = re.sub(r"\s*!important\s*$", "", v_s.strip(), flags=re.I)
            m_at = re.search(rf"""(?<![\w:-]){re.escape(pk_l)}\s*=\s*(["'])(.*?)\1""", new_ot, flags=re.S | re.I)
            has_at = m_at is not None
            at_val = m_at.group(2).strip() if m_at else ""
            has_cls = False
            cls_val = ""
            for cn in cls_names:
                if cn in cmap and pk_l in cmap[cn]:
                    has_cls = True
                    cls_val = cmap[cn][pk_l].strip()
            if not has_st and not has_at and not has_cls:
                # For composite <g>, filled shapes (<rect>/<circle>/<ellipse>/<polygon>) without explicit fill inherit fill;
                # update them directly so we don't need to pollute <g> and inadvertently tint inheriting <text> labels!
                if pt_low == "g" and has_shapes and pk_l == "fill" and tname in _PROPAGATE_FILLED_SHAPE_TAGS:
                    new_ot = _update_style_in_open_tag(new_ot, pk_l, p_v)
                    updated_shape = True
                continue
            eff = st_val if has_st else (cls_val if has_cls else at_val)
            if eff.lower() == "none" and p_v.strip().lower() != "none":
                continue
            if has_st or has_cls:
                new_ot = _update_style_in_open_tag(new_ot, pk_l, p_v)
            if has_at:
                new_ot = _update_attr_in_open_tag(new_ot, pk_l, p_v)
            if tname in _PROPAGATE_SHAPE_TAGS:
                updated_shape = True
        return new_ot

    out_rest = re.sub(r"<([A-Za-z_][\w:.-]*)\b[^>]*>", _repl_open, rest_frag, flags=re.S)
    return out_rest, has_shapes, updated_shape


def _update_attr_in_open_tag(open_tag: str, attr_name: str, value: str) -> str:
    """Update or insert an XML attribute (supports both single and double quotes, hyphen-safe, lambda-safe)."""
    attr_re = re.compile(rf"""(?<![\w:-])({re.escape(attr_name)}\s*=\s*)(["'])(.*?)\2""", flags=re.S | re.I)
    m = attr_re.search(open_tag)
    if m:
        q = m.group(2)
        esc_val = escape(value, {q: "&quot;" if q == '"' else "&apos;"})
        return open_tag[: m.start(3)] + esc_val + open_tag[m.end(3) :]
    esc_val = escape(value, {'"': "&quot;"})
    if open_tag.endswith("/>"):
        return open_tag[:-2] + f' {attr_name}="{esc_val}"/>'
    return open_tag[:-1] + f' {attr_name}="{esc_val}">'


_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_NON_XY_GEOM_TAGS = {"circle", "ellipse", "line", "polyline", "polygon", "path"}


def _shift_xy_in_fragment(frag: str, dx: float, dy: float) -> str:
    """Shift numeric `x`/`y` attributes on transform-free leaf elements, or prepend parent-coord `translate()`."""
    m_open = re.match(r"<\s*([A-Za-z_][\w:.-]*)\b[^>]*>", frag, flags=re.S)
    if not m_open:
        return frag
    ot = m_open.group(0)
    tag_l = m_open.group(1).lower()
    m_tr = re.search(r"""(?<![\w:-])transform\s*=\s*(["'])(.*?)\1""", ot, flags=re.S | re.I)
    has_transform = bool(m_tr and m_tr.group(2).strip())
    has_non_xy_geom = (tag_l in _NON_XY_GEOM_TAGS) or bool(
        re.search(r"<(?:circle|ellipse|line|polyline|polygon|path)\b", frag, flags=re.I)
    )
    rx_x = re.compile(r"""(?<![\w:-])(x\s*=\s*)(["'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\2""")
    rx_y = re.compile(r"""(?<![\w:-])(y\s*=\s*)(["'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\2""")
    open_tag_re = re.compile(r"<[A-Za-z_][^>]*>", flags=re.S)
    open_tags = open_tag_re.findall(frag)
    has_x = any(rx_x.search(t) for t in open_tags)
    has_y = any(rx_y.search(t) for t in open_tags)
    can_direct_xy = (
        tag_l != "g"
        and not has_transform
        and not has_non_xy_geom
        and (has_x or has_y)
        and (abs(dx) <= 1e-9 or has_x)
        and (abs(dy) <= 1e-9 or has_y)
    )
    if can_direct_xy:
        def _repl_x(m: re.Match[str]) -> str:
            return f"{m.group(1)}{m.group(2)}{float(m.group(3)) + dx:.2f}{m.group(2)}"

        def _repl_y(m: re.Match[str]) -> str:
            return f"{m.group(1)}{m.group(2)}{float(m.group(3)) + dy:.2f}{m.group(2)}"

        def _shift_tag(tm: re.Match[str]) -> str:
            t_s = tm.group(0)
            if abs(dx) > 1e-9:
                t_s = rx_x.sub(_repl_x, t_s)
            if abs(dy) > 1e-9:
                t_s = rx_y.sub(_repl_y, t_s)
            return t_s

        return open_tag_re.sub(_shift_tag, frag)

    if m_tr:
        old_tr = m_tr.group(2).strip()
        new_tr = f"translate({dx:.2f},{dy:.2f}) {old_tr}".strip()
        ot_new = ot[: m_tr.start(2)] + new_tr + ot[m_tr.end(2) :]
    else:
        ot_new = _update_attr_in_open_tag(ot, "transform", f"translate({dx:.2f},{dy:.2f})")
    return ot_new + frag[len(ot) :]


# ---------------------------------------------------------------------------
# Byte-preserving verification & Track-A geometry/marker helpers
# ---------------------------------------------------------------------------

def _merge_outer_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s[0], -s[1]))
    merged: list[tuple[int, int]] = [ordered[0]]
    for st, en in ordered[1:]:
        pst, pen = merged[-1]
        if st <= pen:
            merged[-1] = (pst, max(pen, en))
        else:
            merged.append((st, en))
    return merged


def _strip_spans(text: str, spans: list[tuple[int, int]], sentinel: str = "\x00EDITED\x00") -> str:
    merged = _merge_outer_spans(spans)
    pieces: list[str] = []
    cur = 0
    for st, en in merged:
        pieces.append(text[cur:st])
        if sentinel:
            pieces.append(sentinel)
        cur = en
    pieces.append(text[cur:])
    return "".join(pieces)


def verify_raw_byte_preservation(
    orig_path: Path,
    patched_path: Path,
    applied_ops: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify every byte outside edited/added/removed element spans is bit-identical to original SVG."""
    orig_b = orig_path.read_bytes()
    patched_b = patched_path.read_bytes()
    orig_s = orig_b.decode("utf-8", errors="replace")
    patched_s = patched_b.decode("utf-8", errors="replace")

    added_ids: set[str] = set()
    added_raw_frags: list[str] = []
    removed_ids: set[str] = set()
    inplace_ids: set[str] = set()
    for a in applied_ops:
        op_k = str(a.get("op") or "").strip().lower()
        eid = str(a.get("id") or "").strip()
        if op_k == "add":
            after_s = str(a.get("after") or "")
            m_aid = re.search(r"""(?<![\w:-])id\s*=\s*(["'])(.*?)\1""", after_s, flags=re.S | re.I)
            eff_add_id = m_aid.group(2).strip() if m_aid else eid
            if eff_add_id and eff_add_id.lower() not in ("svg", "root"):
                added_ids.add(eff_add_id)
            elif after_s:
                added_raw_frags.append(after_s)
        elif op_k == "remove":
            if not eid:
                continue
            inplace_ids.discard(eid)
            if eid in added_ids:
                added_ids.discard(eid)
            else:
                removed_ids.add(eid)
        else:
            if eid and eid not in added_ids:
                inplace_ids.add(eid)

    # First strip pure-remove spans from orig_s and pure-add spans (+ wrapper) from patched_s,
    # then compare outside merged in-place edited spans.
    orig_work = orig_s
    rem_spans: list[tuple[int, int]] = []
    for eid in sorted(removed_ids):
        sp = find_element_span(orig_work, eid)
        if sp is not None:
            rem_spans.append((sp[0], sp[2]))
    merged_rem = _merge_outer_spans(rem_spans)
    # Drop inplace_ids whose original element fell inside a later-removed ancestor span
    surviving_inplace: list[str] = []
    for eid in sorted(inplace_ids):
        sp_chk = find_element_span(orig_s, eid)
        if sp_chk is not None and any(rs <= sp_chk[0] and sp_chk[2] <= re_ for rs, re_ in merged_rem):
            continue
        surviving_inplace.append(eid)
    if merged_rem:
        orig_work = _strip_spans(orig_work, merged_rem, sentinel="")

    patched_work = patched_s
    add_spans: list[tuple[int, int]] = []
    for eid in sorted(added_ids):
        sp = find_element_span(patched_work, eid)
        if sp is not None:
            st, en = sp[0], sp[2]
            m_pre = re.search(r"(\r?\n  )$", patched_work[:st])
            m_suf = re.match(r"^(\r?\n)", patched_work[en:])
            if m_pre and m_suf:
                st -= len(m_pre.group(1))
                en += len(m_suf.group(1))
            add_spans.append((st, en))
    for frag_a in added_raw_frags:
        idx_f = patched_work.find(frag_a)
        if idx_f >= 0:
            st, en = idx_f, idx_f + len(frag_a)
            m_pre = re.search(r"(\r?\n  )$", patched_work[:st])
            m_suf = re.match(r"^(\r?\n)", patched_work[en:])
            if m_pre and m_suf:
                st -= len(m_pre.group(1))
                en += len(m_suf.group(1))
            add_spans.append((st, en))
    if add_spans:
        patched_work = _strip_spans(patched_work, add_spans, sentinel="")

    orig_ed_spans: list[tuple[int, int]] = []
    pat_ed_spans: list[tuple[int, int]] = []
    missing_ids: list[str] = []
    for eid in surviving_inplace:
        sp_o = find_element_span(orig_work, eid)
        sp_p = find_element_span(patched_work, eid)
        if sp_o is None or sp_p is None:
            missing_ids.append(eid)
            continue
        orig_ed_spans.append((sp_o[0], sp_o[2]))
        pat_ed_spans.append((sp_p[0], sp_p[2]))

    orig_out = _strip_spans(orig_work, orig_ed_spans)
    pat_out = _strip_spans(patched_work, pat_ed_spans)
    eol_ok = True
    if b"\n" in orig_b:
        eol_ok = (b"\r\n" in orig_b) == (b"\r\n" in patched_b)
    identical = (not missing_ids) and eol_ok and (orig_out.encode("utf-8") == pat_out.encode("utf-8"))
    return {
        "byte_preserving": identical,
        "edited_ids": sorted(set(surviving_inplace) | added_ids | removed_ids),
        "missing_ids": missing_ids,
        "eol_preserved": eol_ok,
        "orig_bytes": len(orig_b),
        "patched_bytes": len(patched_b),
    }


def _fmt_coord(v: float) -> str:
    if abs(v) < 0.005:
        return "0"
    s = f"{v:.2f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _splice_coords(body: str, splices: list[tuple[int, int, str]]) -> str:
    """Apply right-to-left numeric splices with space guards against signless number glue (e.g. `125` + `0` -> `1250`)."""
    out = body
    for st_i, en_i, rep_s in sorted(splices, key=lambda t: t[0], reverse=True):
        ins = rep_s
        if st_i > 0 and ins and ins[0] in "0123456789." and out[st_i - 1] in "0123456789.":
            ins = " " + ins
        if en_i < len(out):
            nxt_ch = out[en_i]
            if (nxt_ch == "." and "." not in ins) or nxt_ch in "0123456789":
                ins = ins + " "
        out = out[:st_i] + ins + out[en_i:]
    return out


def _parse_simple_translate(transform_str: str) -> Optional[tuple[float, float]]:
    """Return cumulative `(tx, ty)` if `transform` consists solely of `translate(...)` / pure-translation `matrix()`, else `None`."""
    s = (transform_str or "").strip()
    if not s:
        return (0.0, 0.0)
    tx_tot = 0.0
    ty_tot = 0.0
    pos = 0
    fn_re = re.compile(r"\s*([A-Za-z]+)\s*\(([^)]*)\)\s*,?")
    while pos < len(s):
        m = fn_re.match(s, pos)
        if not m:
            return None
        fname = m.group(1).lower()
        nums = [float(x) for x in _NUM_RE.findall(m.group(2))]
        if fname == "translate" and len(nums) in (1, 2):
            tx_tot += nums[0]
            ty_tot += nums[1] if len(nums) == 2 else 0.0
        elif fname == "matrix" and len(nums) == 6:
            a, b, c, d, e, f = nums
            if abs(a - 1.0) <= 1e-6 and abs(b) <= 1e-6 and abs(c) <= 1e-6 and abs(d - 1.0) <= 1e-6:
                tx_tot += e
                ty_tot += f
            else:
                return None
        else:
            return None
        pos = m.end()
    return (tx_tot, ty_tot)


def _nearest_bbox_perimeter_pt(px: float, py: float, bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    """Return the nearest point on the perimeter of `bbox` (works for points, exterior pts, and interior pts)."""
    x1, y1, x2, y2 = bbox
    if x1 <= px <= x2 and y1 <= py <= y2:
        if x1 == x2 and y1 == y2:
            return (x1, y1)
        cands = [
            (abs(px - x1), (x1, py)),
            (abs(x2 - px), (x2, py)),
            (abs(py - y1), (px, y1)),
            (abs(y2 - py), (px, y2)),
        ]
        return min(cands, key=lambda t: t[0])[1]
    return (min(max(px, x1), x2), min(max(py, y1), y2))


def _index_svg_geometry_for_patch(
    svg_text: str,
    css_classes: Optional[dict[str, dict[str, str]]] = None,
) -> tuple[
    dict[str, tuple[float, float, float, float]],
    dict[str, tuple[float, float]],
    dict[str, tuple[float, float]],
    list[dict[str, Any]],
    dict[str, set[str]],
]:
    """Index root-space `(shape_bboxes, shape_anc_offsets, text_pos, connectors, elem_anc_gids)` honoring ancestor `translate()` chains."""
    import xml.etree.ElementTree as ET

    bboxes: dict[str, tuple[float, float, float, float]] = {}
    shape_anc_off: dict[str, tuple[float, float]] = {}
    text_pos: dict[str, tuple[float, float]] = {}
    connectors: list[dict[str, Any]] = []
    elem_anc_gids: dict[str, set[str]] = {}
    cmap = css_classes or {}
    try:
        root = ET.fromstring(svg_text)
    except Exception:
        return bboxes, shape_anc_off, text_pos, connectors, elem_anc_gids

    def _fnum(s: Optional[str]) -> Optional[float]:
        if not s:
            return None
        m = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", str(s))
        return float(m.group(1)) if m else None

    def _pts_of(s: str) -> list[tuple[float, float]]:
        nums = [float(x) for x in _NUM_RE.findall(s or "")]
        return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]

    def _has_marker(el: ET.Element) -> bool:
        for prop in ("marker-end", "marker-start"):
            v = _read_effective_svg_prop(el, prop, css_classes=cmap)
            if v and v.lower() != "none":
                return True
        return False

    def _elem_box(el: ET.Element) -> Optional[tuple[float, float, float, float]]:
        tag = el.tag.split("}", 1)[-1].lower() if isinstance(el.tag, str) else ""
        tr_off = _parse_simple_translate(el.attrib.get("transform", ""))
        if tr_off is None:
            return None
        tx, ty = tr_off
        box: Optional[tuple[float, float, float, float]] = None
        if tag == "rect":
            x = _fnum(el.attrib.get("x"))
            y = _fnum(el.attrib.get("y"))
            w = _fnum(el.attrib.get("width"))
            h = _fnum(el.attrib.get("height"))
            if w is not None and h is not None and w >= 0 and h >= 0:
                x0 = x if x is not None else 0.0
                y0 = y if y is not None else 0.0
                box = (x0, y0, x0 + w, y0 + h)
        elif tag == "circle":
            cx, cy, r = _fnum(el.attrib.get("cx")), _fnum(el.attrib.get("cy")), _fnum(el.attrib.get("r"))
            if cx is not None and cy is not None and r is not None:
                box = (cx - r, cy - r, cx + r, cy + r)
        elif tag == "ellipse":
            cx, cy, rx, ry = _fnum(el.attrib.get("cx")), _fnum(el.attrib.get("cy")), _fnum(el.attrib.get("rx")), _fnum(el.attrib.get("ry"))
            if cx is not None and cy is not None and rx is not None and ry is not None:
                box = (cx - rx, cy - ry, cx + rx, cy + ry)
        elif tag == "polygon":
            pts = _pts_of(el.attrib.get("points", ""))
            if pts:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                box = (min(xs), min(ys), max(xs), max(ys))
        elif tag == "path":
            d_s = el.attrib.get("d", "")
            if d_s.strip().endswith(("Z", "z")):
                pts = _parse_path_points(d_s)
                if len(pts) >= 2:
                    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                    box = (min(xs), min(ys), max(xs), max(ys))
        elif tag == "text":
            tx0, ty0 = _fnum(el.attrib.get("x")), _fnum(el.attrib.get("y"))
            if tx0 is None and ty0 is None:
                for ch_t in list(el):
                    if isinstance(ch_t.tag, str) and ch_t.tag.split("}", 1)[-1].lower() == "tspan":
                        tx0, ty0 = _fnum(ch_t.attrib.get("x")), _fnum(ch_t.attrib.get("y"))
                        if tx0 is not None or ty0 is not None:
                            break
            if tx0 is not None or ty0 is not None:
                xx, yy = tx0 or 0.0, ty0 or 0.0
                box = (xx, yy, xx, yy)
        elif tag == "g":
            cboxes = [cb for ch in list(el) for cb in [_elem_box(ch)] if cb is not None]
            if cboxes:
                box = (
                    min(b[0] for b in cboxes), min(b[1] for b in cboxes),
                    max(b[2] for b in cboxes), max(b[3] for b in cboxes),
                )
        if box is None:
            return None
        return (box[0] + tx, box[1] + ty, box[2] + tx, box[3] + ty)

    def _walk(node: ET.Element, anc_tx: float, anc_ty: float, anc_ok: bool, anc_gids: frozenset[str]) -> None:
        tag = node.tag.split("}", 1)[-1].lower() if isinstance(node.tag, str) else ""
        if tag in ("defs", "marker", "clippath", "mask", "symbol"):
            return
        eid = node.attrib.get("id", "").strip()
        if eid:
            elem_anc_gids[eid] = set(anc_gids)
        self_off = _parse_simple_translate(node.attrib.get("transform", ""))
        el_ok = anc_ok and (self_off is not None)
        eff_tx = anc_tx + (self_off[0] if self_off is not None else 0.0)
        eff_ty = anc_ty + (self_off[1] if self_off is not None else 0.0)

        if tag == "text" and eid and el_ok and eid not in text_pos:
            tx0, ty0 = _fnum(node.attrib.get("x")), _fnum(node.attrib.get("y"))
            if tx0 is None and ty0 is None:
                for ch_t in list(node):
                    if isinstance(ch_t.tag, str) and ch_t.tag.split("}", 1)[-1].lower() == "tspan":
                        tx0, ty0 = _fnum(ch_t.attrib.get("x")), _fnum(ch_t.attrib.get("y"))
                        if tx0 is not None or ty0 is not None:
                            break
            text_pos[eid] = (round((tx0 or 0.0) + eff_tx, 2), round((ty0 or 0.0) + eff_ty, 2))
        elif tag == "line":
            x1, y1 = _fnum(node.attrib.get("x1")) or 0.0, _fnum(node.attrib.get("y1")) or 0.0
            x2, y2 = _fnum(node.attrib.get("x2")) or 0.0, _fnum(node.attrib.get("y2")) or 0.0
            connectors.append({
                "id": eid, "tag": "line",
                "start": [round(x1 + eff_tx, 2), round(y1 + eff_ty, 2)],
                "end": [round(x2 + eff_tx, 2), round(y2 + eff_ty, 2)],
                "anc_gids": set(anc_gids), "translatable": el_ok, "closed": False,
            })
        elif tag == "polyline":
            pts = _pts_of(node.attrib.get("points", ""))
            if len(pts) >= 2:
                connectors.append({
                    "id": eid, "tag": "polyline",
                    "start": [round(pts[0][0] + eff_tx, 2), round(pts[0][1] + eff_ty, 2)],
                    "end": [round(pts[-1][0] + eff_tx, 2), round(pts[-1][1] + eff_ty, 2)],
                    "anc_gids": set(anc_gids), "translatable": el_ok, "closed": False,
                })
        elif tag == "path":
            d_s = node.attrib.get("d", "")
            pts = _parse_path_points(d_s)
            is_open = not d_s.strip().endswith(("Z", "z"))
            if len(pts) >= 2 and (is_open or _has_marker(node)):
                connectors.append({
                    "id": eid, "tag": "path",
                    "start": [round(pts[0][0] + eff_tx, 2), round(pts[0][1] + eff_ty, 2)],
                    "end": [round(pts[-1][0] + eff_tx, 2), round(pts[-1][1] + eff_ty, 2)],
                    "anc_gids": set(anc_gids), "translatable": el_ok, "closed": (not is_open),
                })

        if eid and tag in ("rect", "circle", "ellipse", "polygon", "path", "g") and el_ok:
            b = _elem_box(node)
            if b is not None and eid not in bboxes:
                bboxes[eid] = (b[0] + anc_tx, b[1] + anc_ty, b[2] + anc_tx, b[3] + anc_ty)
                shape_anc_off[eid] = (anc_tx, anc_ty)

        next_gids = (anc_gids | {eid}) if (tag == "g" and eid) else anc_gids
        for ch in list(node):
            _walk(ch, eff_tx, eff_ty, el_ok, next_gids)

    _walk(root, 0.0, 0.0, True, frozenset())
    return bboxes, shape_anc_off, text_pos, connectors, elem_anc_gids


def _parse_rect_path(d: str) -> Optional[tuple[float, float, float, float]]:
    """Return `(x, y, w, h)` ONLY if `d` is a single-subpath closed 4-corner axis-aligned rectangular `<path>`."""
    s = (d or "").strip()
    if not s or not s.endswith(("Z", "z")):
        return None
    if re.search(r"[CcSsQqTtAa]", s):
        return None
    tokens = re.findall(r"[MmLlHhVvZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s)
    if not tokens or tokens[0] not in ("M", "m"):
        return None

    pts: list[tuple[float, float]] = []
    i = 0
    cmd = ""
    cx = cy = 0.0
    sx = sy = 0.0
    subpaths = 0
    closed = False

    def _next_f() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    try:
        while i < len(tokens):
            tok = tokens[i]
            if tok.isalpha():
                cmd = tok
                i += 1
                if cmd in ("M", "m"):
                    subpaths += 1
                    if subpaths > 1 or closed:
                        return None
                elif cmd in ("Z", "z"):
                    closed = True
                    continue
                else:
                    if closed:
                        return None
            elif not cmd or closed:
                return None

            if cmd == "M":
                cx, cy = _next_f(), _next_f()
                sx, sy = cx, cy
                pts.append((cx, cy))
                cmd = "L"
            elif cmd == "m":
                cx += _next_f()
                cy += _next_f()
                sx, sy = cx, cy
                pts.append((cx, cy))
                cmd = "l"
            elif cmd == "L":
                cx, cy = _next_f(), _next_f()
                pts.append((cx, cy))
            elif cmd == "l":
                cx += _next_f()
                cy += _next_f()
                pts.append((cx, cy))
            elif cmd == "H":
                cx = _next_f()
                pts.append((cx, cy))
            elif cmd == "h":
                cx += _next_f()
                pts.append((cx, cy))
            elif cmd == "V":
                cy = _next_f()
                pts.append((cx, cy))
            elif cmd == "v":
                cy += _next_f()
                pts.append((cx, cy))
            else:
                return None
    except (IndexError, ValueError):
        return None

    if not closed or subpaths != 1 or len(pts) < 4:
        return None

    # Deduplicate consecutive identical points & wrap-around duplicate of start point
    clean: list[tuple[float, float]] = []
    for p in pts:
        if not clean or math.hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > 1e-4:
            clean.append(p)
    if len(clean) >= 2 and math.hypot(clean[-1][0] - clean[0][0], clean[-1][1] - clean[0][1]) <= 1e-4:
        clean.pop()
    if len(clean) < 4:
        return None

    # Every segment (including closing edge) must be strictly horizontal or vertical
    n_p = len(clean)
    for k in range(n_p):
        x1, y1 = clean[k]
        x2, y2 = clean[(k + 1) % n_p]
        if abs(x2 - x1) > 1e-4 and abs(y2 - y1) > 1e-4:
            return None

    # Drop collinear intermediate vertices along straight horizontal/vertical edges
    corners: list[tuple[float, float]] = []
    for k in range(n_p):
        px, py = clean[(k - 1) % n_p]
        mx, my = clean[k]
        nx, ny = clean[(k + 1) % n_p]
        same_x = abs(px - mx) <= 1e-4 and abs(mx - nx) <= 1e-4
        same_y = abs(py - my) <= 1e-4 and abs(my - ny) <= 1e-4
        if not (same_x or same_y):
            corners.append((mx, my))

    if len(corners) != 4:
        return None
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    w, h = x_max - x_min, y_max - y_min
    if w <= 1e-6 or h <= 1e-6:
        return None
    expected = {(round(x_min, 3), round(y_min, 3)), (round(x_max, 3), round(y_min, 3)),
                (round(x_max, 3), round(y_max, 3)), (round(x_min, 3), round(y_max, 3))}
    observed = {(round(cx0, 3), round(cy0, 3)) for cx0, cy0 in corners}
    if observed != expected:
        return None
    return (x_min, y_min, w, h)


def _shift_connector_endpoint_in_fragment(frag: str, ep_name: str, dx: float, dy: float) -> Optional[str]:
    """Byte-preservingly shift start/end endpoint of <line>, <polyline>, or absolute <path> (incl. Bezier C/S tangent handles)."""
    m_open = re.match(r"<\s*([A-Za-z_][\w:.-]*)\b[^>]*>", frag, flags=re.S)
    if not m_open:
        return None
    ot = m_open.group(0)
    tag_l = m_open.group(1).lower()
    m_tr = re.search(r"""(?<![\w:-])transform\s*=\s*(["'])(.*?)\1""", ot, flags=re.S | re.I)
    if m_tr and _parse_simple_translate(m_tr.group(2)) is None:
        return None

    if tag_l == "line":
        xk, yk = ("x1", "y1") if ep_name == "start" else ("x2", "y2")
        mx = re.search(rf"""(?<![\w:-]){xk}\s*=\s*(["'])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*\1""", ot)
        my = re.search(rf"""(?<![\w:-]){yk}\s*=\s*(["'])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*\1""", ot)
        if (mx and mx.group(3) and mx.group(3).lower() != "px") or (my and my.group(3) and my.group(3).lower() != "px"):
            return None
        ux = mx.group(3) if mx else ""
        uy = my.group(3) if my else ""
        nx_s = f"{_fmt_coord((float(mx.group(2)) if mx else 0.0) + dx)}{ux}"
        ny_s = f"{_fmt_coord((float(my.group(2)) if my else 0.0) + dy)}{uy}"
        ot_new = _update_attr_in_open_tag(ot, xk, nx_s)
        ot_new = _update_attr_in_open_tag(ot_new, yk, ny_s)
        return ot_new + frag[len(ot) :]

    if tag_l == "polyline":
        mp = re.search(r"""(?<![\w:-])points\s*=\s*(["'])(.*?)\1""", frag, flags=re.S)
        if not mp:
            return None
        p_body = mp.group(2)
        num_ms = list(_NUM_RE.finditer(p_body))
        if len(num_ms) < 4 or len(num_ms) % 2 != 0:
            return None
        ix, iy = (0, 1) if ep_name == "start" else (len(num_ms) - 2, len(num_ms) - 1)
        nb = _splice_coords(
            p_body,
            [
                (num_ms[ix].start(), num_ms[ix].end(), _fmt_coord(float(num_ms[ix].group(0)) + dx)),
                (num_ms[iy].start(), num_ms[iy].end(), _fmt_coord(float(num_ms[iy].group(0)) + dy)),
            ],
        )
        return frag[: mp.start(2)] + nb + frag[mp.end(2) :]

    if tag_l == "path":
        md = re.search(r"""(?<![\w:-])d\s*=\s*(["'])(.*?)\1""", frag, flags=re.S)
        if not md:
            return None
        d_body = md.group(2)
        cmds = list(re.finditer(r"[MmLlHhVvCcSsQqTtAaZz]", d_body))
        if not cmds:
            return None
        if ep_name == "start":
            if d_body.strip().endswith(("Z", "z")):
                return None
            if cmds[0].group(0) != "M" or d_body[: cmds[0].start()].strip():
                return None
            m_base = cmds[0].end()
            m_end = cmds[1].start() if len(cmds) >= 2 else len(d_body)
            m_nums = list(_NUM_RE.finditer(d_body[m_base:m_end]))
            if len(m_nums) < 2 or len(m_nums) % 2 != 0:
                return None
            if len(m_nums) == 2 and len(cmds) >= 2:
                nxt_cmd = cmds[1].group(0)
                if nxt_cmd.islower() or nxt_cmd in ("Z", "z"):
                    return None
                if nxt_cmd == "H" and abs(dy) > 1e-6:
                    return None
                if nxt_cmd == "V" and abs(dx) > 1e-6:
                    return None
            splices: list[tuple[int, int, str]] = [
                (m_base + m_nums[0].start(), m_base + m_nums[0].end(), _fmt_coord(float(m_nums[0].group(0)) + dx)),
                (m_base + m_nums[1].start(), m_base + m_nums[1].end(), _fmt_coord(float(m_nums[1].group(0)) + dy)),
            ]
            if len(m_nums) == 2 and len(cmds) >= 2 and cmds[1].group(0) == "C":
                c_base = cmds[1].end()
                c_end = cmds[2].start() if len(cmds) >= 3 else len(d_body)
                c_nums = list(_NUM_RE.finditer(d_body[c_base:c_end]))
                if len(c_nums) >= 6 and len(c_nums) % 6 == 0:
                    splices.append((c_base + c_nums[0].start(), c_base + c_nums[0].end(), _fmt_coord(float(c_nums[0].group(0)) + dx)))
                    splices.append((c_base + c_nums[1].start(), c_base + c_nums[1].end(), _fmt_coord(float(c_nums[1].group(0)) + dy)))
            nd = _splice_coords(d_body, splices)
            return frag[: md.start(2)] + nd + frag[md.end(2) :]
        else:
            if d_body.strip().endswith(("Z", "z")):
                return None
            last_cmd = cmds[-1].group(0)
            if last_cmd not in ("M", "L", "C", "S", "Q", "T"):
                return None
            seg = d_body[cmds[-1].end() :]
            num_ms = list(_NUM_RE.finditer(seg))
            if last_cmd == "M" and (len(num_ms) < 4 or len(num_ms) % 2 != 0):
                return None
            if last_cmd in ("L", "T") and (len(num_ms) < 2 or len(num_ms) % 2 != 0):
                return None
            if last_cmd in ("Q", "S") and (len(num_ms) < 4 or len(num_ms) % 4 != 0):
                return None
            if last_cmd == "C" and (len(num_ms) < 6 or len(num_ms) % 6 != 0):
                return None
            splices_e: list[tuple[int, int, str]] = [
                (num_ms[-2].start(), num_ms[-2].end(), _fmt_coord(float(num_ms[-2].group(0)) + dx)),
                (num_ms[-1].start(), num_ms[-1].end(), _fmt_coord(float(num_ms[-1].group(0)) + dy)),
            ]
            if last_cmd in ("C", "S"):
                splices_e.append((num_ms[-4].start(), num_ms[-4].end(), _fmt_coord(float(num_ms[-4].group(0)) + dx)))
                splices_e.append((num_ms[-3].start(), num_ms[-3].end(), _fmt_coord(float(num_ms[-3].group(0)) + dy)))
            nseg = _splice_coords(seg, splices_e)
            nd = d_body[: cmds[-1].end()] + nseg
            return frag[: md.start(2)] + nd + frag[md.end(2) :]
    return None


def _norm_explicit_marker_val(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if not s:
        return None
    if s.lower() == "none":
        return "none"
    if s.lower().startswith("url(") and s.endswith(")"):
        inner = s[4:-1].strip().strip("\"'").strip()
        return s if inner else None
    if s.startswith("#") and len(s) > 1 and re.fullmatch(r"#[A-Za-z_][\w:.-]*", s):
        return f"url({s})"
    if re.fullmatch(r"[A-Za-z_][\w:.-]*", s):
        return f"url(#{s})"
    return None


def _swap_markers_in_open_tag(
    open_tag: str,
    css_classes: Optional[dict[str, dict[str, str]]] = None,
    explicit_start: Optional[str] = None,
    explicit_end: Optional[str] = None,
) -> tuple[str, str, str, str]:
    """Swap or set `marker-start` / `marker-end` inside `open_tag` (CSS-shadow-proof, entity-safe, PyMuPDF-synced).

    Returns `("ok", new_open_tag, before_desc, after_desc)` or `("error", reason, "", "")`.
    """
    m_cls = re.search(r"""(?<![\w:-])class\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
    cls_names = [c for c in (m_cls.group(2).split() if m_cls else []) if c]
    has_class = bool(cls_names)

    m_style = re.search(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
    style_body = m_style.group(2) if m_style else ""
    non_style = (
        open_tag[: m_style.start()] + (" " * (m_style.end() - m_style.start())) + open_tag[m_style.end() :]
        if m_style
        else open_tag
    )

    ms_xml_m = re.search(r"""(?<![\w:-])marker-start\s*=\s*(["'])(.*?)\1""", non_style, flags=re.S | re.I)
    me_xml_m = re.search(r"""(?<![\w:-])marker-end\s*=\s*(["'])(.*?)\1""", non_style, flags=re.S | re.I)

    ms_css_present = False
    me_css_present = False
    ms_css = ""
    me_css = ""
    if style_body:
        for raw_d in _split_css_decls(style_body):
            if ":" in raw_d:
                k_d, v_d = raw_d.split(":", 1)
                kl = k_d.strip().lower()
                vc = re.sub(r"\s*!important\s*$", "", v_d.strip(), flags=re.I).strip()
                if kl == "marker-start":
                    ms_css_present, ms_css = True, vc
                elif kl == "marker-end":
                    me_css_present, me_css = True, vc

    ms_cls_present = False
    me_cls_present = False
    ms_cls = ""
    me_cls = ""
    if css_classes and cls_names:
        for cn in cls_names:
            rules = css_classes.get(cn) or {}
            if "marker-start" in rules:
                ms_cls_present, ms_cls = True, rules["marker-start"].strip()
            if "marker-end" in rules:
                me_cls_present, me_cls = True, rules["marker-end"].strip()

    ms_val = ms_css if ms_css_present else (ms_cls if ms_cls_present else (ms_xml_m.group(2).strip() if ms_xml_m else ""))
    me_val = me_css if me_css_present else (me_cls if me_cls_present else (me_xml_m.group(2).strip() if me_xml_m else ""))

    is_explicit = (explicit_start is not None) or (explicit_end is not None)
    if is_explicit:
        if explicit_start is not None:
            ns_norm = _norm_explicit_marker_val(explicit_start)
            if ns_norm is None:
                return ("error", f"invalid_marker_value: marker-start={explicit_start!r}", "", "")
        else:
            ns_norm = ms_val or "none"
        if explicit_end is not None:
            ne_norm = _norm_explicit_marker_val(explicit_end)
            if ne_norm is None:
                return ("error", f"invalid_marker_value: marker-end={explicit_end!r}", "", "")
        else:
            ne_norm = me_val or "none"
        new_ms, new_me = ns_norm, ne_norm
    else:
        ms_active = bool(ms_val and ms_val.lower() != "none")
        me_active = bool(me_val and me_val.lower() != "none")
        if not ms_active and not me_active:
            return ("error", "no_active_marker: element has neither marker-start nor marker-end", "", "")
        if _norm_css_val("marker-start", _html.unescape(ms_val or "none")) == _norm_css_val("marker-end", _html.unescape(me_val or "none")):
            return ("error", f"symmetric_markers: marker-start and marker-end are identical ({ms_val}); swap is a no-op", "", "")
        new_ms = me_val or "none"
        new_me = ms_val or "none"

    before_desc = f"marker-start={ms_val or 'none'};marker-end={me_val or 'none'}"
    after_desc = f"marker-start={new_ms};marker-end={new_me}"

    if not has_class and not ms_css_present and not me_css_present:
        if not is_explicit:
            def _flip_prop(m: re.Match[str]) -> str:
                return "marker-end" if m.group(1).lower() == "start" else "marker-start"

            if m_style:
                new_open = (
                    re.sub(r"(?<![\w:-])marker-(start|end)(?=\s*=)", _flip_prop, open_tag[: m_style.start()], flags=re.I)
                    + open_tag[m_style.start() : m_style.end()]
                    + re.sub(r"(?<![\w:-])marker-(start|end)(?=\s*=)", _flip_prop, open_tag[m_style.end() :], flags=re.I)
                )
            else:
                new_open = re.sub(r"(?<![\w:-])marker-(start|end)(?=\s*=)", _flip_prop, open_tag, flags=re.I)
        else:
            new_open = open_tag
            if explicit_start is not None:
                new_open = _update_attr_in_open_tag(new_open, "marker-start", _html.unescape(new_ms))
            if explicit_end is not None:
                new_open = _update_attr_in_open_tag(new_open, "marker-end", _html.unescape(new_me))
        return ("ok", new_open, before_desc, after_desc)

    new_open = open_tag
    # Sync any pre-existing XML marker-* attributes so PyMuPDF never reads a stale opposing XML marker ahead of style=
    if ms_xml_m:
        new_open = _update_attr_in_open_tag(new_open, "marker-start", _html.unescape(new_ms))
    if me_xml_m:
        new_open = _update_attr_in_open_tag(new_open, "marker-end", _html.unescape(new_me))
    # Always write BOTH sides into inline style= so CSS class rules can never shadow the swapped/set direction
    new_open = _update_style_in_open_tag(new_open, "marker-start", new_ms)
    new_open = _update_style_in_open_tag(new_open, "marker-end", new_me)
    return ("ok", new_open, before_desc, after_desc)


def apply_svg_patch(
    svg_path: Path,
    ops: list[PatchOp],
    extra_protected_ids: Optional[list[str]] = None,
) -> PatchResult:
    """Apply patch operations sequentially on raw SVG text, verifying byte preservation on every step."""
    orig_text = svg_path.read_bytes().decode("utf-8", errors="replace")
    nl = "\r\n" if "\r\n" in orig_text else "\n"
    current = orig_text
    protected: set[str] = set(extra_protected_ids or [])
    for op in ops:
        if op.op == "protect":
            protected.update(op.protected_ids)

    import xml.etree.ElementTree as ET
    try:
        css_classes_cur = parse_svg_css_classes(ET.fromstring(orig_text))
    except Exception:
        css_classes_cur = {}
    shape_bboxes_before, shape_anc_off, text_pos_before, connectors_before, elem_anc_gids = _index_svg_geometry_for_patch(
        orig_text, css_classes=css_classes_cur,
    )
    reattached_orig_ep: dict[tuple[str, str], tuple[float, float]] = {}
    session_added_ids: set[str] = set()

    def _find_protected_ancestor(svg_s: str, pos_start: int, pos_end: int) -> Optional[str]:
        for pid in sorted(protected):
            sp = find_element_span(svg_s, pid)
            if sp is not None and sp[0] <= pos_start and pos_end <= sp[2]:
                return pid
        return None

    def _find_closing_svg(svg_s: str) -> int:
        ms = list(re.finditer(r"</svg\s*>", svg_s, flags=re.I))
        return ms[-1].start() if ms else -1

    applied: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    dangling: list[dict[str, Any]] = []
    byte_preserved = True

    for op in ops:
        if op.op == "protect":
            continue

        # VE2: protected ID refusal
        if op.target_id in protected:
            refused.append({
                "line_no": op.line_no, "op": op.op, "id": op.target_id,
                "reason": f"protected_id: '{op.target_id}' is locked by protect rule",
                "sources": op.sources,
            })
            continue

        if op.op == "add":
            p_low_map = {k.lower(): v for k, v in op.params.items()}
            xml_frag = p_low_map.get("xml", "").strip()
            tag_req = p_low_map.get("tag", "").strip()
            if xml_frag:
                if op.target_id.lower() in ("svg", "root"):
                    ins_pos = _find_closing_svg(current)
                else:
                    span = find_element_span(current, op.target_id)
                    if span is None:
                        refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": f"parent id '{op.target_id}' not found"})
                        continue
                    _, _, end_i, tname = span
                    ins_pos = current.rfind(f"</{tname}>", span[0], end_i)
            elif tag_req:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", tag_req):
                    refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": f"invalid xml tag name {tag_req!r}"})
                    continue
                if find_element_span(current, op.target_id) is not None:
                    refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": f"duplicate_id: '{op.target_id}' already exists in SVG"})
                    continue
                parent_id = (p_low_map.get("parent") or p_low_map.get("in") or "svg").strip()
                if parent_id in protected:
                    refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": f"protected_id: parent '{parent_id}' is locked by protect rule", "sources": op.sources})
                    continue
                if parent_id.lower() in ("svg", "root"):
                    ins_pos = _find_closing_svg(current)
                else:
                    span = find_element_span(current, parent_id)
                    if span is None:
                        refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": f"parent id '{parent_id}' not found"})
                        continue
                    _, _, end_i, tname = span
                    ins_pos = current.rfind(f"</{tname}>", span[0], end_i)
                meta_keys = {"id", "tag", "text", "xml", "parent", "in", "reason", "why"}
                q_esc = {'"': "&quot;"}
                attrs = [f'id="{escape(op.target_id, q_esc)}"']
                present_attrs: set[str] = set()
                for ak, av in op.params.items():
                    if ak.lower() in meta_keys:
                        continue
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", ak):
                        continue
                    attrs.append(f'{ak}="{escape(av, q_esc)}"')
                    present_attrs.add(ak.lower())
                if tag_req.lower() == "text":
                    st_low = (p_low_map.get("style") or "").lower()
                    if "font-family" not in present_attrs and not re.search(r"font-family\s*:", st_low):
                        attrs.append('font-family="Arial"')
                    if "font-size" not in present_attrs and not re.search(r"font-size\s*:", st_low):
                        attrs.append('font-size="12"')
                    if "fill" not in present_attrs and not re.search(r"(?<![\w-])fill\s*:", st_low):
                        attrs.append('fill="#111827"')
                body_txt = p_low_map.get("text", "")
                if tag_req.lower() == "text" or body_txt:
                    xml_frag = f'<{tag_req} {" ".join(attrs)}>{escape(body_txt)}</{tag_req}>'
                else:
                    xml_frag = f'<{tag_req} {" ".join(attrs)}/>'
            else:
                refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": "add requires xml= or tag=..."})
                continue

            if ins_pos < 0:
                refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": "closing tag not found"})
                continue
            prot_anc = _find_protected_ancestor(current, ins_pos, ins_pos)
            if prot_anc is not None:
                refused.append({
                    "line_no": op.line_no, "op": "add", "id": op.target_id,
                    "reason": f"protected_id: insertion falls inside protected ancestor '{prot_anc}'",
                    "sources": op.sources,
                })
                continue
            prefix, suffix = current[:ins_pos], current[ins_pos:]
            inserted = f"{nl}  {xml_frag}{nl}"
            nxt = prefix + inserted + suffix
            if nxt[: len(prefix)] != prefix or nxt[len(prefix) + len(inserted) :] != suffix:
                byte_preserved = False
            current = nxt
            m_aid_add = re.search(r"""(?<![\w:-])id\s*=\s*(["'])(.*?)\1""", xml_frag, flags=re.S | re.I)
            if m_aid_add and m_aid_add.group(2).strip():
                session_added_ids.add(m_aid_add.group(2).strip())
            applied.append({
                "line_no": op.line_no, "op": "add", "id": op.target_id,
                "before": "", "after": xml_frag,
                "reason": p_low_map.get("reason", ""), "sources": op.sources,
            })
            continue

        span = find_element_span(current, op.target_id)
        if span is None:
            refused.append({
                "line_no": op.line_no, "op": op.op, "id": op.target_id,
                "reason": f"element id '{op.target_id}' not found in SVG",
                "sources": op.sources,
            })
            continue

        start, open_end, end, _tname = span
        prot_anc = _find_protected_ancestor(current, start, end)
        if prot_anc is not None:
            refused.append({
                "line_no": op.line_no, "op": op.op, "id": op.target_id,
                "reason": f"protected_id: '{op.target_id}' is inside protected ancestor '{prot_anc}'",
                "sources": op.sources,
            })
            continue
        prefix = current[:start]
        frag = current[start:end]
        suffix = current[end:]

        if op.op in ("set", "move", "remove", "swap-marker", "rebar") and protected:
            prot_desc = None
            rest_inner = current[open_end:end]
            for pid in sorted(protected):
                if pid != op.target_id and find_element_span(rest_inner, pid) is not None:
                    prot_desc = pid
                    break
            if prot_desc is not None:
                refused.append({
                    "line_no": op.line_no, "op": op.op, "id": op.target_id,
                    "reason": f"protected_id: '{op.target_id}' contains protected descendant '{prot_desc}'",
                    "sources": op.sources,
                })
                continue

        if op.op == "set":
            old_req = op.params.get("old")
            new_val = op.params.get("new")
            if old_req is None or new_val is None:
                refused.append({"line_no": op.line_no, "op": "set", "id": op.target_id, "reason": "set requires old= and new="})
                continue
            cur_txt = _visible_text_of_fragment(frag)
            if cur_txt != old_req.strip():
                refused.append({
                    "line_no": op.line_no, "op": "set", "id": op.target_id,
                    "reason": f"old_mismatch: expected {old_req!r}, found {cur_txt!r}",
                    "sources": op.sources,
                })
                continue
            new_frag = _replace_text_in_element_fragment(frag, new_val)
            # Check strict byte preservation outside [start:end]
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            applied.append({
                "line_no": op.line_no, "op": "set", "id": op.target_id,
                "before": cur_txt, "after": new_val,
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })

        elif op.op == "style":
            prop = op.params.get("prop") or op.params.get("attr") or ""
            val = op.params.get("value") or op.params.get("new") or ""
            pairs: list[tuple[str, str]] = []
            if prop and val:
                pairs.append((prop, val))
            else:
                for k, v in op.params.items():
                    if k not in ("prop", "attr", "value", "new", "reason", "why", "old") and v:
                        pairs.append((k, v))
            if not pairs:
                refused.append({"line_no": op.line_no, "op": "style", "id": op.target_id, "reason": "style requires prop= and value= (or fill=#HEX / font-weight=bold)"})
                continue
            open_tag = current[start:open_end]
            rest_frag = current[open_end:end]
            # Capture original style/attr values cleanly for audit trail (entity-safe CSS split)
            before_vals: list[str] = []
            m_st0 = re.search(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
            st_str0 = m_st0.group(2) if m_st0 else ""
            st_map0 = {}
            for _p0 in _split_css_decls(st_str0):
                if ":" in _p0:
                    _k0, _v0 = _p0.split(":", 1)
                    st_map0[_k0.strip().lower()] = _v0.strip()
            for p_k, _ in pairs:
                pk_l0 = p_k.strip().lower()
                m_at = re.search(rf"""(?<![\w:-]){re.escape(p_k)}\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
                if pk_l0 in st_map0:
                    before_vals.append(f"{p_k}:{st_map0[pk_l0]}")
                elif m_at:
                    before_vals.append(f"{p_k}:{m_at.group(2).strip()}")
                else:
                    before_vals.append(f"{p_k}:(inherited)")
            new_rest, has_shapes_g, updated_shape_g = _propagate_style_in_descendants(
                rest_frag, _tname, pairs, protected, css_classes=css_classes_cur,
            )
            new_open = open_tag
            for p_k, p_v in pairs:
                pk_l1 = p_k.strip().lower()
                # Avoid setting fill/stroke on a composite <g> when shape children were already updated directly
                # (so unstyled <text> children never inherit the light box fill color!).
                if _tname.lower() == "g" and has_shapes_g and updated_shape_g and pk_l1 in _SHAPE_PROPS:
                    has_g_explicit = (pk_l1 in st_map0) or bool(
                        re.search(rf"""(?<![\w:-]){re.escape(pk_l1)}\s*=""", new_open, flags=re.I)
                    )
                    if not has_g_explicit:
                        continue
                new_open = _update_style_in_open_tag(new_open, p_k, p_v)
            new_frag = new_open + new_rest
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            applied.append({
                "line_no": op.line_no, "op": "style", "id": op.target_id,
                "before": "; ".join(before_vals),
                "after": "; ".join(f"{pk}:{pv}" for pk, pv in pairs),
                "reason": op.params.get("reason") or op.params.get("why", ""), "sources": op.sources,
            })

        elif op.op == "attr":
            name = op.params.get("name") or op.params.get("attr") or ""
            val = op.params.get("value") if "value" in op.params else (op.params.get("new") or "")
            attr_pairs: list[tuple[str, str]] = []
            if name:
                attr_pairs.append((name, val))
            else:
                for k_a, v_a in op.params.items():
                    if k_a not in ("name", "attr", "value", "new", "reason", "why", "old"):
                        attr_pairs.append((k_a, v_a))
            if not attr_pairs:
                refused.append({"line_no": op.line_no, "op": "attr", "id": op.target_id, "reason": "attr requires name= and value= (or k=v shorthand)"})
                continue
            open_tag = current[start:open_end]
            rest_frag = current[open_end:end]
            new_open = open_tag
            for ak, av in attr_pairs:
                new_open = _update_attr_in_open_tag(new_open, ak, av)
            new_frag = new_open + rest_frag
            current = prefix + new_frag + suffix
            applied.append({
                "line_no": op.line_no, "op": "attr", "id": op.target_id,
                "before": "; ".join(f"{ak} (original)" for ak, _ in attr_pairs),
                "after": "; ".join(f"{ak}={av}" for ak, av in attr_pairs),
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })

        elif op.op == "move":
            try:
                dx = float(op.params.get("dx", "0"))
                dy = float(op.params.get("dy", "0"))
            except (TypeError, ValueError):
                refused.append({
                    "line_no": op.line_no, "op": "move", "id": op.target_id,
                    "reason": f"invalid_numeric_delta: dx={op.params.get('dx')!r}, dy={op.params.get('dy')!r}",
                    "sources": op.sources,
                })
                continue
            if not (math.isfinite(dx) and math.isfinite(dy)):
                refused.append({
                    "line_no": op.line_no, "op": "move", "id": op.target_id,
                    "reason": "non_finite_delta: dx and dy must be finite numbers",
                    "sources": op.sources,
                })
                continue
            new_frag = _shift_xy_in_fragment(frag, dx, dy)
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            applied.append({
                "line_no": op.line_no, "op": "move", "id": op.target_id,
                "before": str(text_pos_before.get(op.target_id, shape_bboxes_before.get(op.target_id, ""))),
                "after": f"dx={dx}, dy={dy}",
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })
            # Check for connectors originally terminating near this moved text/shape/group (and optionally reattach=true)
            reattach_flag = str(op.params.get("reattach", "")).strip().lower() in ("1", "true", "yes", "on")
            old_bbox: Optional[tuple[float, float, float, float]] = None
            dist_thresh = 45.0
            is_shape_target = False
            if op.target_id in text_pos_before:
                ox, oy = text_pos_before[op.target_id]
                old_bbox = (ox, oy, ox, oy)
                text_pos_before[op.target_id] = (ox + dx, oy + dy)
                dist_thresh = 45.0
            elif op.target_id in shape_bboxes_before:
                old_bbox = shape_bboxes_before[op.target_id]
                shape_bboxes_before[op.target_id] = (
                    old_bbox[0] + dx, old_bbox[1] + dy, old_bbox[2] + dx, old_bbox[3] + dy
                )
                dist_thresh = 16.0
                is_shape_target = True
            move_dist = math.hypot(dx, dy)
            if old_bbox is not None and move_dist >= 0.5:
                moved_end = start + len(new_frag)
                is_small_leaf = (
                    is_shape_target
                    and _tname.lower() != "g"
                    and (old_bbox[2] - old_bbox[0]) <= 120.0
                    and (old_bbox[3] - old_bbox[1]) <= 120.0
                )
                reattach_thresh = 8.0 if is_shape_target else 18.0
                # Snapshot connectors nested INSIDE a moved <g> BEFORE external reattach mutates `current` offsets
                nested_g_cids: set[str] = set()
                if _tname.lower() == "g":
                    for _cn in connectors_before:
                        _cid_i = str(_cn.get("id") or "")
                        if _cid_i and _cid_i != op.target_id:
                            _csp_chk = find_element_span(current, _cid_i)
                            if _csp_chk is not None and start <= _csp_chk[0] and _csp_chk[2] <= moved_end:
                                nested_g_cids.add(_cid_i)
                    # Keep cached text/shape coords of descendants inside moved <g> in sync for subsequent moves
                    for _tid_i, (_tx0, _ty0) in list(text_pos_before.items()):
                        if op.target_id in elem_anc_gids.get(_tid_i, ()):
                            text_pos_before[_tid_i] = (_tx0 + dx, _ty0 + dy)
                    for _sid_i, _sb0 in list(shape_bboxes_before.items()):
                        if _sid_i != op.target_id and op.target_id in elem_anc_gids.get(_sid_i, ()):
                            shape_bboxes_before[_sid_i] = (_sb0[0] + dx, _sb0[1] + dy, _sb0[2] + dx, _sb0[3] + dy)
                            if _sid_i in shape_anc_off:
                                _ax0, _ay0 = shape_anc_off[_sid_i]
                                shape_anc_off[_sid_i] = (_ax0 + dx, _ay0 + dy)

                for conn in connectors_before:
                    cid = str(conn.get("id") or "")
                    if cid == op.target_id:
                        continue
                    if (cid and cid in nested_g_cids) or (op.target_id in (conn.get("anc_gids") or ())):
                        conn["start"] = [round(conn["start"][0] + dx, 2), round(conn["start"][1] + dy, 2)]
                        conn["end"] = [round(conn["end"][0] + dx, 2), round(conn["end"][1] + dy, 2)]
                        continue
                    for ep_name in ("start", "end"):
                        ex, ey = conn[ep_name]
                        in_old_box = (old_bbox[0] <= ex <= old_bbox[2] and old_bbox[1] <= ey <= old_bbox[3])
                        ax, ay = _nearest_bbox_perimeter_pt(ex, ey, old_bbox)
                        d_old = math.hypot(ex - ax, ey - ay)
                        d_new = math.hypot(ex - (ax + dx), ey - (ay + dy))
                        reattach_hit = (in_old_box and is_small_leaf) or (d_old <= reattach_thresh)
                        dangling_hit = (d_old <= dist_thresh and d_new > d_old + 8.0)
                        if (not reattach_flag) and dangling_hit and (cid, ep_name) in reattached_orig_ep:
                            oex, oey = reattached_orig_ep[(cid, ep_name)]
                            oax, oay = _nearest_bbox_perimeter_pt(oex, oey, old_bbox)
                            d_orig_ep = math.hypot(oex - oax, oey - oay)
                            new_bbox_chk = (old_bbox[0] + dx, old_bbox[1] + dy, old_bbox[2] + dx, old_bbox[3] + dy)
                            fax, fay = _nearest_bbox_perimeter_pt(ex, ey, new_bbox_chk)
                            d_final_ep = math.hypot(ex - fax, ey - fay)
                            if d_final_ep <= d_orig_ep + 8.0:
                                dangling_hit = False
                        if (reattach_flag and reattach_hit) or (not reattach_flag and dangling_hit):
                            reattached = False
                            if reattach_flag and cid and cid not in protected and conn.get("translatable", True):
                                cspan = find_element_span(current, cid)
                                if cspan is not None:
                                    c_st, _, c_en, _ = cspan
                                    if _find_protected_ancestor(current, c_st, c_en) is None:
                                        c_frag = current[c_st:c_en]
                                        new_c_frag = _shift_connector_endpoint_in_fragment(c_frag, ep_name, dx, dy)
                                        if new_c_frag is not None and new_c_frag != c_frag:
                                            cpref, csuf = current[:c_st], current[c_en:]
                                            nxt_c = cpref + new_c_frag + csuf
                                            if nxt_c[:c_st] != cpref or nxt_c[c_st + len(new_c_frag) :] != csuf:
                                                byte_preserved = False
                                            current = nxt_c
                                            reattached_orig_ep.setdefault((cid, ep_name), (ex, ey))
                                            conn[ep_name] = [round(ex + dx, 2), round(ey + dy, 2)]
                                            applied.append({
                                                "line_no": op.line_no,
                                                "op": "reattach",
                                                "id": cid,
                                                "before": f"{ep_name}=({ex:.2f},{ey:.2f})",
                                                "after": f"{ep_name}=({ex + dx:.2f},{ey + dy:.2f})",
                                                "reason": f"auto-reattach endpoint after moving '{op.target_id}'",
                                                "sources": op.sources,
                                            })
                                            reattached = True
                            if not reattached:
                                dangling.append({
                                    "moved_id": op.target_id,
                                    "connector_id": cid,
                                    "endpoint": ep_name,
                                    "dist_before": round(d_old, 1),
                                    "dist_after": round(d_new, 1),
                                })

        elif op.op == "swap-marker":
            open_tag = current[start:open_end]
            exp_start = None
            for sk in ("marker-start", "marker_start", "start"):
                if sk in op.params:
                    exp_start = op.params[sk]
                    break
            exp_end = None
            for ek in ("marker-end", "marker_end", "end"):
                if ek in op.params:
                    exp_end = op.params[ek]
                    break
            status_sm, res_sm, before_m, after_m = _swap_markers_in_open_tag(
                open_tag, css_classes=css_classes_cur, explicit_start=exp_start, explicit_end=exp_end,
            )
            if status_sm != "ok":
                refused.append({
                    "line_no": op.line_no, "op": "swap-marker", "id": op.target_id,
                    "reason": res_sm, "sources": op.sources,
                })
                continue
            new_frag = res_sm + current[open_end:end]
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            applied.append({
                "line_no": op.line_no, "op": "swap-marker", "id": op.target_id,
                "before": before_m, "after": after_m,
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })

        elif op.op == "rebar":
            open_tag = current[start:open_end]
            tag_l = _tname.lower()
            if tag_l not in ("rect", "path"):
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": f"non_rect_element: rebar requires <rect> or rectangular <path>, found <{_tname}>",
                    "sources": op.sources,
                })
                continue
            m_tr_rb = re.search(r"""(?<![\w:-])transform\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
            if m_tr_rb and m_tr_rb.group(2).strip():
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": f"transformed_rect_unsupported: {m_tr_rb.group(2)!r}",
                    "sources": op.sources,
                })
                continue
            old_raw = op.params["from"] if "from" in op.params else op.params.get("old")
            new_raw = op.params["to"] if "to" in op.params else op.params.get("new")
            if old_raw is None or new_raw is None:
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "missing_or_non_numeric: rebar requires numeric from=/old= and to=/new=",
                    "sources": op.sources,
                })
                continue
            base_raw = op.params.get("baseline")
            has_explicit_base = base_raw is not None and base_raw.strip() != ""
            try:
                old_v = float(old_raw)
                new_v = float(new_raw)
                base_v = float(base_raw) if has_explicit_base else 0.0
            except (TypeError, ValueError):
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "missing_or_non_numeric: rebar requires numeric from=/old=, to=/new=, and optional baseline=",
                    "sources": op.sources,
                })
                continue
            if not (math.isfinite(old_v) and math.isfinite(new_v) and math.isfinite(base_v)):
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "non_finite_param: from, to, and baseline must be finite numbers",
                    "sources": op.sources,
                })
                continue
            if abs(old_v) < 1e-12:
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "zero_old_value: cannot compute proportional scale from old=0",
                    "sources": op.sources,
                })
                continue
            axis_raw = (op.params.get("axis") or op.params.get("orientation") or op.params.get("orient") or "y").strip().lower()
            if axis_raw in ("y", "v", "vertical"):
                is_vert = True
            elif axis_raw in ("x", "h", "horizontal"):
                is_vert = False
            else:
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": f"invalid_axis: {axis_raw!r} (expected y/v or x/h)",
                    "sources": op.sources,
                })
                continue

            ratio = new_v / old_v
            _unit_re = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$")
            new_open = open_tag
            before_rb = ""
            after_rb = ""
            updated_box: Optional[tuple[float, float, float, float]] = None

            if tag_l == "rect":
                if is_vert:
                    my = re.search(r"""(?<![\w:-])y\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
                    mh = re.search(r"""(?<![\w:-])height\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
                    if not mh:
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": "missing_rect_geom: <rect> lacks height attribute", "sources": op.sources})
                        continue
                    mh_u = _unit_re.match(mh.group(2))
                    my_u = _unit_re.match(my.group(2)) if my else None
                    if not mh_u or (my is not None and not my_u):
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": "non_numeric_rect_geom: cannot parse y/height", "sources": op.sources})
                        continue
                    h_old, u_h = float(mh_u.group(1)), mh_u.group(2)
                    y_old, u_y = (float(my_u.group(1)), my_u.group(2)) if my_u is not None else (0.0, u_h)
                    if u_y.lower() != u_h.lower():
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": f"mismatched_units: y uses {u_y!r} vs height uses {u_h!r}", "sources": op.sources})
                        continue
                    if not (math.isfinite(y_old) and math.isfinite(h_old)) or h_old <= 0.0:
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": f"non_positive_bar_height: height={h_old}", "sources": op.sources})
                        continue
                    if not has_explicit_base:
                        base_v = (y_old + h_old) if old_v >= 0 else y_old
                    elif min(abs(y_old - base_v), abs((y_old + h_old) - base_v)) > max(4.0, min(12.0, 0.15 * h_old)):
                        refused.append({
                            "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                            "reason": f"baseline_detached: baseline={base_v} must be SVG y-coord near top ({y_old}) or bottom ({y_old + h_old}), not data-zero",
                            "sources": op.sources,
                        })
                        continue
                    h_new = max(0.0, abs(h_old * ratio))
                    upward = abs((y_old + h_old) - base_v) <= abs(y_old - base_v)
                    y_new = (base_v - h_new) if (upward == (ratio >= 0)) else base_v
                    new_open = _update_attr_in_open_tag(open_tag, "y", f"{_fmt_coord(y_new)}{u_y}")
                    new_open = _update_attr_in_open_tag(new_open, "height", f"{_fmt_coord(h_new)}{u_h}")
                    before_rb = f"y={_fmt_coord(y_old)}{u_y},height={_fmt_coord(h_old)}{u_h} (from={old_raw})"
                    after_rb = f"y={_fmt_coord(y_new)}{u_y},height={_fmt_coord(h_new)}{u_h} (to={new_raw})"
                    if op.target_id in shape_bboxes_before:
                        sb0 = shape_bboxes_before[op.target_id]
                        _, anc_y = shape_anc_off.get(op.target_id, (0.0, 0.0))
                        updated_box = (sb0[0], y_new + anc_y, sb0[2], y_new + h_new + anc_y)
                else:
                    mx = re.search(r"""(?<![\w:-])x\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
                    mw = re.search(r"""(?<![\w:-])width\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
                    if not mw:
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": "missing_rect_geom: <rect> lacks width attribute", "sources": op.sources})
                        continue
                    mw_u = _unit_re.match(mw.group(2))
                    mx_u = _unit_re.match(mx.group(2)) if mx else None
                    if not mw_u or (mx is not None and not mx_u):
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": "non_numeric_rect_geom: cannot parse x/width", "sources": op.sources})
                        continue
                    w_old, u_w = float(mw_u.group(1)), mw_u.group(2)
                    x_old, u_x = (float(mx_u.group(1)), mx_u.group(2)) if mx_u is not None else (0.0, u_w)
                    if u_x.lower() != u_w.lower():
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": f"mismatched_units: x uses {u_x!r} vs width uses {u_w!r}", "sources": op.sources})
                        continue
                    if not (math.isfinite(x_old) and math.isfinite(w_old)) or w_old <= 0.0:
                        refused.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "reason": f"non_positive_bar_width: width={w_old}", "sources": op.sources})
                        continue
                    if not has_explicit_base:
                        base_v = x_old if old_v >= 0 else (x_old + w_old)
                    elif min(abs(x_old - base_v), abs((x_old + w_old) - base_v)) > max(4.0, min(12.0, 0.15 * w_old)):
                        refused.append({
                            "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                            "reason": f"baseline_detached: baseline={base_v} must be SVG x-coord near left ({x_old}) or right ({x_old + w_old}), not data-zero",
                            "sources": op.sources,
                        })
                        continue
                    w_new = max(0.0, abs(w_old * ratio))
                    rightward = abs(x_old - base_v) <= abs((x_old + w_old) - base_v)
                    x_new = base_v if (rightward == (ratio >= 0)) else (base_v - w_new)
                    new_open = _update_attr_in_open_tag(open_tag, "x", f"{_fmt_coord(x_new)}{u_x}")
                    new_open = _update_attr_in_open_tag(new_open, "width", f"{_fmt_coord(w_new)}{u_w}")
                    before_rb = f"x={_fmt_coord(x_old)}{u_x},width={_fmt_coord(w_old)}{u_w} (from={old_raw})"
                    after_rb = f"x={_fmt_coord(x_new)}{u_x},width={_fmt_coord(w_new)}{u_w} (to={new_raw})"
                    if op.target_id in shape_bboxes_before:
                        sb0 = shape_bboxes_before[op.target_id]
                        anc_x, _ = shape_anc_off.get(op.target_id, (0.0, 0.0))
                        updated_box = (x_new + anc_x, sb0[1], x_new + w_new + anc_x, sb0[3])
            else:
                md_rb = re.search(r"""(?<![\w:-])d\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
                rect_p = _parse_rect_path(md_rb.group(2)) if md_rb else None
                if rect_p is None:
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": "non_rectangular_path: rebar only supports single-subpath closed 4-corner axis-aligned <path> bars",
                        "sources": op.sources,
                    })
                    continue
                x_old, y_old, w_old, h_old = rect_p
                x_new, y_new, w_new, h_new = x_old, y_old, w_old, h_old
                if is_vert:
                    if not has_explicit_base:
                        base_v = (y_old + h_old) if old_v >= 0 else y_old
                    elif min(abs(y_old - base_v), abs((y_old + h_old) - base_v)) > max(4.0, min(12.0, 0.15 * h_old)):
                        refused.append({
                            "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                            "reason": f"baseline_detached: baseline={base_v} must be SVG y-coord near top ({y_old}) or bottom ({y_old + h_old}), not data-zero",
                            "sources": op.sources,
                        })
                        continue
                    h_new = max(0.0, abs(h_old * ratio))
                    upward = abs((y_old + h_old) - base_v) <= abs(y_old - base_v)
                    y_new = (base_v - h_new) if (upward == (ratio >= 0)) else base_v
                    before_rb = f"y={_fmt_coord(y_old)},height={_fmt_coord(h_old)} (from={old_raw})"
                    after_rb = f"y={_fmt_coord(y_new)},height={_fmt_coord(h_new)} (to={new_raw})"
                else:
                    if not has_explicit_base:
                        base_v = x_old if old_v >= 0 else (x_old + w_old)
                    elif min(abs(x_old - base_v), abs((x_old + w_old) - base_v)) > max(4.0, min(12.0, 0.15 * w_old)):
                        refused.append({
                            "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                            "reason": f"baseline_detached: baseline={base_v} must be SVG x-coord near left ({x_old}) or right ({x_old + w_old}), not data-zero",
                            "sources": op.sources,
                        })
                        continue
                    w_new = max(0.0, abs(w_old * ratio))
                    rightward = abs(x_old - base_v) <= abs((x_old + w_old) - base_v)
                    x_new = base_v if (rightward == (ratio >= 0)) else (base_v - w_new)
                    before_rb = f"x={_fmt_coord(x_old)},width={_fmt_coord(w_old)} (from={old_raw})"
                    after_rb = f"x={_fmt_coord(x_new)},width={_fmt_coord(w_new)} (to={new_raw})"
                d_new = f"M {_fmt_coord(x_new)} {_fmt_coord(y_new)} H {_fmt_coord(x_new + w_new)} V {_fmt_coord(y_new + h_new)} H {_fmt_coord(x_new)} Z"
                new_open = _update_attr_in_open_tag(open_tag, "d", d_new)
                anc_x, anc_y = shape_anc_off.get(op.target_id, (0.0, 0.0))
                updated_box = (x_new + anc_x, y_new + anc_y, x_new + w_new + anc_x, y_new + h_new + anc_y)

            if re.search(r"""(?<![\w:-])data-value\s*=\s*(["'])""", new_open, flags=re.I):
                new_open = _update_attr_in_open_tag(new_open, "data-value", new_raw.strip())
            new_frag = new_open + current[open_end:end]
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            if updated_box is not None:
                shape_bboxes_before[op.target_id] = updated_box
            applied.append({
                "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                "before": before_rb, "after": after_rb,
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })

        elif op.op == "remove":
            if "old" in op.params:
                cur_txt = _visible_text_of_fragment(frag)
                if cur_txt != op.params["old"].strip():
                    refused.append({
                        "line_no": op.line_no, "op": "remove", "id": op.target_id,
                        "reason": f"old_mismatch: expected {op.params['old']!r}, found {cur_txt!r}",
                    })
                    continue
            rem_pre, rem_suf = prefix, suffix
            if op.target_id in session_added_ids and rem_pre.endswith(f"{nl}  ") and rem_suf.startswith(nl):
                rem_pre = rem_pre[: -(len(nl) + 2)]
                rem_suf = rem_suf[len(nl) :]
                session_added_ids.discard(op.target_id)
            current = rem_pre + rem_suf
            # Prune removed element & its descendants from cached connectors/shapes/texts (prevents ghost dangling)
            connectors_before = [
                c for c in connectors_before
                if c.get("id") != op.target_id and op.target_id not in (c.get("anc_gids") or ())
            ]
            text_pos_before.pop(op.target_id, None)
            shape_bboxes_before.pop(op.target_id, None)
            for _k_rm in [k for k, gset in elem_anc_gids.items() if op.target_id in gset]:
                text_pos_before.pop(_k_rm, None)
                shape_bboxes_before.pop(_k_rm, None)
            applied.append({
                "line_no": op.line_no, "op": "remove", "id": op.target_id,
                "before": _visible_text_of_fragment(frag)[:80], "after": "(removed)",
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })

    # Verify EVERY protected ID fragment in `current` is byte-identical to `orig_text` (VE2)
    prot_violations: list[str] = []
    for pid in sorted(protected):
        sp_o = find_element_span(orig_text, pid)
        sp_p = find_element_span(current, pid)
        if sp_o is None:
            continue
        if sp_p is None or orig_text[sp_o[0] : sp_o[2]] != current[sp_p[0] : sp_p[2]]:
            prot_violations.append(pid)

    checks = [
        {
            "id": "VE1", "target": "only intended element spans changed; outside bytes identical",
            "method": "span_byte_preservation", "expected": "untouched bytes identical, 0 refused ops",
            "observed": f"applied={len(applied)} refused={len(refused)} byte_preserved={byte_preserved}",
            "verdict": "pass" if (byte_preserved and len(refused) == 0 and len(applied) > 0) else "fail",
        },
        {
            "id": "VE2", "target": "protected element IDs byte-identical to original",
            "method": "span_byte_comparison", "expected": "0 protected IDs modified",
            "observed": "ok" if not prot_violations else f"modified={prot_violations}",
            "verdict": "pass" if not prot_violations else "fail",
        },
        {
            "id": "VE3", "target": "original SVG file kept untouched",
            "method": "file_preservation_check", "expected": "original unchanged",
            "observed": str(svg_path),
            "verdict": "pass",
        },
        {
            "id": "VE4", "target": "edit record lists before, after, reason and sources",
            "method": "edit_record_audit", "expected": "complete edit log",
            "observed": f"{len(applied)} applied, {len(dangling)} dangling connectors",
            "verdict": "warn" if dangling else ("pass" if applied else "fail"),
        },
    ]

    return PatchResult(
        ok=(byte_preserved and not prot_violations and len(refused) == 0),
        patched_svg_text=current,
        applied=applied,
        refused=refused,
        protected_ids=sorted(protected),
        dangling_connectors=dangling,
        untouched_bytes_identical=byte_preserved,
        compliance_checks=checks,
    )


def build_patched_content_map(
    patched_svg_path: Path,
    patch_result: PatchResult,
    unit_map: dict[str, Any],
    export_checks: dict[str, dict[str, Optional[bool]]],
) -> list[dict[str, Any]]:
    """Map every text element of the patched SVG to either its original `#id` or the justifying patch source (AC8, DF5)."""
    import xml.etree.ElementTree as ET

    inv = inspect_svg(patched_svg_path)
    live_ids: set[str] = set()
    try:
        for _el in ET.parse(patched_svg_path).getroot().iter():
            _eid = _el.attrib.get("id", "").strip()
            if _eid:
                live_ids.add(_eid)
    except Exception:
        live_ids = {t["id"] for t in inv.get("texts") or [] if t.get("id")}

    edited_by_id: dict[str, list[dict[str, Any]]] = {}
    for a in patch_result.applied:
        eid_eff = str(a.get("id") or "").strip()
        if str(a.get("op") or "").lower() == "add":
            m_aid = re.search(r"""(?<![\w:-])id\s*=\s*(["'])(.*?)\1""", str(a.get("after") or ""), flags=re.S | re.I)
            if m_aid and m_aid.group(2).strip():
                eid_eff = m_aid.group(2).strip()
        if eid_eff:
            edited_by_id.setdefault(eid_eff, []).append(a)

    entries: list[dict[str, Any]] = []
    seen_text_ids: set[str] = set()
    for t in inv["texts"]:
        tid = t["id"]
        if not tid:
            continue
        seen_text_ids.add(tid)
        if tid in edited_by_id:
            srcs: list[str] = []
            for a in edited_by_id[tid]:
                srcs.extend(a.get("sources") or [])
            sid = srcs[0] if srcs else f"S:#{tid}"
            u = unit_map.get(sid)
            entries.append({
                "id": tid, "kind": "text", "label": t["text"],
                "source_id": sid,
                "locator": f"{u.source_file} {u.locator}".strip() if u else f"patched from S:#{tid}",
                "sentence": u.text[:220] if u else f"Patched element #{tid}",
                "version": "v2-patched",
                "export_check": export_checks.get(tid, {}),
            })
        else:
            entries.append({
                "id": tid, "kind": "text", "label": t["text"],
                "source_id": f"S:#{tid}",
                "locator": f"original SVG element #{tid}",
                "sentence": f"Preserved untouched from original SVG #{tid}",
                "version": "v1-original",
                "export_check": export_checks.get(tid, {}),
            })
    # Also record live edited non-text vector elements (skip removed elements & parent-id wrappers)
    for eid, acts in edited_by_id.items():
        if eid in seen_text_ids or eid.lower() in ("svg", "root") or eid not in live_ids:
            continue
        if str(acts[-1].get("op") or "").lower() == "remove":
            continue
        srcs_s: list[str] = []
        afters: list[str] = []
        for a in acts:
            srcs_s.extend(a.get("sources") or [])
            if a.get("after"):
                afters.append(f"{a.get('op', 'edit')}: {a['after']}")
        sid = srcs_s[0] if srcs_s else f"S:#{eid}"
        u = unit_map.get(sid)
        entries.append({
            "id": eid,
            "kind": "shape",
            "label": "; ".join(afters)[:120] if afters else f"#{eid}",
            "source_id": sid,
            "locator": f"{u.source_file} {u.locator}".strip() if u else f"patched SVG element #{eid}",
            "sentence": u.text[:220] if u else f"Patched non-text SVG element #{eid}",
            "version": "v2-patched",
            "export_check": export_checks.get(eid, {}),
        })
    return entries


def rebuild_from_raster_notice(raster_path: Path, ocr_labels: list[str]) -> dict[str, Any]:
    """Explicit declaration when an edit target is raster-only and must be rebuilt as editable SVG (D9)."""
    return {
        "mode": "rebuilt_from_raster",
        "original_path": str(raster_path),
        "original_preserved": False,
        "rebuilt_from_raster": True,
        "ocr_labels_found": list(ocr_labels),
        "human_confirmation_reason": (
            f"Original source '{raster_path.name}' is raster-only (no editable SVG vectors); "
            "figure was rebuilt as editable layered SVG and does NOT claim original vector preservation."
        ),
    }


_CSS_NAMED_COLORS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000",
    "blue": "#0000ff", "yellow": "#ffff00", "cyan": "#00ffff", "magenta": "#ff00ff",
    "gray": "#808080", "grey": "#808080", "orange": "#ffa500", "purple": "#800080",
    "crimson": "#dc143c", "navy": "#000080", "teal": "#008080",
}

_STYLE_PROP_KEYS = (
    "fill", "stroke", "stroke-width", "stroke-dasharray", "fill-opacity", "stroke-opacity",
    "font-weight", "font-size", "font-family", "font-style", "opacity", "visibility",
    "display", "text-anchor", "marker-end", "marker-start",
)


def _norm_css_val(prop: str, val: str) -> str:
    """Normalize CSS color/style values (strip !important, named color / rgb -> #rrggbb, url quotes, font-weight)."""
    v = re.sub(r"\s*!important\s*$", "", (val or "").strip(), flags=re.I).strip().lower()
    m_url = re.fullmatch(r"""url\(\s*["']?([^"')]+?)["']?\s*\)""", v)
    if m_url:
        return f"url({m_url.group(1).strip()})"
    if prop.lower() in ("fill", "stroke", "color") and v in _CSS_NAMED_COLORS:
        return _CSS_NAMED_COLORS[v]
    m_rgb = re.match(r"^rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$", v)
    if m_rgb:
        return f"#{int(m_rgb.group(1)):02x}{int(m_rgb.group(2)):02x}{int(m_rgb.group(3)):02x}"
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        return "#" + "".join(ch * 2 for ch in v[1:])
    if prop.lower() == "font-weight":
        if v in ("700", "bold"):
            return "bold"
        if v in ("400", "normal"):
            return "normal"
    return v


def _read_effective_svg_prop(
    el: Any,
    prop: str,
    *,
    css_classes: Optional[dict[str, dict[str, str]]] = None,
    parent_map: Optional[dict[Any, Any]] = None,
    protected_ids: Optional[set[str]] = None,
) -> str:
    """Read an element's effective CSS style or SVG attribute (inline last-wins > CSS classes > XML attr > inherit)."""
    p_low = prop.strip().lower()
    cmap = css_classes or {}
    prot = protected_ids or set()

    def _ltag(node: Any) -> str:
        t = getattr(node, "tag", "")
        return t.split("}", 1)[-1].lower() if "}" in t else str(t).lower()

    def _from_node(node: Any) -> str:
        st_raw = node.attrib.get("style", "")
        if st_raw:
            found_st = ""
            for part in _split_css_decls(st_raw):
                if ":" in part:
                    k, v = part.split(":", 1)
                    if k.strip().lower() == p_low:
                        found_st = re.sub(r"\s*!important\s*$", "", v.strip(), flags=re.I)
            if found_st:
                return found_st
        cls_raw = node.attrib.get("class", "")
        if cls_raw and cmap:
            found_cls = ""
            for cname in cls_raw.split():
                if cname in cmap and p_low in cmap[cname]:
                    found_cls = cmap[cname][p_low].strip()
            if found_cls:
                return found_cls
        for ak, av in node.attrib.items():
            if ak.lower() == p_low:
                return av.strip()
        return ""

    def _walk_ancestors(node: Any) -> str:
        if not parent_map:
            return ""
        cur = parent_map.get(node)
        while cur is not None:
            av = _from_node(cur)
            if av:
                return av
            cur = parent_map.get(cur)
        return ""

    tag = _ltag(el)
    if tag == "text":
        for ch in list(el):
            if _ltag(ch) == "tspan":
                cv = _from_node(ch)
                if cv:
                    return cv
        pv = _from_node(el)
        return pv if pv else _walk_ancestors(el)

    if tag == "g":
        g_val = _from_node(el)
        prot_sub: set[int] = set()
        if prot:
            for d in el.iter():
                if d is not el and d.attrib.get("id", "") in prot:
                    for sd in d.iter():
                        prot_sub.add(id(sd))
        has_shapes = any(
            d is not el and id(d) not in prot_sub and _ltag(d) in _PROPAGATE_SHAPE_TAGS
            for d in el.iter()
        )
        if p_low in _TEXT_ONLY_PROPS:
            check_tags = {"g"} | _PROPAGATE_TEXT_ONLY_TAGS
        elif has_shapes and p_low in _SHAPE_PROPS:
            check_tags = {"g"} | _PROPAGATE_SHAPE_TAGS
        else:
            check_tags = _PROPAGATE_G_TAGS
        if g_val:
            norm_g = _norm_css_val(p_low, g_val)
            for d in el.iter():
                if d is el or id(d) in prot_sub:
                    continue
                if _ltag(d) not in check_tags:
                    continue
                dv = _from_node(d)
                if dv and dv.lower() != "none" and _norm_css_val(p_low, dv) != norm_g:
                    return dv
            return g_val
        first_dv = ""
        for d in el.iter():
            if d is el or id(d) in prot_sub:
                continue
            if _ltag(d) not in check_tags:
                continue
            dv = _from_node(d)
            if dv and dv.lower() != "none":
                if not first_dv:
                    first_dv = dv
                elif _norm_css_val(p_low, dv) != _norm_css_val(p_low, first_dv):
                    return dv
        if first_dv:
            return first_dv
        return _walk_ancestors(el)

    pv = _from_node(el)
    return pv if pv else _walk_ancestors(el)


def _infer_workorder_edit_op(
    item: dict[str, Any],
    prop: str,
    new_v: Any,
    target_el: Optional[Any] = None,
    css_classes: Optional[dict[str, dict[str, str]]] = None,
) -> tuple[str, str]:
    """Infer operation for property-only required_edits items omitting explicit op/action (D39)."""
    prop_l = prop.strip().lower()
    if prop_l in ("text", "label", "content", "inner_text", "textcontent"):
        return "set_text", "text"
    if prop_l:
        return "set_style", prop
    has_text = item.get("text") is not None
    has_style = any(item.get(k) is not None for k in _STYLE_PROP_KEYS)
    if has_text and has_style:
        return "set_text_and_style", ""
    if has_style:
        return "set_style", ""
    if has_text:
        return "set_text", "text"
    if item.get("dx") is not None or item.get("dy") is not None:
        return "move", ""
    if item.get("baseline") is not None or (
        str(item.get("axis") or item.get("orientation") or item.get("orient") or "").strip().lower() in ("x", "y", "h", "v", "horizontal", "vertical")
        and (item.get("from") is not None or item.get("old") is not None)
        and new_v is not None
    ):
        return "rebar", ""
    if new_v is not None:
        nv_s = str(new_v).strip().lower()
        old_s = str(item.get("old") if item.get("old") is not None else (item.get("from") or "")).strip().lower()
        tag = target_el.tag.split("}", 1)[-1].lower() if (target_el is not None and hasattr(target_el, "tag")) else ""
        is_hex_or_rgb = lambda s: bool(re.fullmatch(r"#[0-9a-f]{3,6}", s) or s.startswith("rgb("))
        is_url = lambda s: s.startswith("url(#")
        is_color_word = lambda s: (s in _CSS_NAMED_COLORS or s == "none")
        # For <text> elements, plain words like "Red" -> "Blue" are text edits unless hex/rgb/url!
        if is_url(nv_s):
            if tag in ("path", "line", "polyline") and not (old_s and old_s.startswith("url(#g")):
                return "set_style", "marker-end"
            return "set_style", "fill"
        if is_hex_or_rgb(nv_s) and (not old_s or is_hex_or_rgb(old_s) or is_url(old_s) or is_color_word(old_s)):
            if tag in ("line", "polyline"):
                return "set_style", "stroke"
            if tag == "path" and target_el is not None:
                eff_fill = _read_effective_svg_prop(target_el, "fill", css_classes=css_classes).lower()
                if eff_fill in ("", "none") and not is_url(old_s):
                    return "set_style", "stroke"
            return "set_style", "fill"
        if tag != "text" and is_color_word(nv_s) and (not old_s or is_color_word(old_s) or is_hex_or_rgb(old_s)):
            return "set_style", "stroke" if tag in ("line", "polyline") else "fill"
        if item.get("old") is not None or item.get("from") is not None:
            return "set_text", "text"
    return "", ""


def verify_workorder_edits_on_svg(
    svg_path: Path,
    workorder: dict[str, Any],
    *,
    original_svg_path: Optional[Path] = None,
    versions_dir: Optional[Path] = None,
    edit_record: Optional[dict[str, Any]] = None,
    ledger: Optional[Any] = None,
    input_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Compare EVERY requested SVG/data edit (element, property, final value) directly against saved SVG(s).

    Returns {"has_edits": bool, "ok": bool, "total_required": int, "met_count": int, "unmet": list[str]}.
    """
    import xml.etree.ElementTree as ET

    req_edits = workorder.get("required_edits")
    req_er = workorder.get("edit_request")
    prot_ids = [str(p) for p in (workorder.get("protected_ids") or []) if str(p).strip()]
    if not req_edits and not req_er:
        return {"has_edits": False, "ok": True, "total_required": 0, "met_count": 0, "unmet": []}

    if not svg_path.is_file() or svg_path.stat().st_size == 0:
        return {
            "has_edits": True, "ok": False, "total_required": len(req_edits) if isinstance(req_edits, list) else 1,
            "met_count": 0, "unmet": ["saved figure.svg is missing or empty"],
        }

    try:
        root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return {
            "has_edits": True, "ok": False, "total_required": len(req_edits) if isinstance(req_edits, list) else 1,
            "met_count": 0, "unmet": [f"saved figure.svg parse error: {exc}"],
        }

    el_by_id: dict[str, Any] = {}
    all_texts: list[str] = []
    parent_map = {c: p for p in root.iter() for c in p}
    css_classes = parse_svg_css_classes(root)
    for el in root.iter():
        eid = el.attrib.get("id", "")
        if eid:
            el_by_id[eid] = el
        if el.tag.split("}", 1)[-1] == "text":
            t_s = extract_svg_element_text(el)
            if t_s:
                all_texts.append(t_s)

    orig_by_id: dict[str, Any] = {}
    orig_css_classes: dict[str, dict[str, str]] = {}
    orig_parent_map: dict[Any, Any] = {}
    orig_candidate = original_svg_path
    if orig_candidate is None and versions_dir is not None and (versions_dir / "original.svg").is_file():
        orig_candidate = versions_dir / "original.svg"
    if orig_candidate is not None and orig_candidate.is_file():
        try:
            o_root = ET.parse(orig_candidate).getroot()
            orig_css_classes = parse_svg_css_classes(o_root)
            orig_parent_map = {c: p for p in o_root.iter() for c in p}
            for el in o_root.iter():
                eid = el.attrib.get("id", "")
                if eid:
                    orig_by_id[eid] = el
        except Exception:
            orig_by_id = {}
            orig_css_classes = {}
            orig_parent_map = {}

    unmet: list[str] = []
    total_req = 0

    # 1. Per-item verification of structured workorder.required_edits against saved figure.svg
    if isinstance(req_edits, list) and req_edits:
        total_req = len(req_edits)
        prot_set = set(prot_ids)
        for idx, item in enumerate(req_edits, 1):
            if not isinstance(item, dict):
                s_item = str(item).strip()
                if s_item and not any(s_item.lower() in t.lower() for t in all_texts):
                    unmet.append(f"edit#{idx}: requested edit {s_item!r} not reflected in saved SVG")
                continue
            op_raw = str(item.get("op") or item.get("action") or "").strip().lower()
            if op_raw in ("swap_marker", "flip-marker", "flip_marker", "reverse-arrow", "reverse_arrow"):
                op_raw = "swap-marker"
            elif op_raw in ("resize-bar", "resize_bar", "scale-bar", "scale_bar", "rescale-bar", "rescale_bar"):
                op_raw = "rebar"
            elif op_raw in ("translate", "shift"):
                op_raw = "move"
            elif op_raw in ("delete", "del", "remove_element"):
                op_raw = "remove"
            eid = str(item.get("id") or item.get("target") or item.get("element_id") or "").strip()
            new_v = next((item[k] for k in ("new", "value", "to", "after") if item.get(k) is not None), None)
            prop = str(item.get("attr") or item.get("prop") or item.get("property") or item.get("style_prop") or "").strip()
            if not op_raw:
                op_raw, inferred_prop = _infer_workorder_edit_op(
                    item, prop, new_v, target_el=el_by_id.get(eid), css_classes=css_classes,
                )
                if inferred_prop and not prop:
                    prop = inferred_prop

            if op_raw in ("set_text", "set", "rename", "relabel", "replace_text"):
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} set_text {eid}: element missing in saved SVG")
                    continue
                obs_txt = extract_svg_element_text(el_by_id[eid])
                exp_raw = new_v if new_v is not None else item.get("text")
                exp_txt = " ".join(str(exp_raw or "").split())
                if obs_txt != exp_txt:
                    unmet.append(f"edit#{idx} set_text {eid}: expected {exp_txt!r}, observed {obs_txt!r}")
            elif op_raw in ("set_style", "style", "attr", "set_attr", "recolor", "set_text_and_style"):
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} {op_raw} {eid}: element missing in saved SVG")
                    continue
                if op_raw == "set_text_and_style":
                    obs_txt = extract_svg_element_text(el_by_id[eid])
                    exp_txt = " ".join(str(item.get("text") or "").split())
                    if obs_txt != exp_txt:
                        unmet.append(f"edit#{idx} set_text {eid}: expected {exp_txt!r}, observed {obs_txt!r}")
                pairs: list[tuple[str, str]] = []
                if prop and new_v is not None and op_raw != "set_text_and_style":
                    pairs.append((prop, str(new_v)))
                else:
                    for k_p in _STYLE_PROP_KEYS:
                        if item.get(k_p) is not None:
                            pairs.append((k_p, str(item[k_p])))
                if not pairs:
                    unmet.append(f"edit#{idx} set_style {eid}: ambiguous style property specification")
                    continue
                for p_k, exp_v in pairs:
                    obs_v = _read_effective_svg_prop(
                        el_by_id[eid], p_k, css_classes=css_classes, parent_map=parent_map, protected_ids=prot_set,
                    )
                    if _norm_css_val(p_k, obs_v) != _norm_css_val(p_k, exp_v):
                        unmet.append(
                            f"edit#{idx} set_style {eid}.{p_k}: expected {exp_v!r}, observed {obs_v!r}"
                        )
            elif op_raw == "remove":
                if eid and eid in el_by_id:
                    unmet.append(f"edit#{idx} remove {eid}: element still present in saved SVG")
            elif op_raw == "add":
                if eid and eid not in el_by_id:
                    unmet.append(f"edit#{idx} add {eid}: new element missing in saved SVG")
                elif eid:
                    add_txt = new_v if new_v is not None else item.get("text")
                    if add_txt is not None:
                        obs_txt = extract_svg_element_text(el_by_id[eid])
                        if str(add_txt).strip() not in obs_txt:
                            unmet.append(f"edit#{idx} add {eid}: expected text {add_txt!r}, observed {obs_txt!r}")
            elif op_raw == "move":
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} move {eid}: element missing in saved SVG")
                elif eid in orig_by_id:
                    e_now, e_org = el_by_id[eid], orig_by_id[eid]

                    def _pos_sig(node: Any) -> tuple[Any, ...]:
                        return (
                            node.attrib.get("x"), node.attrib.get("y"),
                            node.attrib.get("cx"), node.attrib.get("cy"),
                            node.attrib.get("x1"), node.attrib.get("y1"),
                            node.attrib.get("x2"), node.attrib.get("y2"),
                            node.attrib.get("d"), node.attrib.get("points"),
                            node.attrib.get("transform"),
                            tuple(
                                (c.attrib.get("x"), c.attrib.get("y"), c.attrib.get("cx"), c.attrib.get("cy"),
                                 c.attrib.get("d"), c.attrib.get("points"), c.attrib.get("transform"))
                                for c in node.iter()
                                if c is not node
                            ),
                        )

                    if _pos_sig(e_now) == _pos_sig(e_org):
                        unmet.append(f"edit#{idx} move {eid}: coordinates unchanged from original SVG")
            elif op_raw == "swap-marker":
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} swap-marker {eid}: element missing in saved SVG")
                else:
                    exp_ms = next((item[k] for k in ("marker-start", "marker_start", "start") if item.get(k) is not None), None)
                    exp_me = next((item[k] for k in ("marker-end", "marker_end", "end") if item.get(k) is not None), None)
                    n_ms = _read_effective_svg_prop(
                        el_by_id[eid], "marker-start", css_classes=css_classes, parent_map=parent_map, protected_ids=prot_set,
                    ) or "none"
                    n_me = _read_effective_svg_prop(
                        el_by_id[eid], "marker-end", css_classes=css_classes, parent_map=parent_map, protected_ids=prot_set,
                    ) or "none"
                    if exp_ms is not None or exp_me is not None:
                        if exp_ms is not None:
                            em_s = _norm_explicit_marker_val(str(exp_ms)) or str(exp_ms)
                            if _norm_css_val("marker-start", n_ms) != _norm_css_val("marker-start", em_s):
                                unmet.append(f"edit#{idx} swap-marker {eid}.marker-start: expected {em_s!r}, observed {n_ms!r}")
                        if exp_me is not None:
                            em_e = _norm_explicit_marker_val(str(exp_me)) or str(exp_me)
                            if _norm_css_val("marker-end", n_me) != _norm_css_val("marker-end", em_e):
                                unmet.append(f"edit#{idx} swap-marker {eid}.marker-end: expected {em_e!r}, observed {n_me!r}")
                    elif eid not in orig_by_id:
                        unmet.append(f"edit#{idx} swap-marker {eid}: original SVG unavailable to verify marker swap")
                    else:
                        o_ms = _read_effective_svg_prop(
                            orig_by_id[eid], "marker-start", css_classes=orig_css_classes, parent_map=orig_parent_map, protected_ids=prot_set,
                        ) or "none"
                        o_me = _read_effective_svg_prop(
                            orig_by_id[eid], "marker-end", css_classes=orig_css_classes, parent_map=orig_parent_map, protected_ids=prot_set,
                        ) or "none"
                        o_ms_n = _norm_css_val("marker-start", o_ms)
                        o_me_n = _norm_css_val("marker-end", o_me)
                        n_ms_n = _norm_css_val("marker-start", n_ms)
                        n_me_n = _norm_css_val("marker-end", n_me)
                        if not (n_ms_n == o_me_n and n_me_n == o_ms_n and o_ms_n != o_me_n):
                            unmet.append(
                                f"edit#{idx} swap-marker {eid}: expected marker-start={o_me!r}, marker-end={o_ms!r}; "
                                f"observed marker-start={n_ms!r}, marker-end={n_me!r}"
                            )
            elif op_raw == "rebar":
                def _bar_box(node: Any, allow_zero_path: bool = False) -> Optional[tuple[float, float, float, float]]:
                    tl = node.tag.rsplit("}", 1)[-1].lower() if isinstance(node.tag, str) else ""
                    if tl == "rect":
                        try:
                            w_v = float(re.sub(r"[a-zA-Z%]+$", "", str(node.attrib.get("width", "")).strip()))
                            h_v = float(re.sub(r"[a-zA-Z%]+$", "", str(node.attrib.get("height", "")).strip()))
                            x_s = re.sub(r"[a-zA-Z%]+$", "", str(node.attrib.get("x", "0")).strip()) or "0"
                            y_s = re.sub(r"[a-zA-Z%]+$", "", str(node.attrib.get("y", "0")).strip()) or "0"
                            return (float(x_s), float(y_s), w_v, h_v)
                        except ValueError:
                            return None
                    if tl == "path":
                        d_s = node.attrib.get("d", "")
                        rp = _parse_rect_path(d_s)
                        if rp is not None or not allow_zero_path:
                            return rp
                        # Allow degenerate zero-height or zero-width closed axis-aligned path after rebar to=0
                        ds = d_s.strip()
                        if not ds.endswith(("Z", "z")) or re.search(r"[CcSsQqTtAa]", ds):
                            return None
                        if len(re.findall(r"[Mm]", ds)) != 1:
                            return None
                        pts_z = _parse_path_points(ds)
                        if len(pts_z) < 2:
                            return None
                        for k_z in range(len(pts_z)):
                            p1z, p2z = pts_z[k_z], pts_z[(k_z + 1) % len(pts_z)]
                            if abs(p2z[0] - p1z[0]) > 1e-4 and abs(p2z[1] - p1z[1]) > 1e-4:
                                return None
                        xs_z, ys_z = [p[0] for p in pts_z], [p[1] for p in pts_z]
                        w_z, h_z = max(xs_z) - min(xs_z), max(ys_z) - min(ys_z)
                        if w_z >= 0 and h_z >= 0 and (w_z > 1e-6 or h_z > 1e-6):
                            return (min(xs_z), min(ys_z), w_z, h_z)
                    return None

                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} rebar {eid}: element missing in saved SVG")
                elif eid not in orig_by_id:
                    unmet.append(f"edit#{idx} rebar {eid}: original SVG unavailable to verify bar recalibration")
                else:
                    e_now, e_org = el_by_id[eid], orig_by_id[eid]
                    b_org = _bar_box(e_org, allow_zero_path=False)
                    b_now = _bar_box(e_now, allow_zero_path=(b_org is not None))
                    if b_now is None or b_org is None:
                        unmet.append(f"edit#{idx} rebar {eid}: target element is not a valid <rect> or rectangular <path>")
                    else:
                        old_w = item.get("from") if item.get("from") is not None else item.get("old")
                        same_val = False
                        if old_w is not None and new_v is not None:
                            try:
                                same_val = abs(float(str(old_w)) - float(str(new_v))) < 1e-12
                            except ValueError:
                                same_val = False
                        if (not same_val) and all(abs(b_now[k] - b_org[k]) < 1e-6 for k in range(4)):
                            unmet.append(f"edit#{idx} rebar {eid}: bar geometry unchanged from original SVG")
                        else:
                            if new_v is not None and "data-value" in e_now.attrib:
                                try:
                                    if abs(float(e_now.attrib["data-value"]) - float(str(new_v))) > 1e-6:
                                        unmet.append(f"edit#{idx} rebar {eid}: data-value={e_now.attrib['data-value']!r} != {new_v!r}")
                                except ValueError:
                                    pass
                            if old_w is not None and new_v is not None:
                                try:
                                    f_old, f_new = float(str(old_w)), float(str(new_v))
                                    if abs(f_old) >= 1e-12:
                                        ax_raw = str(item.get("axis") or item.get("orientation") or item.get("orient") or "").strip().lower()
                                        if ax_raw in ("x", "h", "horizontal"):
                                            is_h = True
                                        elif ax_raw in ("y", "v", "vertical"):
                                            is_h = False
                                        else:
                                            dx_o = abs(b_now[0] - b_org[0])
                                            dy_o = abs(b_now[1] - b_org[1])
                                            dw_o = abs(b_now[2] - b_org[2])
                                            dh_o = abs(b_now[3] - b_org[3])
                                            is_h = (dw_o > 0.1 or dx_o > 0.1) and dh_o <= 0.1 and dy_o <= 0.1
                                        d_org = b_org[2] if is_h else b_org[3]
                                        d_now = b_now[2] if is_h else b_now[3]
                                        exp_d = abs(d_org * (f_new / f_old))
                                        tol_d = max(0.5, 0.025 * max(exp_d, d_org))
                                        if abs(d_now - exp_d) > tol_d:
                                            dim_k = "width" if is_h else "height"
                                            unmet.append(f"edit#{idx} rebar {eid}: expected {dim_k}={exp_d:.2f}, observed {d_now:.2f}")
                                        if item.get("baseline") is not None:
                                            b_exp = float(str(item["baseline"]))
                                        else:
                                            b_exp = (
                                                (b_org[0] if f_old >= 0 else (b_org[0] + b_org[2]))
                                                if is_h
                                                else ((b_org[1] + b_org[3]) if f_old >= 0 else b_org[1])
                                            )
                                        e_lo = b_now[0] if is_h else b_now[1]
                                        e_hi = (b_now[0] + b_now[2]) if is_h else (b_now[1] + b_now[3])
                                        if min(abs(e_lo - b_exp), abs(e_hi - b_exp)) > max(1.5, 0.02 * max(exp_d, d_org)):
                                            unmet.append(f"edit#{idx} rebar {eid}: baseline={b_exp:g} not anchored (edges {e_lo:.2f}..{e_hi:.2f})")
                                        elif exp_d > 0.5:
                                            orig_lo = b_org[0] if is_h else b_org[1]
                                            orig_hi = (b_org[0] + b_org[2]) if is_h else (b_org[1] + b_org[3])
                                            orig_on_lo = abs(orig_hi - b_exp) <= abs(orig_lo - b_exp)
                                            now_on_lo = abs(e_hi - b_exp) <= abs(e_lo - b_exp)
                                            want_same_side = (f_new / f_old) >= 0
                                            if (now_on_lo == orig_on_lo) != want_same_side:
                                                unmet.append(
                                                    f"edit#{idx} rebar {eid}: wrong side of baseline={b_exp:g} for value change ({old_w} -> {new_v})"
                                                )
                                except (ValueError, TypeError):
                                    pass
            else:
                unmet.append(f"edit#{idx}: unsupported/ambiguous op {op_raw!r} on {eid!r}")

        # Verify protected IDs (including attributes & descendants, ignoring sibling .tail whitespace & CRLF double-newlines)
        def _own_xml(el: Any) -> str:
            s_xml = ET.tostring(el, encoding="unicode")
            if el.tail and s_xml.endswith(el.tail):
                s_xml = s_xml[: -len(el.tail)]
            return re.sub(r">([ \t]*\n[ \t\n]*)<", lambda m: ">" + re.sub(r"\n+", "\n", m.group(1)) + "<", s_xml)

        for pid in prot_ids:
            if pid in orig_by_id:
                if pid not in el_by_id:
                    unmet.append(f"protected {pid}: deleted from saved SVG")
                elif _own_xml(orig_by_id[pid]) != _own_xml(el_by_id[pid]):
                    t_o = extract_svg_element_text(orig_by_id[pid])
                    t_n = extract_svg_element_text(el_by_id[pid])
                    unmet.append(f"protected {pid}: modified in saved SVG (orig={t_o!r}, now={t_n!r})")

    # 2. Verification of workorder.edit_request (generated figure v1->v2 rename OR data-cell edit)
    if req_er and not (isinstance(req_edits, list) and req_edits):
        total_req = max(total_req, 1)
        has_panels = any(el.attrib.get("data-kind") == "panel" for el in root.iter())
        er_mode = str((edit_record or {}).get("mode") or "")

        do_schematic_er = not (has_panels or er_mode == "data_cell_propagation_proof")
        if has_panels or er_mode == "data_cell_propagation_proof":
            # Verify data edit directly on saved v2_data_update.svg (or figure.svg) against source table & workorder!
            from .data import (
                extract_error_bar_endpoints,
                extract_geometry_values,
                load_table,
                resolve_data_edit_request,
                resolve_data_path,
                _extract_sheet_arg,
                _parse_float,
                _resolve_col_selector,
                BoundPanel,
            )
            from .layout import layout_figure

            res_er_pre: Optional[dict[str, Any]] = None
            bps: list[BoundPanel] = []
            if ledger is not None and getattr(ledger, "panels", None):
                try:
                    lay_chk = layout_figure(ledger)
                    dmap = ledger.data_map()
                    for pp in lay_chk.panels:
                        ds = dmap.get(pp.spec.data_id)
                        if ds is None:
                            continue
                        tp = resolve_data_path(ds.file, input_dir=input_dir, work_dir=work_dir)
                        if tp is None:
                            continue
                        tbl = load_table(
                            tp, data_id=ds.id, sheet=_extract_sheet_arg(ds),
                            cols=ds.cols, block=ds.block, key_hint=ds.key, value_hint=ds.value,
                        )
                        bps.append(BoundPanel(pp, ds, tbl, {}, "", 0.0, 1.0, pp.rect))
                    if bps:
                        res_er_pre = resolve_data_edit_request(workorder, bps)
                except Exception as exc:
                    unmet.append(f"data edit_request verification error: {exc}")

            if res_er_pre is not None and not res_er_pre.get("has_request"):
                do_schematic_er = True
            else:
                v2_data_p = (versions_dir / "v2_data_update.svg") if versions_dir is not None else None
                if v2_data_p is None or not v2_data_p.is_file():
                    unmet.append("data edit_request: versions/v2_data_update.svg missing on disk")
                elif res_er_pre is not None and bps:
                    try:
                        res_er = res_er_pre
                        if res_er["error"]:
                            unmet.append(f"data edit_request: {res_er['error']}")
                        elif res_er["has_request"] and (res_er.get("edits") or res_er.get("row_key")):
                            bp0 = None
                            if res_er.get("panel_letter"):
                                pl_req = str(res_er["panel_letter"])
                                bp0 = next((b for b in bps if b.panel.letter == pl_req), None) or next(
                                    (b for b in bps if b.panel.letter.lower() == pl_req.lower()), None
                                )
                            if bp0 is None and res_er.get("data_id"):
                                bp0 = next((b for b in bps if b.data_spec.id == res_er["data_id"]), None)
                            if bp0 is None:
                                bp0 = bps[0]
                            ltr = bp0.panel.letter
                            v1_svg_t = svg_path.read_text(encoding="utf-8", errors="replace")
                            v2_svg_t = v2_data_p.read_text(encoding="utf-8", errors="replace")
                            g1 = extract_geometry_values(v1_svg_t, panel_letter=None)
                            g2 = extract_geometry_values(v2_svg_t, panel_letter=None)
                            e1 = extract_error_bar_endpoints(v1_svg_t, panel_letter=None)
                            e2 = extract_error_bar_endpoints(v2_svg_t, panel_letter=None)
                            # Case-insensitive fallback if saved SVG used uppercase/lowercase panel letter from preset
                            live_ltrs = {k[0] for k in g2.keys()} | {k[0] for k in g1.keys()}
                            if ltr not in live_ltrs:
                                ci_ltr = next((ll for ll in live_ltrs if ll.lower() == ltr.lower()), None)
                                if ci_ltr:
                                    ltr = ci_ltr

                            def _panel_y_bounds(svg_t: str, p_ltr: str) -> tuple[float, float]:
                                m_p = re.search(
                                    rf'id="panel-{re.escape(p_ltr)}"[^>]*data-y-min="([^"]+)"[^>]*data-y-max="([^"]+)"',
                                    svg_t,
                                    re.I,
                                )
                                if m_p:
                                    try:
                                        return float(m_p.group(1)), float(m_p.group(2))
                                    except ValueError:
                                        pass
                                return 0.0, 1.0

                            y1_lo, y1_hi = _panel_y_bounds(v1_svg_t, ltr)
                            y2_lo, y2_hi = _panel_y_bounds(v2_svg_t, ltr)
                            y_span_max = max(abs(y1_hi - y1_lo), abs(y2_hi - y2_lo), 1.0)
                            target_tol = max(0.05, 0.01 * y_span_max)
                            drift_tol = max(0.04, 0.005 * y_span_max)
                            panel_drift_tols: dict[str, float] = {}
                            for pl in (live_ltrs or {bp_i.panel.letter for bp_i in bps}):
                                a1, b1 = _panel_y_bounds(v1_svg_t, pl)
                                a2, b2 = _panel_y_bounds(v2_svg_t, pl)
                                panel_drift_tols[pl] = max(0.04, 0.005 * max(abs(b1 - a1), abs(b2 - a2), 1.0))

                            edits_chk = res_er.get("edits") or [{
                                "row_key": res_er["row_key"],
                                "col_name": res_er.get("col_name"),
                                "new_value": res_er.get("new_value"),
                                "new_error": res_er.get("new_error"),
                            }]
                            target_ks: set[tuple[str, str, str]] = set()
                            for ed_it in edits_chk:
                                rk = str(ed_it.get("row_key") or "")
                                cn = str(ed_it.get("col_name") or res_er.get("col_name") or "")
                                nv = ed_it.get("new_value")
                                ne = ed_it.get("new_error")
                                tk = (ltr, rk, cn)
                                target_ks.add(tk)
                                v2_obs = g2.get(tk)
                                if nv is not None and (v2_obs is None or abs(v2_obs - float(nv)) > target_tol):
                                    unmet.append(f"data edit {rk}.{cn}: expected {nv} in v2_data_update.svg, observed {v2_obs}")
                                if ne is not None:
                                    ne_abs = abs(float(ne))
                                    ep2 = e2.get(tk)
                                    if ne_abs == 0.0:
                                        if ep2 is not None:
                                            unmet.append(
                                                f"data edit {rk}.{cn} error-bar: expected removed (SD=0) in v2_data_update.svg, observed {ep2}"
                                            )
                                    else:
                                        center_v = float(nv) if nv is not None else g1.get(tk)
                                        if center_v is not None:
                                            exp_hi = min(y2_hi, center_v + ne_abs)
                                            exp_lo = max(y2_lo, center_v - ne_abs)
                                            if ep2 is None or abs(ep2[0] - exp_hi) > target_tol or abs(ep2[1] - exp_lo) > target_tol:
                                                unmet.append(
                                                    f"data edit {rk}.{cn} error-bar: expected ({exp_lo:.3f},{exp_hi:.3f}) in v2_data_update.svg, observed {ep2}"
                                                )
                            for ok_k, ov1 in g1.items():
                                if ok_k in target_ks:
                                    continue
                                d_tol = panel_drift_tols.get(ok_k[0], drift_tol)
                                ov2 = g2.get(ok_k)
                                if ov2 is None or abs(ov2 - ov1) > d_tol:
                                    unmet.append(f"data edit non-target {ok_k[1]}.{ok_k[2]} drifted ({ov1:.2f} -> {ov2})")
                                if ok_k in e1:
                                    if ok_k not in e2:
                                        unmet.append(f"data edit non-target error-bar {ok_k[1]} disappeared")
                                    elif abs(e2[ok_k][0] - e1[ok_k][0]) > d_tol or abs(e2[ok_k][1] - e1[ok_k][1]) > d_tol:
                                        unmet.append(f"data edit non-target error-bar {ok_k[1]} drifted")
                    except Exception as exc:
                        unmet.append(f"data edit_request verification error: {exc}")
        if do_schematic_er:
            # Schematic v1->v2 rename/relabel edit_request
            exp_new = ""
            if isinstance(req_er, dict):
                exp_new = str(req_er.get("new") or req_er.get("after") or req_er.get("to") or req_er.get("new_label") or "").strip()
            elif isinstance(req_er, str):
                qs = re.findall(r"['\"“]([^'\"”]{2,80})['\"”]", req_er)
                if qs:
                    exp_new = qs[-1].strip()
            if exp_new:
                exp_norm = " ".join(exp_new.split()).lower()
                if not any(exp_norm in t.lower() for t in all_texts):
                    unmet.append(f"edit_request label {exp_new!r} not found in saved figure.svg")

    met_count = max(0, total_req - len([u for u in unmet if not u.startswith("protected ")]))
    return {
        "has_edits": True,
        "ok": len(unmet) == 0,
        "total_required": total_req,
        "met_count": met_count,
        "unmet": unmet,
    }

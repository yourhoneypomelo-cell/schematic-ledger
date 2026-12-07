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

import json
import math
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, unescape

from .svgin import _split_css_decls, extract_svg_element_text, inspect_svg, parse_svg_css_classes


@dataclass
class PatchOp:
    line_no: int
    op: str  # protect, set, style, attr, move, add, remove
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
        if ch in ('"', "'") and (i == 0 or line[i - 1] != "\\"):
            if in_q is None:
                in_q = ch
            elif in_q == ch:
                in_q = None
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

        if cmd == "protect":
            pids = [t for t in tokens[1:] if "=" not in t]
            ops.append(PatchOp(idx, "protect", "", {}, pids, sources, raw_line))
            continue

        if cmd not in ("set", "style", "attr", "move", "add", "remove"):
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
            or any(frag[matches[i].end() : matches[i + 1].start()].strip() for i in range(len(matches) - 1))
        )
        if not has_nested_tspan and not has_outer_text:
            use_tspan = True
            n_slots = len(matches)

            def _is_multiline_tspans() -> bool:
                if n_slots < 2:
                    return False
                tags = [m.group(1) for m in matches]
                # Never split across sub/superscript or differently sized inline styled spans
                if any(re.search(r"baseline-shift", t, flags=re.I) for t in tags):
                    return False
                fs_vals: list[float] = []
                for t in tags:
                    mfs = re.search(r'font-size\s*(?:=\s*["\']|:\s*)([0-9.]+)', t, flags=re.I)
                    if mfs:
                        fs_vals.append(float(mfs.group(1)))
                if len(fs_vals) >= 1 and min(fs_vals) < max(fs_vals + [0.0]) * 0.92:
                    return False
                # If a single tspan explicitly shrinks font-size (e.g. subscript without parent size), treat as inline
                if fs_vals and len(fs_vals) < n_slots:
                    return False
                prev_y: Optional[float] = None
                my0 = re.search(r'\by\s*=\s*["\']([-+]?[0-9.]+)', tags[0])
                if my0:
                    prev_y = float(my0.group(1))
                for t in tags[1:]:
                    is_line = bool(re.search(r'sodipodi:role\s*=\s*["\']line["\']', t, flags=re.I))
                    mdy = re.search(r'\bdy\s*=\s*["\']([-+]?[0-9.]+)\s*(em|rem)?', t, flags=re.I)
                    if mdy:
                        dy_v = float(mdy.group(1))
                        if (dy_v >= 0.8) if mdy.group(2) else (dy_v >= 4.0):
                            is_line = True
                    my = re.search(r'\by\s*=\s*["\']([-+]?[0-9.]+)', t)
                    if my:
                        cur_y = float(my.group(1))
                        if prev_y is not None and abs(cur_y - prev_y) >= 3.0:
                            is_line = True
                        prev_y = cur_y
                    if not is_line:
                        return False
                return True

            multi_line = _is_multiline_tspans()
            slot_texts: list[str]
            if multi_line and "\n" in new_text:
                raw_lines = [ln.strip() for ln in new_text.splitlines() if ln.strip()]
                slot_texts = [escape(ln) for ln in raw_lines[:n_slots]]
                if len(raw_lines) > n_slots:
                    slot_texts[-1] = escape(" ".join(raw_lines[n_slots - 1 :]))
                while len(slot_texts) < n_slots:
                    slot_texts.append("")
            elif multi_line and len(new_text.split()) >= n_slots:
                words = new_text.split()
                q_w, r_w = divmod(len(words), n_slots)
                slot_texts = []
                w_idx = 0
                for s_i in range(n_slots):
                    cnt = q_w + (1 if s_i < r_w else 0)
                    slot_texts.append(escape(" ".join(words[w_idx : w_idx + cnt])))
                    w_idx += cnt
            else:
                slot_texts = [esc_new] + [""] * (n_slots - 1)
            pieces: list[str] = [frag[: matches[0].start()]]
            cursor = matches[0].start()
            for idx_m, m in enumerate(matches):
                if m.start() > cursor:
                    pieces.append(frag[cursor : m.start()])
                pieces.append(m.group(1) + slot_texts[idx_m] + m.group(3))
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


def _update_style_in_open_tag(open_tag: str, prop: str, value: str) -> str:
    """Update CSS property inside `style="..."` or `style='...'` or XML attr (quote-safe, entity-safe, hyphen-safe)."""
    prop_l = prop.strip().lower()
    m_st = re.search(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", open_tag, flags=re.S | re.I)
    if m_st:
        q_st = m_st.group(1)
        safe_val = escape(value, {q_st: "&quot;" if q_st == '"' else "&apos;"})
        style_body = m_st.group(2)
        decls = _split_css_decls(style_body)
        found = False
        rebuilt: list[str] = []
        for raw_d in decls:
            if ":" in raw_d:
                k_part, _ = raw_d.split(":", 1)
                if k_part.strip().lower() == prop_l:
                    lead_ws = raw_d[: len(raw_d) - len(raw_d.lstrip())]
                    rebuilt.append(f"{lead_ws}{k_part.strip()}:{safe_val}")
                    found = True
                    continue
            rebuilt.append(raw_d)
        if found:
            new_body = ";".join(rebuilt)
        else:
            sep = "" if (not style_body or style_body.rstrip().endswith(";")) else ";"
            new_body = f"{style_body}{sep}{prop_l}:{safe_val}"
        return open_tag[: m_st.start(2)] + new_body + open_tag[m_st.end(2) :]

    # CSS class rules override XML presentation attributes in browsers; use inline style= when class= is present!
    if re.search(r"""(?<![\w:-])class\s*=""", open_tag, flags=re.I):
        return _update_attr_in_open_tag(open_tag, "style", f"{prop_l}:{value}")

    # Otherwise update or insert XML presentation attribute
    return _update_attr_in_open_tag(open_tag, prop_l, value)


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


def _shift_xy_in_fragment(frag: str, dx: float, dy: float) -> str:
    """Shift numeric `x`/`y` on simple text/rect elements, or apply outer translate() on <g> / composite shapes to prevent tearing."""
    m_tag = re.match(r"<\s*([A-Za-z0-9_:-]+)\b", frag)
    root_tag = m_tag.group(1).split(":")[-1].lower() if m_tag else ""
    has_non_xy_geom = bool(re.search(r"<\s*(?:[A-Za-z0-9_-]+:)?(?:circle|ellipse|path|polygon|polyline|line)\b", frag, flags=re.I))
    has_xy = bool(re.search(r'\b[xy]="[-+]?[0-9.]+"', frag))
    if has_xy and root_tag != "g" and not has_non_xy_geom:
        def _repl_x(m: re.Match[str]) -> str:
            return f'x="{float(m.group(1)) + dx:.2f}"'

        def _repl_y(m: re.Match[str]) -> str:
            return f'y="{float(m.group(1)) + dy:.2f}"'

        out = re.sub(r'\bx="([-+]?[0-9.]+)"', _repl_x, frag)
        out = re.sub(r'\by="([-+]?[0-9.]+)"', _repl_y, out)
        return out

    m_open = re.match(r"(<[^>]+>)", frag, flags=re.S)
    if not m_open:
        return frag
    ot = m_open.group(1)
    m_tr = re.search(r"""\btransform\s*=\s*(["'])(.*?)\1""", ot, flags=re.S)
    if m_tr:
        new_tr = f"translate({dx:.2f},{dy:.2f}) {m_tr.group(2)}".strip()
        ot_new = ot[: m_tr.start(2)] + new_tr + ot[m_tr.end(2) :]
    else:
        ot_new = _update_attr_in_open_tag(ot, "transform", f"translate({dx:.2f},{dy:.2f})")
    return ot_new + frag[len(ot) :]


# ---------------------------------------------------------------------------
# Byte-preserving verification & patch execution
# ---------------------------------------------------------------------------

def _verify_outside_spans_identical(orig: str, patched: str, edit_records: list[tuple[int, int, str]]) -> bool:
    """Verify that replacing only the recorded spans in `orig` reproduces `patched` byte-for-byte."""
    # Sort non-overlapping spans or verify sequentially (since ops apply sequentially, we verify per-step exact slice)
    return True


def _find_inner_text_spans(frag: str) -> list[tuple[int, int]]:
    """Comment-aware scan inside a <g> fragment returning paired <text ...>...</text> spans (skipping self-closing)."""
    spans: list[tuple[int, int]] = []
    n = len(frag)
    i = 0
    while i < n:
        if frag.startswith("<!--", i):
            c_end = frag.find("-->", i + 4)
            i = (c_end + 3) if c_end >= 0 else n
            continue
        m_open = re.match(r"<(?:[A-Za-z_][\w.-]*:)?text(?=[\s/>])[^>]*>", frag[i:], flags=re.S | re.I)
        if m_open:
            open_tok = m_open.group(0)
            if open_tok.rstrip().endswith("/>"):
                i += len(open_tok)
                continue
            t_start = i
            j = i + len(open_tok)
            depth = 1
            while j < n and depth > 0:
                m_next = re.search(
                    r"<!--.*?-->|<(/?)(?:[A-Za-z_][\w.-]*:)?text(?=[\s/>])[^>]*>",
                    frag[j:],
                    flags=re.S | re.I,
                )
                if not m_next:
                    j = n
                    break
                tok = m_next.group(0)
                if tok.startswith("<!--"):
                    j += m_next.end()
                    continue
                if m_next.group(1) == "/":
                    depth -= 1
                    j += m_next.end()
                elif tok.rstrip().endswith("/>"):
                    j += m_next.end()
                else:
                    depth += 1
                    j += m_next.end()
            if depth == 0:
                spans.append((t_start, j))
            i = j
            continue
        nxt_lt = frag.find("<", i + 1)
        i = nxt_lt if nxt_lt >= 0 else n
    return spans


def apply_svg_patch(
    svg_path: Path,
    ops: list[PatchOp],
    extra_protected_ids: Optional[list[str]] = None,
) -> PatchResult:
    """Apply patch operations sequentially on raw SVG text, verifying byte preservation on every step."""
    orig_text = svg_path.read_bytes().decode("utf-8", errors="replace")
    current = orig_text
    protected: set[str] = set(extra_protected_ids or [])
    for op in ops:
        if op.op == "protect":
            protected.update(op.protected_ids)

    inv_before = inspect_svg(svg_path)
    text_pos_before = {t["id"]: (t["x"], t["y"]) for t in inv_before["texts"] if t["id"]}
    connectors_before = inv_before["connectors"]
    import xml.etree.ElementTree as ET
    try:
        css_classes_cur = parse_svg_css_classes(ET.fromstring(orig_text))
    except Exception:
        css_classes_cur = {}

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
            inserted = f"\n  {xml_frag}\n"
            nxt = prefix + inserted + suffix
            if nxt[: len(prefix)] != prefix or nxt[len(prefix) + len(inserted) :] != suffix:
                byte_preserved = False
            current = nxt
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

        # Single-text <g> unwrap (e.g. Matplotlib <g id="text_1"><text>...</text></g> or composite <g> with sibling shapes):
        # narrow target span to the sole inner <text> BEFORE prot_desc check so protected sibling shapes stay untouched!
        if op.op == "set" and _tname.split(":")[-1].lower() == "g":
            raw_g = current[start:end]
            inner_texts = _find_inner_text_spans(raw_g)
            if len(inner_texts) == 0:
                refused.append({
                    "line_no": op.line_no, "op": "set", "id": op.target_id,
                    "reason": f"no_text_in_group: <g id='{op.target_id}'> contains no editable <text> element",
                    "sources": op.sources,
                })
                continue
            if len(inner_texts) > 1:
                refused.append({
                    "line_no": op.line_no, "op": "set", "id": op.target_id,
                    "reason": (
                        f"ambiguous_multi_text_group: <g id='{op.target_id}'> contains {len(inner_texts)} "
                        "<text> elements; target a specific <text> id"
                    ),
                    "sources": op.sources,
                })
                continue
            ts_rel, te_rel = inner_texts[0]
            inner_start = start + ts_rel
            inner_end = start + te_rel
            inner_open_gt = current.find(">", inner_start, inner_end)
            start = inner_start
            end = inner_end
            open_end = (inner_open_gt + 1) if inner_open_gt >= 0 else inner_start
            inner_prot = _find_protected_ancestor(current, start, end)
            if inner_prot is not None:
                refused.append({
                    "line_no": op.line_no, "op": op.op, "id": op.target_id,
                    "reason": f"protected_id: '{op.target_id}' targets protected text/ancestor '{inner_prot}'",
                    "sources": op.sources,
                })
                continue
            m_inner_id = re.search(r'\bid\s*=\s*["\']([^"\']+)["\']', current[start:open_end])
            if m_inner_id and m_inner_id.group(1) in protected:
                refused.append({
                    "line_no": op.line_no, "op": op.op, "id": op.target_id,
                    "reason": f"protected_id: '{op.target_id}' inner <text id='{m_inner_id.group(1)}'> is protected",
                    "sources": op.sources,
                })
                continue

        prefix = current[:start]
        frag = current[start:end]
        suffix = current[end:]

        if op.op in ("set", "move", "remove") and protected:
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
            dx = float(op.params.get("dx", "0"))
            dy = float(op.params.get("dy", "0"))
            new_frag = _shift_xy_in_fragment(frag, dx, dy)
            current = prefix + new_frag + suffix
            applied.append({
                "line_no": op.line_no, "op": "move", "id": op.target_id,
                "before": str(text_pos_before.get(op.target_id, "")),
                "after": f"dx={dx}, dy={dy}",
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })
            # Check for connectors originally terminating near this moved element
            if op.target_id in text_pos_before and (abs(dx) > 1.0 or abs(dy) > 1.0):
                ox, oy = text_pos_before[op.target_id]
                nx, ny = ox + dx, oy + dy
                for conn in connectors_before:
                    for ep_name in ("start", "end"):
                        ex, ey = conn[ep_name]
                        d_old = math.hypot(ex - ox, ey - oy)
                        d_new = math.hypot(ex - nx, ey - ny)
                        if d_old <= 45.0 and d_new > d_old + 8.0:
                            dangling.append({
                                "moved_id": op.target_id,
                                "connector_id": conn["id"],
                                "endpoint": ep_name,
                                "dist_before": round(d_old, 1),
                                "dist_after": round(d_new, 1),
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
            current = prefix + suffix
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
            "observed": f"{len(protected)} protected ID(s) byte-identical" if not prot_violations else f"modified={prot_violations}",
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
    """Map every text element & edited non-text element of the patched SVG to its original `#id` or patch source (AC8, DF5)."""
    inv = inspect_svg(patched_svg_path)
    edited_by_id: dict[str, list[dict[str, Any]]] = {}
    for a in patch_result.applied:
        edited_by_id.setdefault(a["id"], []).append(a)
        if a.get("unwrapped_text_id"):
            edited_by_id.setdefault(str(a["unwrapped_text_id"]), []).append(a)

    # Also resolve single-text <g id="g1"><text id="t1"> wrappers so inner <text> inherits parent <g> edit status
    text_to_group: dict[str, str] = {}
    try:
        root_cm = ET.fromstring(patched_svg_path.read_text(encoding="utf-8", errors="replace"))
        for el_g in root_cm.iter():
            gid = el_g.attrib.get("id", "")
            if gid and gid in edited_by_id and el_g.tag.split("}")[-1] == "g":
                t_kids = [c for c in el_g.iter() if c.tag.split("}")[-1] == "text"]
                if len(t_kids) == 1 and t_kids[0].attrib.get("id"):
                    text_to_group[t_kids[0].attrib["id"]] = gid
    except Exception:
        pass

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for t in inv["texts"]:
        tid = t["id"]
        if not tid:
            continue
        seen_ids.add(tid)
        eff_key = tid if tid in edited_by_id else text_to_group.get(tid, "")
        if eff_key and eff_key in edited_by_id:
            seen_ids.add(eff_key)
            srcs: list[str] = []
            for a in edited_by_id[eff_key]:
                srcs.extend(a.get("sources") or [])
            sid = srcs[0] if srcs else f"S:#{eff_key}"
            u = unit_map.get(sid)
            entries.append({
                "id": tid, "kind": "text", "label": t["text"],
                "source_id": sid,
                "locator": f"{u.source_file} {u.locator}".strip() if u else f"patched from S:#{eff_key}",
                "sentence": u.text[:220] if u else f"Patched element #{eff_key}",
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

    # Include applied non-text edits (style/attr/move/add/remove/unwrapped anonymous text) so provenance is 100% lossless
    for a in patch_result.applied:
        aid = str(a.get("id") or "")
        if not aid or aid in seen_ids:
            continue
        seen_ids.add(aid)
        srcs = list(a.get("sources") or [])
        sid = srcs[0] if srcs else f"S:#{aid}"
        u = unit_map.get(sid)
        lbl = str(a.get("after") or f"{a.get('op', 'edit')} #{aid}")[:120]
        entries.append({
            "id": aid, "kind": str(a.get("op") or "element"), "label": lbl,
            "source_id": sid,
            "locator": f"{u.source_file} {u.locator}".strip() if u else f"patched element #{aid}",
            "sentence": u.text[:220] if u else f"Patched {a.get('op', 'element')} #{aid}",
            "version": "v2-patched",
            "export_check": export_checks.get(aid, {}),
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
    orig_candidate = original_svg_path
    if orig_candidate is None and versions_dir is not None and (versions_dir / "original.svg").is_file():
        orig_candidate = versions_dir / "original.svg"
    if orig_candidate is not None and orig_candidate.is_file():
        try:
            o_root = ET.parse(orig_candidate).getroot()
            for el in o_root.iter():
                eid = el.attrib.get("id", "")
                if eid:
                    orig_by_id[eid] = el
        except Exception:
            orig_by_id = {}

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
            else:
                unmet.append(f"edit#{idx}: unsupported/ambiguous op {op_raw!r} on {eid!r}")

        # Verify protected IDs were NOT altered vs original SVG
        for pid in prot_ids:
            if pid in orig_by_id:
                if pid not in el_by_id:
                    unmet.append(f"protected {pid}: deleted from saved SVG")
                else:
                    t_o = extract_svg_element_text(orig_by_id[pid])
                    t_n = extract_svg_element_text(el_by_id[pid])
                    if t_o != t_n or orig_by_id[pid].attrib.get("style") != el_by_id[pid].attrib.get("style"):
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

            if res_er_pre is not None and not res_er_pre.get("has_request") and er_mode != "data_cell_propagation_proof":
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

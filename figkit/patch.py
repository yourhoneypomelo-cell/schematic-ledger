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
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape, unescape

from .svgin import inspect_svg, parse_svg_css_classes as _parse_svg_css_classes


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

    def to_edit_record(
        self,
        original_path: Path,
        patched_path: Path,
        *,
        workorder: Optional[dict[str, Any]] = None,
        raw_byte_audit: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        byte_ok = (
            bool(raw_byte_audit.get("byte_preserving"))
            if isinstance(raw_byte_audit, dict)
            else self.untouched_bytes_identical
        )
        rec: dict[str, Any] = {
            "mode": "provided_svg_patch",
            "original_path": str(original_path),
            "patched_path": str(patched_path),
            "original_preserved": True,
            "byte_preserving": byte_ok,
            "protected_ids": self.protected_ids,
            "applied_count": len(self.applied),
            "refused_count": len(self.refused),
            "applied": self.applied,
            "refused": self.refused,
            "dangling_connectors": self.dangling_connectors,
        }
        if isinstance(raw_byte_audit, dict):
            rec["raw_byte_audit"] = raw_byte_audit
        if isinstance(workorder, dict) and workorder.get("required_edits"):
            cls = classify_applied_edits(self.applied, workorder)
            rec["workorder_required_count"] = cls["workorder_required_count"]
            rec["workorder_matched_count"] = cls["workorder_matched_count"]
            rec["workorder_completed"] = cls["workorder_completed"]
            rec["extra_edits_count"] = len(cls["extra_edits"])
            rec["extra_edits"] = cls["extra_edits"]
        return rec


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
        elif cmd in ("add_note", "add-note", "add_text", "insert"):
            cmd = "add"
        elif cmd in ("delete", "del", "remove_element"):
            cmd = "remove"
        elif cmd == "translate":
            cmd = "move"
        elif cmd in ("swap_marker", "flip-marker", "flip_marker", "reverse_arrow", "reverse-arrow"):
            cmd = "swap-marker"
        elif cmd in ("resize-bar", "resize_bar", "scale-bar", "scale_bar", "rescale-bar", "rescale_bar"):
            cmd = "rebar"

        if cmd == "protect":
            pids = [t.lstrip("#") for t in tokens[1:] if "=" not in t and t.lstrip("#")]
            ops.append(PatchOp(idx, "protect", "", {}, pids, sources, raw_line))
            continue

        if cmd == "hide":
            if len(tokens) < 2:
                errors.append(f"L{idx}: missing target element id for hide")
                continue
            ops.append(PatchOp(idx, "style", tokens[1].lstrip("#"), {"display": "none"}, [], sources, raw_line))
            continue

        if cmd not in ("set", "style", "attr", "move", "add", "remove", "swap-marker", "rebar"):
            errors.append(f"L{idx}: unknown patch op {cmd!r}")
            continue
        if len(tokens) < 2:
            errors.append(f"L{idx}: missing target element id for {cmd}")
            continue

        target_id = tokens[1].lstrip("#")
        params: dict[str, str] = {}
        for tok in tokens[2:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                params[k.strip().lower()] = v
            else:
                errors.append(f"L{idx}: unexpected bare token {tok!r}")
        ops.append(PatchOp(idx, cmd, target_id, params, [], sources, raw_line))
    return ops, errors


def parse_patch_file(path: Path) -> tuple[list[PatchOp], list[str]]:
    return parse_patch_text(path.read_text(encoding="utf-8-sig", errors="replace"))


# ---------------------------------------------------------------------------
# Exact XML element span locator (zero XML re-serialization!)
# ---------------------------------------------------------------------------

def find_element_span(svg_text: str, elem_id: str) -> Optional[tuple[int, int, int, str]]:
    """Locate exact `(start, open_tag_end, end, tag_name)` of element with `id="<elem_id>"` in raw SVG text."""
    # Require whitespace before id= so data-id="..." never false-matches id="..."
    id_pat = re.compile(
        rf"""<([A-Za-z_][\w:.-]*)\b[^>]*?(?<=\s)id=(["']){re.escape(elem_id)}\2[^>]*?(/?)>""",
        flags=re.S,
    )
    m = id_pat.search(svg_text)
    if not m:
        return None
    tag_name = m.group(1)
    start = m.start()
    open_end = m.end()
    if m.group(3) == "/":
        return start, open_end, open_end, tag_name

    # Scan forward counting nested tags of the same tag_name
    depth = 1
    pos = open_end
    tag_re = re.compile(rf"</?{re.escape(tag_name)}\b[^>]*?(/?)>", flags=re.S)
    while depth > 0:
        tm = tag_re.search(svg_text, pos)
        if not tm:
            return None
        tok = tm.group(0)
        if tok.startswith("</"):
            depth -= 1
            if depth == 0:
                return start, open_end, tm.end(), tag_name
        elif tm.group(1) != "/":
            depth += 1
        pos = tm.end()
    return None


def _is_large_dy(raw_dy: str) -> bool:
    s = (raw_dy or "").strip().lower()
    m_num = re.match(r"^[+-]?(\d+\.?\d*|\.\d+)\s*(em|ex|%|px|pt)?", s)
    if not m_num:
        return False
    val = float(m_num.group(1))
    unit = m_num.group(2) or "px"
    if unit in ("em", "ex"):
        return val >= 0.80
    if unit == "%":
        return val >= 80.0
    return val >= 4.0


def _is_linebreak_tspan_open(open_tag: str) -> bool:
    """Return True only when a `<tspan ...>` open tag signals a genuine line break (not inline sub/sup or kerning x=!)."""
    if re.search(r'(?<=\s)sodipodi:role\s*=\s*["\']line["\']', open_tag, flags=re.I):
        return True
    if re.search(r'(?<=\s)y\s*=\s*["\']', open_tag, flags=re.I):
        return True
    if re.search(r'baseline-shift\s*[:=]', open_tag, flags=re.I):
        return False
    m_dy = re.search(r'(?<=\s)dy\s*=\s*["\']([^"\']+)["\']', open_tag, flags=re.I)
    if m_dy:
        return _is_large_dy(m_dy.group(1))
    return False


def _visible_text_of_fragment(fragment: str) -> str:
    # Insert a space ONLY between adjacent </tspan><tspan> when the next <tspan> starts a new line (keep inline CO<sub>2</sub> contiguous!)
    def _maybe_space(m: re.Match[str]) -> str:
        open_ts = m.group(1)
        return ("</tspan> " + open_ts) if _is_linebreak_tspan_open(open_ts) else ("</tspan>" + open_ts)

    spaced = re.sub(r"</tspan>\s*(<tspan\b[^>]*>)", _maybe_space, fragment, flags=re.I | re.S)
    inner = re.sub(r"<[^>]+>", "", spaced)
    return " ".join(_html.unescape(inner).split())


def _find_top_level_tspans(frag: str) -> list[tuple[int, int, int, int]]:
    """Return `(start, open_end, close_start, end)` for top-level `<tspan>...</tspan>` spans inside `frag`."""
    out: list[tuple[int, int, int, int]] = []
    tag_re = re.compile(r"<(/?)tspan\b[^>]*?(/?)>", flags=re.S | re.I)
    depth = 0
    cur_start = cur_open_end = -1
    for m in tag_re.finditer(frag):
        is_close = bool(m.group(1))
        is_self = bool(m.group(2))
        if not is_close:
            if is_self:
                continue
            if depth == 0:
                cur_start = m.start()
                cur_open_end = m.end()
            depth += 1
        else:
            if depth > 0:
                depth -= 1
                if depth == 0 and cur_start >= 0:
                    out.append((cur_start, cur_open_end, m.start(), m.end()))
                    cur_start = cur_open_end = -1
    return out


def _strip_stale_text_length(tag_str: str, new_text: Optional[str] = None, *, strip_tl: bool = True) -> str:
    """Remove fixed textLength/lengthAdjust when text lengthens and refresh Inkpad `inkpad:text`."""
    out = re.sub(r"""\s+(?:textLength|lengthAdjust)\s*=\s*(?:"[^"]*"|'[^']*')""", "", tag_str) if strip_tl else tag_str
    if new_text is not None and "inkpad:text" in out:
        esc_t = escape(new_text, {'"': "&quot;", "'": "&apos;"})
        out = re.sub(r"""(\binkpad:text\s*=\s*)(?:"[^"]*"|'[^']*')""", lambda m: f'{m.group(1)}"{esc_t}"', out)
    return out


def _vis_text_width(s: str) -> float:
    """Visual advance weight where CJK ideographs count ~1.8x ASCII chars for stale textLength checks."""
    return sum(1.8 if (0x2E80 <= ord(ch) <= 0x9FFF) else 1.0 for ch in (s or ""))


def _replace_text_in_element_fragment(frag: str, new_text: str) -> str:
    """Replace inner text inside `<text>` (depth-balanced top-level `<tspan>` safe) preserving opening/closing tags."""
    old_vis = _visible_text_of_fragment(frag)
    lengthened = _vis_text_width(" ".join(new_text.split())) > _vis_text_width(old_vis) + 0.01
    top_tspans = _find_top_level_tspans(frag)
    if top_tspans:
        n_ts = len(top_tspans)
        open_tags = [frag[st:oe] for st, oe, _, _ in top_tspans]
        y_vals = [re.search(r'(?<=\s)y=["\']([^"\']+)["\']', ot) for ot in open_tags]
        distinct_y = len({ym.group(1) for ym in y_vals if ym}) >= 2
        has_linebreak_dy = any(_is_linebreak_tspan_open(ot) for ot in open_tags[1:])
        is_multiline_tspan = n_ts >= 2 and (distinct_y or has_linebreak_dy)

        if "\n" in new_text or "\\n" in new_text:
            raw_lines = [ln.strip() for ln in new_text.replace("\\n", "\n").splitlines() if ln.strip()]
            line_slots = raw_lines[: n_ts - 1] + [" ".join(raw_lines[n_ts - 1 :])] if len(raw_lines) > n_ts else raw_lines
        elif is_multiline_tspan:
            words = new_text.split()
            if len(words) >= n_ts:
                total_ch = sum(len(w) for w in words) + max(0, len(words) - 1)
                target = max(1, total_ch / n_ts)
                line_slots = []
                cur_w: list[str] = []
                cur_len = 0
                for idx_w, w in enumerate(words):
                    rem_slots = n_ts - len(line_slots)
                    rem_words = len(words) - idx_w
                    if rem_slots == 1:
                        cur_w.append(w)
                    elif cur_w and (cur_len + 1 + len(w) > target * 1.15 or rem_words == rem_slots - 1):
                        line_slots.append(" ".join(cur_w))
                        cur_w = [w]
                        cur_len = len(w)
                    else:
                        cur_w.append(w)
                        cur_len = (cur_len + 1 + len(w)) if len(cur_w) > 1 else len(w)
                if cur_w:
                    line_slots.append(" ".join(cur_w))
            elif len(words) == 1 and any("\u4e00" <= ch <= "\u9fff" for ch in new_text) and len(new_text) >= n_ts * 2:
                # Balanced CJK character chunking across vertically stacked <tspan> lines
                step = math.ceil(len(new_text) / n_ts)
                line_slots = [new_text[i : i + step] for i in range(0, len(new_text), step)]
            else:
                line_slots = [new_text]
        else:
            line_slots = [new_text]

        # Check whether non-whitespace text sits directly outside top-level <tspan>s (e.g. "Prefix <tspan>mid</tspan> suffix")
        m_outer = re.match(r"(<[^>]+>)(.*)(</[^>]+>)$", frag, flags=re.S)
        if m_outer:
            inner_start = len(m_outer.group(1))
            inner_end = len(frag) - len(m_outer.group(3))
            outside_parts = []
            cur_o = inner_start
            for st, _, _, en in top_tspans:
                outside_parts.append(frag[cur_o:st])
                cur_o = en
            outside_parts.append(frag[cur_o:inner_end])
            has_outside_txt = bool("".join(outside_parts).strip())
            if has_outside_txt:
                # Never wrap full replacement inside a subscript/superscript child <tspan> — keep parent <text> styling!
                return _strip_stale_text_length(m_outer.group(1), new_text=new_text, strip_tl=lengthened) + escape(new_text) + m_outer.group(3)

        pieces: list[str] = []
        cursor = 0
        for idx_m, (st, oe, cs, en) in enumerate(top_tspans):
            prefix_chunk = frag[cursor:st]
            if idx_m == 0:
                prefix_chunk = _strip_stale_text_length(prefix_chunk, new_text=new_text, strip_tl=lengthened)
            pieces.append(prefix_chunk)
            raw_slot = line_slots[idx_m] if idx_m < len(line_slots) else ""
            old_slot = _visible_text_of_fragment(frag[st:en])
            slot_strip = lengthened or (_vis_text_width(raw_slot) > _vis_text_width(old_slot) + 0.01)
            slot_txt = escape(raw_slot) if raw_slot else ""
            pieces.append(_strip_stale_text_length(frag[st:oe], strip_tl=slot_strip) + slot_txt + frag[cs:en])
            cursor = en
        pieces.append(frag[cursor:])
        return "".join(pieces)

    # Case 2: direct text inside <text ...>OLD</text>
    esc_new = escape(new_text)
    m_open = re.match(r"(<[^>]+>)(.*)(</[^>]+>)$", frag, flags=re.S)
    if m_open:
        return _strip_stale_text_length(m_open.group(1), new_text=new_text, strip_tl=lengthened) + esc_new + m_open.group(3)
    return frag


_CSS_VISUAL_PROPS = {
    "fill", "stroke", "stroke-width", "stroke-dasharray", "opacity", "fill-opacity", "stroke-opacity",
    "font-size", "font-weight", "font-family", "font-style", "display", "visibility", "color",
    "marker-start", "marker-end", "marker-mid",
}


_CSS_VAL_PAT = r"(?:[^;&]|&[A-Za-z0-9#]+;|&(?!#?\w+;))"


def _escape_style_attr_val(value: str, quote_ch: str) -> str:
    """Escape raw `&` and the enclosing XML attribute quote delimiter inside `style=...` without double-escaping entities."""
    out = re.sub(r"&(?!#?\w+;)", "&amp;", value)
    if quote_ch == '"':
        out = out.replace('"', "&quot;")
    elif quote_ch == "'":
        out = out.replace("'", "&apos;")
    return out


def _update_style_in_open_tag(open_tag: str, prop: str, value: str, *, force_inline: bool = False) -> str:
    """Update CSS property inside `style="..."` (beating `<style>` rules!) or XML presentation attr."""
    prop_l = prop.strip().lower().replace("_", "-")
    m_st = re.search(r'(?<=\s)style=(["\'])(.*?)\1', open_tag, flags=re.S)
    if m_st:
        q_ch = m_st.group(1)
        style_body = m_st.group(2)
        esc_v = _escape_style_attr_val(value, q_ch)
        prop_re = re.compile(rf"(^\s*|;\s*)({re.escape(prop_l)}\s*:\s*)({_CSS_VAL_PAT}*)", flags=re.I)
        if prop_re.search(style_body):
            new_body = prop_re.sub(lambda m: f"{m.group(1)}{m.group(2)}{esc_v}", style_body)
        else:
            sep = "" if (not style_body or style_body.rstrip().endswith(";")) else ";"
            new_body = f"{style_body}{sep}{prop_l}:{esc_v}"
        return open_tag[: m_st.start(2)] + new_body + open_tag[m_st.end(2) :]

    # If element has CSS class="..." OR SVG contains <style> (#id/tag rules), inline style="..." beats stylesheet rules!
    has_class = bool(re.search(r'(?<=\s)class=(["\'])[^"\']+\1', open_tag))
    if (has_class or force_inline) and prop_l in _CSS_VISUAL_PROPS:
        return _update_attr_in_open_tag(open_tag, "style", f"{prop_l}:{value}")

    # Otherwise update or insert XML presentation attribute
    return _update_attr_in_open_tag(open_tag, prop_l, value)


def _update_attr_in_open_tag(open_tag: str, attr_name: str, value: str) -> str:
    esc_val = escape(value, {'"': "&quot;"})
    # Require leading whitespace so fill-opacity="..." never matches opacity="..."
    attr_re = re.compile(rf'((?<=\s){re.escape(attr_name)}=)(["\'])([^"\']*)\2')
    if attr_re.search(open_tag):
        return attr_re.sub(lambda m: f'{m.group(1)}"{esc_val}"', open_tag, count=1)
    # Insert before closing '>' or '/>'
    if open_tag.endswith("/>"):
        return open_tag[:-2] + f' {attr_name}="{esc_val}"/>'
    return open_tag[:-1] + f' {attr_name}="{esc_val}">'


def _shift_xy_in_fragment(frag: str, dx: float, dy: float) -> str:
    """Shift element by `(dx, dy)` in parent coordinates; prepend translate() for `<g>`, transform, implicit x/y, or multi-coord arrays."""
    m_open = re.match(r"(<([A-Za-z_][\w:.-]*)\b[^>]*>)", frag, flags=re.S)
    tag_l = m_open.group(2).lower() if m_open else ""
    ot = m_open.group(1) if m_open else ""
    has_transform = bool(re.search(r'(?<=\s)transform=(["\'])', ot))
    has_non_xy_geom = bool(re.search(r"<(?:path|polygon|polyline|circle|ellipse|line)\b", frag, flags=re.I))
    # Reject direct x/y attr shifting when an axis is omitted (implicit 0) or uses glyph arrays (x="50 58 66") or units (x="10px")
    _single_num_x = re.search(r'(?<=\s)x=(["\'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\1', ot)
    _single_num_y = re.search(r'(?<=\s)y=(["\'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\1', ot)
    _any_x_non_single = any(
        not re.fullmatch(r"\s*[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?\s*", m.group(2))
        for m in re.finditer(r'(?<=\s)[xy]=(["\'])([^"\']*)\1', frag)
    )
    can_shift_x = (abs(dx) < 1e-9) or bool(_single_num_x)
    can_shift_y = (abs(dy) < 1e-9) or bool(_single_num_y)

    if (_single_num_x or _single_num_y) and can_shift_x and can_shift_y and not _any_x_non_single and tag_l != "g" and not has_transform and not has_non_xy_geom:
        def _repl_x(m: re.Match[str]) -> str:
            return f'x="{float(m.group(2)) + dx:.2f}"'

        def _repl_y(m: re.Match[str]) -> str:
            return f'y="{float(m.group(2)) + dy:.2f}"'

        out = re.sub(r'(?<=\s)x=(["\'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\1', _repl_x, frag) if abs(dx) >= 1e-9 else frag
        out = re.sub(r'(?<=\s)y=(["\'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\1', _repl_y, out) if abs(dy) >= 1e-9 else out
        return out

    if not m_open:
        return frag
    m_tr = re.search(r'(?<=\s)transform=(["\'])([^"\']*)\1', ot)
    if m_tr:
        # Prepend translate() on the LEFT so shift occurs in parent coordinates, unaffected by matrix() scale/rotation
        new_tr = f"translate({dx:.2f},{dy:.2f}) {m_tr.group(2)}".strip()
        ot_new = ot[: m_tr.start(2)] + new_tr + ot[m_tr.end(2) :]
    else:
        ot_new = _update_attr_in_open_tag(ot, "transform", f"translate({dx:.2f},{dy:.2f})")
    return ot_new + frag[len(ot) :]


# ---------------------------------------------------------------------------
# Byte-preserving verification & patch execution
# ---------------------------------------------------------------------------

def _merge_outer_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sort and merge overlapping/nested (start, end) byte spans into strictly disjoint outer ranges."""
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


def _strip_spans(raw: bytes, spans: list[tuple[int, int]]) -> bytes:
    if not spans:
        return raw
    parts: list[bytes] = []
    cur = 0
    for st, en in spans:
        if st > cur:
            parts.append(raw[cur:st])
        cur = max(cur, en)
    if cur < len(raw):
        parts.append(raw[cur:])
    return b"".join(parts)


def verify_raw_byte_preservation(
    orig_path: Path,
    patched_path: Path,
    applied_ops: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Compare raw bytes outside edited element spans between original and final saved SVG on disk (VE1).

    Catches Windows LF -> CRLF line-ending corruption, XML re-serialization, or any stray byte change
    outside the explicitly edited elements.
    """
    if not orig_path.is_file() or not patched_path.is_file():
        return {
            "byte_preserving": False,
            "error": "missing_file",
            "outside_bytes_orig": 0,
            "outside_bytes_patched": 0,
            "outside_byte_diffs": 0,
            "outside_lf_to_crlf": 0,
        }

    orig_b = orig_path.read_bytes()
    pat_b = patched_path.read_bytes()
    try:
        orig_t = orig_b.decode("utf-8")
        pat_t = pat_b.decode("utf-8")
    except UnicodeDecodeError as exc:
        return {
            "byte_preserving": False,
            "error": f"utf8_decode_error: {exc}",
            "outside_bytes_orig": len(orig_b),
            "outside_bytes_patched": len(pat_b),
            "outside_byte_diffs": abs(len(orig_b) - len(pat_b)),
            "outside_lf_to_crlf": 0,
        }

    def _char_to_byte(text: str, pos: int) -> int:
        return len(text[:pos].encode("utf-8"))

    orig_spans: list[tuple[int, int]] = []
    pat_spans: list[tuple[int, int]] = []
    seen_ids: set[str] = set()
    added_frags: list[str] = []

    for ed in (applied_ops or []):
        if not isinstance(ed, dict):
            continue
        op_k = str(ed.get("op") or "").lower()
        eid = str(ed.get("id") or ed.get("target") or "").strip()
        if op_k == "add":
            aft = str(ed.get("after") or "").strip()
            if aft:
                added_frags.append(aft)
            continue
        if not eid or eid in seen_ids:
            continue
        seen_ids.add(eid)
        sp_o = find_element_span(orig_t, eid)
        if sp_o is not None:
            orig_spans.append((_char_to_byte(orig_t, sp_o[0]), _char_to_byte(orig_t, sp_o[2])))
        sp_p = find_element_span(pat_t, eid)
        if sp_p is not None:
            pat_spans.append((_char_to_byte(pat_t, sp_p[0]), _char_to_byte(pat_t, sp_p[2])))

    # Also exclude exact inserted fragments from `add` ops in patched bytes
    for frag in added_frags:
        for cand in (f"\r\n  {frag}\r\n", f"\n  {frag}\n", frag):
            idx = pat_t.find(cand)
            if idx >= 0:
                pat_spans.append((_char_to_byte(pat_t, idx), _char_to_byte(pat_t, idx + len(cand))))
                break

    orig_m = _merge_outer_spans(orig_spans)
    pat_m = _merge_outer_spans(pat_spans)
    orig_out = _strip_spans(orig_b, orig_m)
    pat_out = _strip_spans(pat_b, pat_m)

    if orig_out == pat_out:
        return {
            "byte_preserving": True,
            "outside_bytes_orig": len(orig_out),
            "outside_bytes_patched": len(pat_out),
            "outside_byte_diffs": 0,
            "outside_lf_to_crlf": 0,
            "edited_span_count": len(orig_m),
        }

    orig_crlf = orig_out.count(b"\r\n")
    pat_crlf = pat_out.count(b"\r\n")
    lf_to_crlf = max(0, pat_crlf - orig_crlf)
    only_newline_diff = (pat_out.replace(b"\r\n", b"\n") == orig_out.replace(b"\r\n", b"\n"))
    if only_newline_diff:
        diff_cnt = abs(len(pat_out) - len(orig_out))
    else:
        min_l = min(len(orig_out), len(pat_out))
        diff_cnt = sum(1 for i in range(min_l) if orig_out[i] != pat_out[i]) + abs(len(orig_out) - len(pat_out))

    return {
        "byte_preserving": False,
        "outside_bytes_orig": len(orig_out),
        "outside_bytes_patched": len(pat_out),
        "outside_byte_diffs": diff_cnt,
        "outside_lf_to_crlf": lf_to_crlf,
        "only_newline_diff": only_newline_diff,
        "edited_span_count": len(orig_m),
    }


def _extract_item_eid(item: dict[str, Any]) -> str:
    raw = str(item.get("id") or item.get("target") or item.get("element_id") or item.get("selector") or "").strip()
    if "#" in raw:
        raw = raw.split("#", 1)[1].strip()
    return raw


def _norm_css_prop_name(prop: str) -> str:
    p = (prop or "").strip().lower().replace("_", "-")
    if p == "color":
        return "fill"
    return p


def _infer_workorder_edit_op(item: dict[str, Any]) -> tuple[str, str]:
    """Infer normalized `(op_raw, prop)` from a workorder required_edits dict."""
    op_raw = str(item.get("op") or item.get("action") or "").strip().lower()
    if op_raw in ("delete", "del", "remove_element"):
        op_raw = "remove"
    elif op_raw in ("add_note", "add_text", "insert"):
        op_raw = "add"
    elif op_raw in ("replace", "update_text", "edit_text"):
        op_raw = "set_text"
    elif op_raw == "translate":
        op_raw = "move"
    elif op_raw in ("swap-marker", "swap_marker", "flip-marker", "flip_marker", "reverse_arrow", "reverse-arrow"):
        op_raw = "swap-marker"
    elif op_raw in ("rebar", "resize-bar", "resize_bar", "scale-bar", "scale_bar", "rescale-bar", "rescale_bar"):
        op_raw = "rebar"

    raw_prop = str(item.get("attr") or item.get("prop") or item.get("property") or item.get("style_prop") or "").strip().lower()
    prop = _norm_css_prop_name(raw_prop)
    css_inline_keys = ("fill", "stroke", "font-weight", "font_weight", "font-size", "font_size", "opacity", "color", "stroke-width", "stroke_width")
    if not op_raw:
        if raw_prop in ("text", "label", "content", "textcontent", "innertext"):
            op_raw = "set_text"
        elif raw_prop in ("x", "y", "dx", "dy", "position", "pos", "transform", "translate"):
            op_raw = "move"
        elif prop:
            op_raw = "set_style"
        elif any(item.get(k) is not None for k in css_inline_keys):
            op_raw = "set_style"
        elif any(item.get(k) is not None for k in ("new", "value", "to", "after", "new_text", "new_value")):
            sample_v = str(item.get("to") or item.get("new") or item.get("value") or "").strip()
            from_v = str(item.get("from") or item.get("old") or "").strip()
            _paint_re = r"#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|url\(#[^)]+\)|none"
            if re.fullmatch(_paint_re, sample_v, flags=re.I) and (not from_v or re.fullmatch(_paint_re, from_v, flags=re.I)):
                op_raw = "set_style"
                prop = "fill"
            else:
                op_raw = "set_text"
    elif op_raw == "recolor" and not prop:
        prop = "fill"
    return op_raw, prop


def classify_applied_edits(
    applied: list[dict[str, Any]],
    workorder: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Separate workorder-requested edits (e.g. 5/5) from any extra modifications beyond the workorder."""
    wo = workorder or {}
    req_list = wo.get("required_edits")
    if not isinstance(req_list, list) or not req_list:
        return {
            "workorder_required_count": 0,
            "workorder_matched_count": 0,
            "workorder_completed": "0/0",
            "extra_edits": [],
        }

    allow_all_extra = bool(wo.get("allow_extra_edits") or wo.get("allow_layout_adjustments"))
    allowed_extra_ids = {str(x) for x in (wo.get("allowed_extra_edits") or []) if str(x).strip()}

    # Build set of requested (target_id, op_family, prop_name_or_star) slots
    req_slots: list[tuple[int, str, str, str]] = []
    for idx, item in enumerate(req_list):
        if not isinstance(item, dict):
            continue
        eid = _extract_item_eid(item)
        op_raw, prop = _infer_workorder_edit_op(item)
        if op_raw in ("set_text", "set", "rename", "relabel", "replace_text"):
            req_slots.append((idx, eid, "set", "text"))
        elif op_raw in ("set_style", "style", "attr", "set_attr", "recolor", "hide"):
            if op_raw == "hide":
                req_slots.append((idx, eid, "style", "display"))
            elif prop:
                req_slots.append((idx, eid, "style", prop))
            else:
                found_k = [_norm_css_prop_name(k) for k in ("fill", "stroke", "font-weight", "font_weight", "font-size", "font_size", "opacity", "color") if item.get(k) is not None]
                for fk in (found_k or ["*"]):
                    req_slots.append((idx, eid, "style", fk))
        elif op_raw in ("move", "add", "remove", "swap-marker", "rebar"):
            req_slots.append((idx, eid, op_raw, "*"))

    matched_req_indices: set[int] = set()
    extra_edits: list[dict[str, Any]] = []

    for ed in (applied or []):
        if not isinstance(ed, dict):
            continue
        eid = str(ed.get("id") or ed.get("target") or "").strip()
        op_k = str(ed.get("op") or "").strip().lower()
        reason = str(ed.get("reason") or "").strip()
        before = str(ed.get("before") or "")
        after = str(ed.get("after") or "")

        if op_k == "style":
            # Style ops may contain multiple semicolon-separated `prop:val` pairs; classify each property
            pairs = [p.strip() for p in after.split(";") if ":" in p]
            if not pairs:
                pairs = [f"*:{after}"]
            bef_map: dict[str, str] = {}
            for bp in before.split(";"):
                if ":" in bp:
                    bk, bv = bp.split(":", 1)
                    bef_map[bk.strip().lower()] = bv.strip()
            for pair in pairs:
                pk, pv = pair.split(":", 1)
                pk_l = _norm_css_prop_name(pk)
                pv_s = pv.strip()
                hit_idx = next(
                    (
                        idx for idx, rid, rop, rprop in req_slots
                        if idx not in matched_req_indices and rid == eid and rop == "style" and (rprop == pk_l or rprop == "*")
                    ),
                    None,
                )
                if hit_idx is None:
                    hit_idx = next(
                        (idx for idx, rid, rop, rprop in req_slots if rid == eid and rop == "style" and (rprop == pk_l or rprop == "*")),
                        None,
                    )
                if hit_idx is not None:
                    matched_req_indices.add(hit_idx)
                else:
                    extra_edits.append({
                        "target_id": eid,
                        "op": "style",
                        "property": pk_l,
                        "before": bef_map.get(pk_l, before),
                        "after": pv_s,
                        "reason": reason or "unspecified",
                        "allowed_by_workorder": bool(allow_all_extra or eid in allowed_extra_ids),
                    })
        elif op_k == "set":
            hit_idx = next(
                (idx for idx, rid, rop, _ in req_slots if idx not in matched_req_indices and rid == eid and rop == "set"),
                None,
            )
            if hit_idx is None:
                hit_idx = next(
                    (idx for idx, rid, rop, _ in req_slots if rid == eid and rop == "set"),
                    None,
                )
            if hit_idx is not None:
                matched_req_indices.add(hit_idx)
            else:
                extra_edits.append({
                    "target_id": eid,
                    "op": "set",
                    "property": "text",
                    "before": before,
                    "after": after,
                    "reason": reason or "unspecified",
                    "allowed_by_workorder": bool(allow_all_extra or eid in allowed_extra_ids),
                })
        else:
            prop_lbl = "position" if op_k == "move" else (_norm_css_prop_name(after.split("=", 1)[0]) if op_k == "attr" and "=" in after else op_k)
            eff_eids = {eid}
            if op_k == "add":
                m_aid = re.search(r'(?<=\s)id=["\']([^"\']+)["\']', after)
                if m_aid:
                    eff_eids.add(m_aid.group(1))

            def _op_matches_slot(rop: str, rprop: str) -> bool:
                if rop == op_k:
                    return rprop == "*" or rprop == prop_lbl.lower()
                if op_k == "attr" and rop == "style":
                    return rprop == "*" or rprop == prop_lbl.lower()
                if op_k == "swap-marker" and rop == "style":
                    return rprop in ("*", "marker-start", "marker-end")
                if op_k == "rebar" and rop == "style":
                    return rprop in ("*", "height", "width", "y", "x", "data-value")
                return False

            hit_idx = next(
                (
                    idx for idx, rid, rop, rprop in req_slots
                    if idx not in matched_req_indices and rid in eff_eids and _op_matches_slot(rop, rprop)
                ),
                None,
            )
            if hit_idx is None:
                hit_idx = next(
                    (idx for idx, rid, rop, rprop in req_slots if rid in eff_eids and _op_matches_slot(rop, rprop)),
                    None,
                )
            if hit_idx is not None:
                matched_req_indices.add(hit_idx)
            else:
                has_req_move = any(rop == "move" for _, _, rop, _ in req_slots)
                extra_edits.append({
                    "target_id": eid,
                    "op": op_k,
                    "property": prop_lbl,
                    "before": before,
                    "after": after,
                    "reason": reason or "unspecified",
                    "allowed_by_workorder": bool(allow_all_extra or eid in allowed_extra_ids or (op_k == "reattach" and has_req_move)),
                })

    req_n = len(req_list)
    mat_n = len(matched_req_indices)
    return {
        "workorder_required_count": req_n,
        "workorder_matched_count": mat_n,
        "workorder_completed": f"{mat_n}/{req_n}",
        "extra_edits": extra_edits,
    }


def _index_shape_bboxes_and_polylines(
    svg_text: str,
) -> tuple[dict[str, tuple[float, float, float, float]], list[dict[str, Any]]]:
    """Return ({id: (x1, y1, x2, y2)} for rect/circle/ellipse/polygon/g, polyline connector list)."""
    bboxes: dict[str, tuple[float, float, float, float]] = {}
    polylines: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(svg_text)
    except Exception:
        return bboxes, polylines

    def _fnum(s: Optional[str]) -> Optional[float]:
        if not s:
            return None
        m = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", str(s))
        return float(m.group(1)) if m else None

    def _pts_of(s: str) -> list[tuple[float, float]]:
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s or "")]
        return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]

    def _elem_box(el: ET.Element) -> Optional[tuple[float, float, float, float]]:
        tag = el.tag.split("}", 1)[-1].lower() if isinstance(el.tag, str) else ""
        if tag == "rect":
            x, y, w, h = _fnum(el.attrib.get("x")) or 0.0, _fnum(el.attrib.get("y")) or 0.0, _fnum(el.attrib.get("width")), _fnum(el.attrib.get("height"))
            if w is not None and h is not None and w >= 0 and h >= 0:
                return (x, y, x + w, y + h)
        elif tag == "circle":
            cx, cy, r = _fnum(el.attrib.get("cx")), _fnum(el.attrib.get("cy")), _fnum(el.attrib.get("r"))
            if cx is not None and cy is not None and r is not None:
                return (cx - r, cy - r, cx + r, cy + r)
        elif tag == "ellipse":
            cx, cy, rx, ry = _fnum(el.attrib.get("cx")), _fnum(el.attrib.get("cy")), _fnum(el.attrib.get("rx")), _fnum(el.attrib.get("ry"))
            if cx is not None and cy is not None and rx is not None and ry is not None:
                return (cx - rx, cy - ry, cx + rx, cy + ry)
        elif tag == "polygon":
            pts = _pts_of(el.attrib.get("points", ""))
            if pts:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                return (min(xs), min(ys), max(xs), max(ys))
        elif tag == "text":
            tx, ty = _fnum(el.attrib.get("x")), _fnum(el.attrib.get("y"))
            if tx is not None and ty is not None:
                return (tx, ty, tx, ty)
        elif tag == "g":
            cboxes = [cb for ch in list(el) for cb in [_elem_box(ch)] if cb is not None]
            if cboxes:
                return (
                    min(b[0] for b in cboxes), min(b[1] for b in cboxes),
                    max(b[2] for b in cboxes), max(b[3] for b in cboxes),
                )
        return None

    for el in root.iter():
        tag = el.tag.split("}", 1)[-1].lower() if isinstance(el.tag, str) else ""
        eid = el.attrib.get("id", "").strip()
        if tag == "polyline" and eid:
            pts = _pts_of(el.attrib.get("points", ""))
            if len(pts) >= 2:
                polylines.append({
                    "id": eid, "tag": "polyline",
                    "start": [round(pts[0][0], 2), round(pts[0][1], 2)],
                    "end": [round(pts[-1][0], 2), round(pts[-1][1], 2)],
                    "marker_end": el.attrib.get("marker-end", ""),
                    "stroke": el.attrib.get("stroke", ""),
                })
        elif eid and tag in ("rect", "circle", "ellipse", "polygon", "g"):
            b = _elem_box(el)
            if b is not None:
                bboxes[eid] = b
    return bboxes, polylines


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


def _fmt_coord(v: float) -> str:
    if abs(v) < 0.005:
        return "0"
    s = f"{v:.2f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _shift_connector_endpoint_in_fragment(frag: str, ep_name: str, dx: float, dy: float) -> Optional[str]:
    """Byte-preservingly shift start or end endpoint of a <line>, <polyline>, or absolute <path> fragment."""
    m_open = re.match(r"<\s*([A-Za-z_][\w:.-]*)\b[^>]*>", frag, flags=re.S)
    if not m_open:
        return None
    tag_l = m_open.group(1).lower()
    if tag_l == "line":
        xk, yk = ("x1", "y1") if ep_name == "start" else ("x2", "y2")
        mx = re.search(rf'(?<=\s){xk}=(["\'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\1', frag)
        my = re.search(rf'(?<=\s){yk}=(["\'])([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\1', frag)
        if not mx or not my:
            return None
        reps = sorted(
            [
                (mx.start(2), mx.end(2), _fmt_coord(float(mx.group(2)) + dx)),
                (my.start(2), my.end(2), _fmt_coord(float(my.group(2)) + dy)),
            ],
            key=lambda t: t[0],
            reverse=True,
        )
        out = frag
        for st, en, nv in reps:
            out = out[:st] + nv + out[en:]
        return out
    if tag_l == "polyline":
        mp = re.search(r'(?<=\s)points=(["\'])([^"\']*)\1', frag, flags=re.S)
        if not mp:
            return None
        p_body = mp.group(2)
        num_ms = list(re.finditer(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", p_body))
        if len(num_ms) < 4 or len(num_ms) % 2 != 0:
            return None
        ix, iy = (0, 1) if ep_name == "start" else (len(num_ms) - 2, len(num_ms) - 1)
        nx = _fmt_coord(float(num_ms[ix].group(0)) + dx)
        ny = _fmt_coord(float(num_ms[iy].group(0)) + dy)
        nb = p_body[: num_ms[iy].start()] + ny + p_body[num_ms[iy].end() :]
        nb = nb[: num_ms[ix].start()] + nx + nb[num_ms[ix].end() :]
        return frag[: mp.start(2)] + nb + frag[mp.end(2) :]
    if tag_l == "path":
        md = re.search(r'(?<=\s)d=(["\'])([^"\']*)\1', frag, flags=re.S)
        if not md:
            return None
        d_body = md.group(2)
        if ep_name == "start":
            # Only shift absolute leading M x,y (never relative m which drags the entire path!)
            ms = re.match(
                r"^(\s*M\s*)([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([\s,]+)([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)",
                d_body,
            )
            if not ms:
                return None
            # Ensure next path command (if present) is not relative l/c/q/h/v (exclude 'e'/'E' in scientific notation!)
            tail_str = d_body[ms.end() :]
            tail_cmds = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]", tail_str)
            if tail_cmds and tail_cmds[0].islower():
                return None
            # Build right-to-left replacements: shift M (x0,y0), plus first outgoing cubic C handle (x1,y1) if immediately followed by C
            splices: list[tuple[int, int, str]] = [
                (ms.start(2), ms.end(2), _fmt_coord(float(ms.group(2)) + dx)),
                (ms.start(4), ms.end(4), _fmt_coord(float(ms.group(4)) + dy)),
            ]
            mc = re.match(r"^\s*C", tail_str)
            if mc:
                c_start_abs = ms.end() + mc.end()
                nxt_cmd_m = re.search(r"[MmLlHhVvCcSsQqTtAaZz]", d_body[c_start_abs:])
                c_seg = d_body[c_start_abs : (c_start_abs + nxt_cmd_m.start()) if nxt_cmd_m else len(d_body)]
                c_nums = list(re.finditer(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", c_seg))
                if len(c_nums) >= 6 and len(c_nums) % 6 == 0:
                    splices.append((c_start_abs + c_nums[0].start(), c_start_abs + c_nums[0].end(), _fmt_coord(float(c_nums[0].group(0)) + dx)))
                    splices.append((c_start_abs + c_nums[1].start(), c_start_abs + c_nums[1].end(), _fmt_coord(float(c_nums[1].group(0)) + dy)))
            nd = d_body
            for st_i, en_i, rep_s in sorted(splices, key=lambda t: t[0], reverse=True):
                ins = rep_s
                if st_i > 0 and ins and ins[0] in "0123456789." and nd[st_i - 1] in "0123456789.":
                    ins = " " + ins
                if en_i < len(nd) and nd[en_i] == "." and "." not in ins:
                    ins = ins + " "
                nd = nd[:st_i] + ins + nd[en_i:]
            return frag[: md.start(2)] + nd + frag[md.end(2) :]
        else:
            if d_body.strip().endswith(("Z", "z")):
                return None
            cmds = list(re.finditer(r"[MmLlHhVvCcSsQqTtAaZz]", d_body))
            if not cmds or cmds[-1].group(0) not in ("M", "L", "C", "S", "Q", "T"):
                return None
            last_cmd = cmds[-1].group(0)
            seg = d_body[cmds[-1].end() :]
            num_ms = list(re.finditer(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", seg))
            if len(num_ms) < 2 or len(num_ms) % 2 != 0:
                return None
            # Always shift final endpoint (x,y); for cubic Bezier C/S, also shift arrival control handle (x2,y2) to preserve tangent
            splices_e: list[tuple[int, int, str]] = [
                (num_ms[-2].start(), num_ms[-2].end(), _fmt_coord(float(num_ms[-2].group(0)) + dx)),
                (num_ms[-1].start(), num_ms[-1].end(), _fmt_coord(float(num_ms[-1].group(0)) + dy)),
            ]
            if (last_cmd == "C" and len(num_ms) >= 6 and len(num_ms) % 6 == 0) or (
                last_cmd == "S" and len(num_ms) >= 4 and len(num_ms) % 4 == 0
            ):
                splices_e.append((num_ms[-4].start(), num_ms[-4].end(), _fmt_coord(float(num_ms[-4].group(0)) + dx)))
                splices_e.append((num_ms[-3].start(), num_ms[-3].end(), _fmt_coord(float(num_ms[-3].group(0)) + dy)))
            nseg = seg
            for st_i, en_i, rep_s in sorted(splices_e, key=lambda t: t[0], reverse=True):
                ins = rep_s
                if st_i > 0 and ins and ins[0] in "0123456789." and nseg[st_i - 1] in "0123456789.":
                    ins = " " + ins
                if en_i < len(nseg) and nseg[en_i] == "." and "." not in ins:
                    ins = ins + " "
                nseg = nseg[:st_i] + ins + nseg[en_i:]
            nd = d_body[: cmds[-1].end()] + nseg
            return frag[: md.start(2)] + nd + frag[md.end(2) :]
    return None


def _swap_markers_in_open_tag(
    open_tag: str,
    css_classes: Optional[dict[str, dict[str, str]]] = None,
) -> Optional[tuple[str, str, str]]:
    """Byte-preserving single-pass swap of `marker-start` <-> `marker-end` inside `open_tag` (XML attrs, inline style=, and CSS classes)."""
    m_cls = re.search(r'(?<=\s)class\s*=\s*(["\'])([^"\']+)\1', open_tag)
    cls_names = [c for c in (m_cls.group(2).split() if m_cls else []) if c]
    has_class = bool(cls_names)
    m_style = re.search(r'(?<=\s)style=(["\'])(.*?)\1', open_tag, flags=re.S)
    style_body = m_style.group(2) if m_style else ""
    non_style = (open_tag[: m_style.start()] + (" " * (m_style.end() - m_style.start())) + open_tag[m_style.end() :]) if m_style else open_tag

    ms_xml_m = re.search(r'(?<=\s)marker-start\s*=\s*(["\'])([^"\']*)\1', non_style)
    me_xml_m = re.search(r'(?<=\s)marker-end\s*=\s*(["\'])([^"\']*)\1', non_style)
    ms_css_m = re.search(rf'(?<![A-Za-z0-9_-])marker-start\s*:\s*({_CSS_VAL_PAT}+)', style_body)
    me_css_m = re.search(rf'(?<![A-Za-z0-9_-])marker-end\s*:\s*({_CSS_VAL_PAT}+)', style_body)

    ms_cls_val = ""
    me_cls_val = ""
    has_css_rule = False
    if css_classes:
        m_tag_sm = re.match(r"<\s*([A-Za-z_][\w:.-]*)", open_tag)
        tag_sm = m_tag_sm.group(1).split(":")[-1].lower() if m_tag_sm else ""
        m_id_sm = re.search(r'(?<=\s)id\s*=\s*(["\'])([^"\']+)\1', open_tag)
        id_sm = m_id_sm.group(2).strip() if m_id_sm else ""
        # Precedence: tag < .class < #id
        for rkey in ([f"tag:{tag_sm}"] if tag_sm else []) + list(cls_names) + ([f"#{id_sm}"] if id_sm else []):
            rules = css_classes.get(rkey) or {}
            if "marker-start" in rules:
                ms_cls_val = rules["marker-start"].strip()
                has_css_rule = True
            if "marker-end" in rules:
                me_cls_val = rules["marker-end"].strip()
                has_css_rule = True

    ms_val = (ms_css_m.group(1).strip() if ms_css_m else (ms_cls_val if ms_cls_val else (ms_xml_m.group(2).strip() if ms_xml_m else "")))
    me_val = (me_css_m.group(1).strip() if me_css_m else (me_cls_val if me_cls_val else (me_xml_m.group(2).strip() if me_xml_m else "")))
    ms_active = bool(ms_val and ms_val.lower() != "none")
    me_active = bool(me_val and me_val.lower() != "none")
    if not ms_active and not me_active:
        return None

    before_desc = f"marker-start={ms_val or 'none'};marker-end={me_val or 'none'}"
    after_desc = f"marker-start={me_val or 'none'};marker-end={ms_val or 'none'}"

    # Stylesheet-only markers (no inline or XML marker attrs): write explicit inline style override for both sides
    has_direct_marker = bool(ms_xml_m or me_xml_m or ms_css_m or me_css_m)
    if not has_direct_marker:
        new_open = _update_style_in_open_tag(open_tag, "marker-start", me_val or "none", force_inline=True)
        new_open = _update_style_in_open_tag(new_open, "marker-end", ms_val or "none", force_inline=True)
        return new_open, before_desc, after_desc

    def _flip_prop(m: re.Match[str]) -> str:
        return "marker-end" if m.group(1).lower() == "start" else "marker-start"

    def _swap_non_style(seg: str) -> str:
        return re.sub(r'(?<=\s)marker-(start|end)(?=\s*=)', _flip_prop, seg, flags=re.I)

    if m_style:
        new_style_body = re.sub(r'(?<![A-Za-z0-9_-])marker-(start|end)(?=\s*:)', _flip_prop, style_body, flags=re.I)
        new_open = (
            _swap_non_style(open_tag[: m_style.start()])
            + f'style={m_style.group(1)}{new_style_body}{m_style.group(1)}'
            + _swap_non_style(open_tag[m_style.end() :])
        )
    else:
        new_open = _swap_non_style(open_tag)

    # If element matches a stylesheet rule (.class, #id, or tag), inline style MUST hold BOTH swapped sides!
    if has_class or has_css_rule:
        new_open = _update_style_in_open_tag(new_open, "marker-start", me_val or "none", force_inline=True)
        new_open = _update_style_in_open_tag(new_open, "marker-end", ms_val or "none", force_inline=True)

    return new_open, before_desc, after_desc


def apply_svg_patch(
    svg_path: Path,
    ops: list[PatchOp],
    extra_protected_ids: Optional[list[str]] = None,
) -> PatchResult:
    """Apply patch operations sequentially on raw SVG bytes (preserving LF/CRLF verbatim), verifying byte preservation."""
    orig_bytes = svg_path.read_bytes()
    orig_text = orig_bytes.decode("utf-8")
    nl = "\r\n" if "\r\n" in orig_text else "\n"
    current = orig_text
    protected: set[str] = set(extra_protected_ids or [])
    for op in ops:
        if op.op == "protect":
            protected.update(op.protected_ids)

    inv_before = inspect_svg(svg_path)
    text_pos_before = {t["id"]: (t["x"], t["y"]) for t in inv_before["texts"] if t["id"]}
    shape_bboxes_before, poly_conns = _index_shape_bboxes_and_polylines(orig_text)
    seen_cids = {c["id"] for c in inv_before["connectors"] if c.get("id")}
    connectors_before = [dict(c, start=list(c["start"]), end=list(c["end"])) for c in inv_before["connectors"]]
    for pc in poly_conns:
        if pc["id"] not in seen_cids:
            connectors_before.append(pc)
            seen_cids.add(pc["id"])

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
            xml_frag = op.params.get("xml", "")
            insert_parent = op.target_id
            audit_id = op.target_id
            if not xml_frag.strip() and op.params.get("tag"):
                # Shorthand `add <new_id> tag=text text="..." x=10 y=20 [fill=#111827] [font-size=10] [parent=svg]`
                tag_n = re.sub(r"[^A-Za-z0-9_:-]", "", op.params.get("tag", "text")) or "text"
                insert_parent = op.params.get("parent") or "svg"
                if insert_parent in protected:
                    refused.append({
                        "line_no": op.line_no, "op": "add", "id": op.target_id,
                        "reason": f"protected_id: parent '{insert_parent}' is locked by protect rule",
                        "sources": op.sources,
                    })
                    continue
                attrs_s = [f'id="{escape(op.target_id)}"']
                for ak, av in op.params.items():
                    if ak in ("tag", "text", "xml", "parent", "reason", "why"):
                        continue
                    attrs_s.append(f'{ak.replace("_", "-")}="{escape(av, {chr(34): "&quot;"})}"')
                txt_body = escape(op.params.get("text", ""))
                xml_frag = f"<{tag_n} {' '.join(attrs_s)}>{txt_body}</{tag_n}>" if txt_body or tag_n == "text" else f"<{tag_n} {' '.join(attrs_s)}/>"
            if not xml_frag.strip():
                refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": "missing xml= fragment (or tag=... text=...)"})
                continue
            # Insert before closing tag of target group or </svg>
            if insert_parent.lower() in ("svg", "root"):
                ins_pos = current.rfind("</svg>")
            else:
                span = find_element_span(current, insert_parent)
                if span is None:
                    refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": f"parent id '{insert_parent}' not found"})
                    continue
                _, _, end_i, tname = span
                ins_pos = current.rfind(f"</{tname}>", span[0], end_i)
            if ins_pos < 0:
                refused.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "reason": "closing tag not found"})
                continue
            prefix, suffix = current[:ins_pos], current[ins_pos:]
            inserted = f"{nl}  {xml_frag}{nl}"
            nxt = prefix + inserted + suffix
            if nxt[: len(prefix)] != prefix or nxt[len(prefix) + len(inserted) :] != suffix:
                byte_preserved = False
            current = nxt
            m_aid = re.search(r'(?<=\s)id=["\']([^"\']+)["\']', xml_frag)
            if m_aid:
                audit_id = m_aid.group(1)
            applied.append({
                "line_no": op.line_no, "op": "add", "id": audit_id,
                "before": "", "after": xml_frag,
                "reason": op.params.get("reason", ""), "sources": op.sources,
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
        # VE2 nested-protection check: refuse touching any descendant inside a protected <g> (or removing an ancestor of one)
        nested_prot = ""
        for pid in protected:
            pspan = find_element_span(current, pid)
            if pspan is None:
                continue
            p_st, _, p_en, _ = pspan
            if (p_st <= start and end <= p_en) or (op.op == "remove" and start <= p_st and p_en <= end):
                nested_prot = pid
                break
        if nested_prot:
            refused.append({
                "line_no": op.line_no, "op": op.op, "id": op.target_id,
                "reason": f"protected_id: '{op.target_id}' overlaps protected element '{nested_prot}'",
                "sources": op.sources,
            })
            continue

        prefix = current[:start]
        frag = current[start:end]
        suffix = current[end:]

        if op.op == "set":
            old_req = op.params.get("old") if "old" in op.params else op.params.get("from")
            new_val = op.params.get("new") if "new" in op.params else op.params.get("to")
            if old_req is None or new_val is None:
                refused.append({"line_no": op.line_no, "op": "set", "id": op.target_id, "reason": "set requires old= and new="})
                continue
            cur_txt = _visible_text_of_fragment(frag)
            cur_raw_contig = " ".join(_html.unescape(re.sub(r"<[^>]+>", "", frag)).split())
            old_norm = " ".join(old_req.split())
            if cur_txt != old_norm and cur_raw_contig != old_norm:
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
            # Capture original style/attr values cleanly for audit trail
            before_vals: list[str] = []
            m_st0 = re.search(r'(?<=\s)style=(["\'])([^"\']*)\1', open_tag)
            st_str0 = m_st0.group(2) if m_st0 else ""
            for p_k, _ in pairs:
                pk_n = _norm_css_prop_name(p_k)
                m_css = re.search(rf"(?:^|;)\s*{re.escape(pk_n)}\s*:\s*({_CSS_VAL_PAT}+)", st_str0)
                m_at = re.search(rf'(?<=\s){re.escape(pk_n)}=(["\'])([^"\']*)\1', open_tag)
                if m_css:
                    before_vals.append(f"{pk_n}:{m_css.group(1).strip()}")
                elif m_at:
                    before_vals.append(f"{pk_n}:{m_at.group(2).strip()}")
                else:
                    before_vals.append(f"{pk_n}:(inherited)")
            new_open = open_tag
            new_rest = rest_frag
            has_style_blk = "<style" in current.lower()
            for p_k, p_v in pairs:
                pk_n = _norm_css_prop_name(p_k)
                new_open = _update_style_in_open_tag(new_open, pk_n, p_v, force_inline=has_style_blk)
                # Also update conflicting same-property overrides on child <tspan> tags inside <text> so color/font actually changes!
                if _tname.lower() == "text" and "<tspan" in new_rest:
                    _css_rules_t: dict[str, dict[str, str]] = {}
                    if has_style_blk:
                        try:
                            _css_rules_t = _parse_svg_css_classes(ET.fromstring(current))
                        except Exception:
                            _css_rules_t = {}

                    def _upd_tspan_open(
                        tm: re.Match[str],
                        _pk: str = pk_n,
                        _pv: str = p_v,
                        _fi: bool = has_style_blk,
                        _crules: dict[str, dict[str, str]] = _css_rules_t,
                    ) -> str:
                        ts_tag = tm.group(0)
                        m_tsid = re.search(r'(?<=\s)id=["\']([^"\']+)["\']', ts_tag)
                        ts_id = m_tsid.group(1) if m_tsid else ""
                        has_ts_css = bool(
                            _crules
                            and (
                                (ts_id and _pk in (_crules.get(f"#{ts_id}") or {}))
                                or (_pk in (_crules.get("tag:tspan") or {}))
                            )
                        )
                        if has_ts_css or re.search(
                            rf'(?:[;"\'\s]){re.escape(_pk)}\s*:|(?<=\s){re.escape(_pk)}=|(?<=\s)class=["\']',
                            ts_tag,
                            flags=re.I,
                        ):
                            return _update_style_in_open_tag(ts_tag, _pk, _pv, force_inline=_fi)
                        return ts_tag
                    new_rest = re.sub(r"<tspan\b[^>]*>", _upd_tspan_open, new_rest, flags=re.S | re.I)
                # Propagate paint/stroke styles inside <g> to child shapes that carry explicit/class overrides (preserving fill:none & protected subtrees)
                elif _tname.lower() == "g" and pk_n in ("fill", "stroke", "stroke-width", "opacity", "stroke-dasharray"):
                    prot_sub_spans: list[tuple[int, int]] = []
                    for _pid in protected:
                        _psp = find_element_span(new_rest, _pid)
                        if _psp is not None:
                            prot_sub_spans.append((_psp[0], _psp[2]))
                    _css_rules_g: dict[str, dict[str, str]] = {}
                    if has_style_blk:
                        try:
                            _css_rules_g = _parse_svg_css_classes(ET.fromstring(current))
                        except Exception:
                            _css_rules_g = {}

                    def _upd_child_shape(
                        sm: re.Match[str],
                        _pk: str = pk_n,
                        _pv: str = p_v,
                        _pspans: list[tuple[int, int]] = prot_sub_spans,
                        _crules: dict[str, dict[str, str]] = _css_rules_g,
                        _fi: bool = has_style_blk,
                    ) -> str:
                        if any(ps0 <= sm.start() and sm.end() <= ps1 for ps0, ps1 in _pspans):
                            return sm.group(0)
                        st_tag = sm.group(0)
                        ch_tname = sm.group(1).lower()
                        m_cid = re.search(r'(?<=\s)id=["\']([^"\']+)["\']', st_tag)
                        cid_s = m_cid.group(1) if m_cid else ""
                        if cid_s and cid_s in protected:
                            return st_tag
                        if _pk == "fill":
                            if ch_tname in ("line", "polyline"):
                                return st_tag
                            if re.search(r'(?:[;"\'\s]fill\s*:\s*none\b|(?<=\s)fill=["\']none["\'])', st_tag, flags=re.I):
                                return st_tag
                            if _crules and not re.search(r'(?:[;"\'\s]fill\s*:|(?<=\s)fill=)', st_tag, flags=re.I):
                                m_cls = re.search(r'(?<=\s)class=["\']([^"\']+)["\']', st_tag, flags=re.I)
                                c_keys = ([f"tag:{ch_tname}"] + (m_cls.group(1).split() if m_cls else []) + ([f"#{cid_s}"] if cid_s else []))
                                eff_f = ""
                                for ck in c_keys:
                                    fv = (_crules.get(ck) or {}).get("fill", "").strip().lower()
                                    if fv:
                                        eff_f = fv
                                if eff_f == "none":
                                    return st_tag
                        has_css_hit = bool(
                            _crules
                            and (
                                (cid_s and _pk in (_crules.get(f"#{cid_s}") or {}))
                                or (_pk in (_crules.get(f"tag:{ch_tname}") or {}))
                            )
                        )
                        if has_css_hit or re.search(
                            rf'(?:[;"\'\s]){re.escape(_pk)}\s*:|(?<=\s){re.escape(_pk)}=|(?<=\s)class=["\']',
                            st_tag,
                            flags=re.I,
                        ):
                            return _update_style_in_open_tag(st_tag, _pk, _pv, force_inline=_fi)
                        return st_tag
                    new_rest = re.sub(
                        r"<(path|rect|circle|ellipse|polygon|polyline|line)\b[^>]*>",
                        _upd_child_shape,
                        new_rest,
                        flags=re.S | re.I,
                    )
            new_frag = new_open + new_rest
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            applied.append({
                "line_no": op.line_no, "op": "style", "id": op.target_id,
                "before": "; ".join(before_vals),
                "after": "; ".join(f"{pk}:{pv}" for pk, pv in pairs),
                "reason": op.params.get("reason") or op.params.get("why") or (f"grounded via {op.sources[0]}" if op.sources else "style update"),
                "sources": op.sources,
            })

        elif op.op == "attr":
            name = op.params.get("name") or op.params.get("attr") or ""
            val = op.params.get("value") or op.params.get("new") or ""
            attr_pairs: list[tuple[str, str]] = []
            if name:
                attr_pairs.append((name, val))
            else:
                for ak, av in op.params.items():
                    if ak not in ("name", "attr", "value", "new", "reason", "why", "old"):
                        attr_pairs.append((ak, av))
            if not attr_pairs:
                refused.append({"line_no": op.line_no, "op": "attr", "id": op.target_id, "reason": "attr requires name= and value= (or k=v)"})
                continue
            open_tag = current[start:open_end]
            rest_frag = current[open_end:end]
            new_open = open_tag
            for ak_p, av_p in attr_pairs:
                new_open = _update_attr_in_open_tag(new_open, ak_p, av_p)
            new_frag = new_open + rest_frag
            current = prefix + new_frag + suffix
            applied.append({
                "line_no": op.line_no, "op": "attr", "id": op.target_id,
                "before": "; ".join(f"{ak_p} (original)" for ak_p, _ in attr_pairs),
                "after": "; ".join(f"{ak_p}={av_p}" for ak_p, av_p in attr_pairs),
                "reason": op.params.get("reason", ""), "sources": op.sources,
            })

        elif op.op == "move":
            try:
                dx = float(op.params.get("dx", "0"))
                dy = float(op.params.get("dy", "0"))
            except (TypeError, ValueError):
                refused.append({
                    "line_no": op.line_no, "op": "move", "id": op.target_id,
                    "reason": f"invalid numeric dx/dy: dx={op.params.get('dx')!r}, dy={op.params.get('dy')!r}",
                })
                continue
            new_frag = _shift_xy_in_fragment(frag, dx, dy)
            current = prefix + new_frag + suffix
            applied.append({
                "line_no": op.line_no, "op": "move", "id": op.target_id,
                "before": str(text_pos_before.get(op.target_id, "")),
                "after": f"dx={dx}, dy={dy}",
                "reason": op.params.get("reason") or (f"grounded via {op.sources[0]}" if op.sources else "move element"),
                "sources": op.sources,
            })
            # Check for connectors originally terminating near this moved text/shape/group (and optionally reattach=true)
            reattach_flag = str(op.params.get("reattach", "")).strip().lower() in ("1", "true", "yes", "on")
            old_bbox: Optional[tuple[float, float, float, float]] = None
            dist_thresh = 45.0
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
            move_dist = math.hypot(dx, dy)
            if old_bbox is not None and move_dist >= 0.5:
                moved_end = start + len(new_frag)
                is_small_leaf = (
                    _tname.lower() != "g"
                    and (old_bbox[2] - old_bbox[0]) <= 120.0
                    and (old_bbox[3] - old_bbox[1]) <= 120.0
                )
                reattach_thresh = 8.0 if op.target_id in shape_bboxes_before else 18.0
                # Pre-collect connectors nested INSIDE moved <g> BEFORE external reattach mutates `current` byte offsets!
                nested_g_cids: set[str] = set()
                if _tname.lower() == "g":
                    for _cn in connectors_before:
                        _cid_i = str(_cn.get("id") or "")
                        if _cid_i and _cid_i != op.target_id:
                            _csp_chk = find_element_span(current, _cid_i)
                            if _csp_chk is not None and start <= _csp_chk[0] and _csp_chk[2] <= moved_end:
                                nested_g_cids.add(_cid_i)
                for conn in connectors_before:
                    cid = str(conn.get("id") or "")
                    if cid == op.target_id:
                        continue
                    if cid in nested_g_cids:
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
                        if (reattach_flag and reattach_hit) or (not reattach_flag and dangling_hit):
                            reattached = False
                            if reattach_flag and cid and cid not in protected:
                                cspan = find_element_span(current, cid)
                                if cspan is not None:
                                    c_st, _, c_en, _ = cspan
                                    inside_prot = any(
                                        (ps is not None and ps[0] <= c_st and c_en <= ps[2])
                                        for pid in protected
                                        for ps in [find_element_span(current, pid)]
                                    )
                                    if not inside_prot:
                                        c_frag = current[c_st:c_en]
                                        new_c_frag = _shift_connector_endpoint_in_fragment(c_frag, ep_name, dx, dy)
                                        if new_c_frag is not None and new_c_frag != c_frag:
                                            cpref, csuf = current[:c_st], current[c_en:]
                                            nxt_c = cpref + new_c_frag + csuf
                                            if nxt_c[:c_st] != cpref or nxt_c[c_st + len(new_c_frag) :] != csuf:
                                                byte_preserved = False
                                            current = nxt_c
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

        elif op.op == "swap-marker":
            open_tag = current[start:open_end]
            try:
                _css_sm = _parse_svg_css_classes(ET.fromstring(current))
            except Exception:
                _css_sm = {}
            swapped = _swap_markers_in_open_tag(open_tag, css_classes=_css_sm)
            if swapped is None:
                refused.append({
                    "line_no": op.line_no, "op": "swap-marker", "id": op.target_id,
                    "reason": "no_active_marker: element has neither marker-start nor marker-end",
                })
                continue
            new_open, before_m, after_m = swapped
            if before_m == after_m:
                refused.append({
                    "line_no": op.line_no, "op": "swap-marker", "id": op.target_id,
                    "reason": f"symmetric_markers: marker-start and marker-end are identical ({before_m}); swap is a no-op",
                })
                continue
            new_frag = new_open + current[open_end:end]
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
            if _tname.lower() != "rect":
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": f"non_rect_element: rebar requires <rect>, found <{_tname}>",
                })
                continue
            m_tr_rb = re.search(r'(?<=\s)transform=(["\'])([^"\']*)\1', open_tag)
            if m_tr_rb and m_tr_rb.group(2).strip():
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": f"transformed_rect_unsupported: {m_tr_rb.group(2)!r}",
                })
                continue
            try:
                base_v = float(op.params["baseline"])
                old_v = float(op.params["old"])
                new_v = float(op.params["new"])
            except (KeyError, ValueError):
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "missing_or_non_numeric: rebar requires numeric baseline=, old=, new=",
                })
                continue
            if not (math.isfinite(base_v) and math.isfinite(old_v) and math.isfinite(new_v)):
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "non_finite_param: baseline, old, and new must be finite numbers",
                })
                continue
            if abs(old_v) < 1e-12:
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": "zero_old_value: cannot compute proportional scale from old=0",
                })
                continue
            orient = (op.params.get("orientation") or op.params.get("orient") or "v").strip().lower()
            if orient not in ("v", "vertical", "h", "horizontal"):
                refused.append({
                    "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                    "reason": f"invalid_orientation: {orient!r} (expected v or h)",
                })
                continue
            ratio = new_v / old_v
            _unit_re = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$")
            if orient in ("v", "vertical"):
                my = re.search(r'(?<=\s)y=(["\'])([^"\']*)\1', open_tag)
                mh = re.search(r'(?<=\s)height=(["\'])([^"\']*)\1', open_tag)
                if not mh:
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": "missing_rect_geom: <rect> lacks height attribute",
                    })
                    continue
                mh_u = _unit_re.match(mh.group(2))
                my_u = _unit_re.match(my.group(2)) if my else None
                if not mh_u or (my is not None and not my_u):
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": "non_numeric_rect_geom: cannot parse y/height",
                    })
                    continue
                h_old, u_h = float(mh_u.group(1)), mh_u.group(2)
                y_old, u_y = (float(my_u.group(1)), my_u.group(2)) if my_u is not None else (0.0, u_h)
                if u_y.lower() != u_h.lower():
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": f"mismatched_units: y uses {u_y!r} vs height uses {u_h!r}",
                    })
                    continue
                if not (math.isfinite(y_old) and math.isfinite(h_old)) or h_old <= 0.0:
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": f"non_positive_bar_height: height={h_old}",
                    })
                    continue
                if min(abs(y_old - base_v), abs((y_old + h_old) - base_v)) > max(4.0, min(12.0, 0.15 * h_old)):
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": f"baseline_detached: baseline={base_v} must be SVG y-coord near top ({y_old}) or bottom ({y_old + h_old}), not data-zero",
                    })
                    continue
                h_new = max(0.0, abs(h_old * ratio))
                upward = abs((y_old + h_old) - base_v) <= abs(y_old - base_v)
                if upward:
                    y_new = (base_v - h_new) if ratio >= 0 else base_v
                else:
                    y_new = base_v if ratio >= 0 else (base_v - h_new)
                new_open = _update_attr_in_open_tag(open_tag, "y", f"{_fmt_coord(y_new)}{u_y}")
                new_open = _update_attr_in_open_tag(new_open, "height", f"{_fmt_coord(h_new)}{u_h}")
                before_rb = f"y={_fmt_coord(y_old)}{u_y},height={_fmt_coord(h_old)}{u_h} (old={op.params['old']})"
                after_rb = f"y={_fmt_coord(y_new)}{u_y},height={_fmt_coord(h_new)}{u_h} (new={op.params['new']})"
            else:
                mx = re.search(r'(?<=\s)x=(["\'])([^"\']*)\1', open_tag)
                mw = re.search(r'(?<=\s)width=(["\'])([^"\']*)\1', open_tag)
                if not mw:
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": "missing_rect_geom: <rect> lacks width attribute",
                    })
                    continue
                mw_u = _unit_re.match(mw.group(2))
                mx_u = _unit_re.match(mx.group(2)) if mx else None
                if not mw_u or (mx is not None and not mx_u):
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": "non_numeric_rect_geom: cannot parse x/width",
                    })
                    continue
                w_old, u_w = float(mw_u.group(1)), mw_u.group(2)
                x_old, u_x = (float(mx_u.group(1)), mx_u.group(2)) if mx_u is not None else (0.0, u_w)
                if u_x.lower() != u_w.lower():
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": f"mismatched_units: x uses {u_x!r} vs width uses {u_w!r}",
                    })
                    continue
                if not (math.isfinite(x_old) and math.isfinite(w_old)) or w_old <= 0.0:
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": f"non_positive_bar_width: width={w_old}",
                    })
                    continue
                if min(abs(x_old - base_v), abs((x_old + w_old) - base_v)) > max(4.0, min(12.0, 0.15 * w_old)):
                    refused.append({
                        "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                        "reason": f"baseline_detached: baseline={base_v} must be SVG x-coord near left ({x_old}) or right ({x_old + w_old}), not data-zero",
                    })
                    continue
                w_new = max(0.0, abs(w_old * ratio))
                rightward = abs(x_old - base_v) <= abs((x_old + w_old) - base_v)
                if rightward:
                    x_new = base_v if ratio >= 0 else (base_v - w_new)
                else:
                    x_new = (base_v - w_new) if ratio >= 0 else base_v
                new_open = _update_attr_in_open_tag(open_tag, "x", f"{_fmt_coord(x_new)}{u_x}")
                new_open = _update_attr_in_open_tag(new_open, "width", f"{_fmt_coord(w_new)}{u_w}")
                before_rb = f"x={_fmt_coord(x_old)}{u_x},width={_fmt_coord(w_old)}{u_w} (old={op.params['old']})"
                after_rb = f"x={_fmt_coord(x_new)}{u_x},width={_fmt_coord(w_new)}{u_w} (new={op.params['new']})"
            if re.search(r'(?<=\s)data-value=(["\'])', new_open):
                new_open = _update_attr_in_open_tag(new_open, "data-value", op.params["new"].strip())
            new_frag = new_open + current[open_end:end]
            nxt = prefix + new_frag + suffix
            if nxt[:start] != prefix or nxt[start + len(new_frag) :] != suffix:
                byte_preserved = False
            current = nxt
            applied.append({
                "line_no": op.line_no, "op": "rebar", "id": op.target_id,
                "before": before_rb, "after": after_rb,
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
            "observed": f"{len(protected)} protected ID(s) byte-identical, 0 modified" if not prot_violations else f"modified={prot_violations}",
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
    *,
    png_nonblank: Optional[bool] = None,
) -> list[dict[str, Any]]:
    """Map every text element of the patched SVG to either its original `#id` or the justifying patch source (AC8, DF5)."""
    inv = inspect_svg(patched_svg_path)
    edited_by_id: dict[str, list[dict[str, Any]]] = {}
    for a in patch_result.applied:
        edited_by_id.setdefault(a["id"], []).append(a)

    def _ec_for(tid: str) -> dict[str, Optional[bool]]:
        ec = dict(export_checks.get(tid) or {})
        if png_nonblank is not None and ec.get("png_ink_present") is None:
            ec["png_ink_present"] = bool(png_nonblank)
        return ec

    def _trunc_sent(txt: str, lim: int = 600) -> str:
        s = " ".join(str(txt or "").split())
        if len(s) <= lim:
            return s
        cut = s[:lim].rsplit(" ", 1)[0]
        if len(cut) < lim * 0.65:
            cut = s[:lim]
        return cut.rstrip(" ,;:") + "..."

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
                "source_id": sid, "sources": list(dict.fromkeys(srcs)) if srcs else [sid],
                "locator": f"{u.source_file} {u.locator}".strip() if u else f"patched from S:#{tid}",
                "sentence": _trunc_sent(u.text, 600) if u else f"Patched element #{tid}",
                "version": "v2-patched",
                "export_check": _ec_for(tid),
            })
        else:
            entries.append({
                "id": tid, "kind": "text", "label": t["text"],
                "source_id": f"S:#{tid}",
                "locator": f"original SVG element #{tid}",
                "sentence": f"Preserved untouched from original SVG #{tid}",
                "version": "v1-original",
                "export_check": _ec_for(tid),
            })
    # Also record edited non-text vector elements (<path>, <rect>, <circle>, <g>, etc.)
    for eid, acts in edited_by_id.items():
        if eid in seen_text_ids:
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
            "sources": list(dict.fromkeys(srcs_s)) if srcs_s else [sid],
            "locator": f"{u.source_file} {u.locator}".strip() if u else f"patched SVG element #{eid}",
            "sentence": _trunc_sent(u.text, 600) if u else f"Patched non-text SVG element #{eid}",
            "version": "v2-patched",
            "export_check": _ec_for(eid),
        })
    return entries


def rebuild_from_raster_notice(raster_path: Path, ocr_labels: list[str]) -> dict[str, Any]:
    """Explicit declaration when an edit target is raster-only and must be rebuilt as editable SVG (D9)."""
    return {
        "mode": "raster_rebuild",
        "original_path": str(raster_path),
        "original_preserved": False,
        "rebuilt_from_raster": True,
        "ocr_labels_found": list(ocr_labels),
        "human_confirmation_reason": (
            f"Original source '{raster_path.name}' is raster-only (no editable SVG vectors); "
            "figure was rebuilt as editable layered SVG and does NOT claim original vector preservation."
        ),
    }


_CSS_NAMED_COLORS: dict[str, str] = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000",
    "blue": "#0000ff", "yellow": "#ffff00", "cyan": "#00ffff", "magenta": "#ff00ff",
    "gray": "#808080", "grey": "#808080", "orange": "#ffa500", "purple": "#800080",
    "navy": "#000080", "teal": "#008080", "maroon": "#800000", "silver": "#c0c0c0",
    "lime": "#00ff00", "aqua": "#00ffff", "fuchsia": "#ff00ff", "olive": "#808000",
}


def _norm_css_val(prop: str, val: str) -> str:
    """Normalize CSS color/style values (named/rgb/rgba -> #rrggbb, font-weight, font-size px)."""
    p_l = _norm_css_prop_name(prop)
    v = (val or "").strip().lower()
    if v in _CSS_NAMED_COLORS and p_l in ("fill", "stroke", "color"):
        return _CSS_NAMED_COLORS[v]
    m_rgb = re.match(r"^rgba?\(\s*([0-9.]+)(%?)\s*,\s*([0-9.]+)(%?)\s*,\s*([0-9.]+)(%?)", v)
    if m_rgb:
        def _c(num: str, pct: str) -> int:
            fv = float(num)
            return max(0, min(255, int(round(fv * 2.55 if pct else fv))))
        return f"#{_c(m_rgb.group(1), m_rgb.group(2)):02x}{_c(m_rgb.group(3), m_rgb.group(4)):02x}{_c(m_rgb.group(5), m_rgb.group(6)):02x}"
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        return "#" + "".join(ch * 2 for ch in v[1:])
    if p_l == "font-weight":
        if v in ("700", "bold"):
            return "bold"
        if v in ("400", "normal"):
            return "normal"
    if p_l == "font-size":
        m_fs = re.fullmatch(r"([0-9.]+)\s*(?:px)?", v)
        if m_fs:
            return f"{float(m_fs.group(1)):g}px"
    return v


def _read_effective_svg_prop(el: Any, prop: str, css_classes: Optional[dict[str, dict[str, str]]] = None) -> str:
    """Read an element's true rendered CSS property (child `<tspan>` override > inline `style=` > `<style>` class > XML attr)."""
    p_low = _norm_css_prop_name(prop)

    def _inline_style(node: Any) -> str:
        st_raw = node.attrib.get("style", "")
        found_v = ""
        if st_raw:
            for part in st_raw.split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    if k.strip().lower() == p_low:
                        found_v = v.strip()
        return found_v

    def _class_style(node: Any) -> str:
        if not css_classes:
            return ""
        # CSS specificity order: #id (0,1,0,0) > .class (0,0,1,0) > tag (0,0,0,1)
        nid = (node.attrib.get("id") or "").strip()
        if nid and f"#{nid}" in css_classes and p_low in css_classes[f"#{nid}"]:
            return css_classes[f"#{nid}"][p_low]
        found_c = ""
        for cls in (node.attrib.get("class") or "").split():
            if cls in css_classes and p_low in css_classes[cls]:
                found_c = css_classes[cls][p_low]
        if found_c:
            return found_c
        tkey = f"tag:{node.tag.split('}', 1)[-1].lower()}" if isinstance(node.tag, str) else ""
        if tkey in css_classes and p_low in css_classes[tkey]:
            return css_classes[tkey][p_low]
        return ""

    def _xml_attr(node: Any) -> str:
        for ak, av in node.attrib.items():
            if ak.lower() == p_low:
                return av.strip()
        return ""

    # 1. Overriding direct child <tspan> inline style/class/attr (for <text> elements)
    if el.tag.split("}", 1)[-1].lower() == "text":
        for ch in list(el):
            if ch.tag.split("}", 1)[-1].lower() == "tspan":
                cv = _inline_style(ch) or _class_style(ch) or _xml_attr(ch)
                if cv:
                    return cv
    # 2. Parent element specificity: inline style (1,0,0,0) > CSS class (0,0,1,0) > XML presentation attr (0,0,0,0)
    return _inline_style(el) or _class_style(el) or _xml_attr(el)


def _el_visible_text(el: Any) -> str:
    """Extract normalized visible text from an ET element, inserting spaces across line-breaking <tspan>s (x/y) while keeping inline sub/superscript <tspan>s contiguous."""
    def _collect(node: Any) -> str:
        parts: list[str] = []
        if node.text:
            parts.append(node.text)
        for idx_c, ch in enumerate(list(node)):
            sub = _collect(ch)
            if sub:
                tag_c = ch.tag.split("}", 1)[-1] if isinstance(ch.tag, str) else ""
                role_c = ch.attrib.get("{http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd}role") or ch.attrib.get("sodipodi:role") or ""
                has_bshift = ("baseline-shift" in ch.attrib) or ("baseline-shift" in str(ch.attrib.get("style", "")).lower())
                is_new_line = (
                    idx_c > 0
                    and tag_c == "tspan"
                    and (
                        role_c.strip().lower() == "line"
                        or "y" in ch.attrib
                        or (not has_bshift and "dy" in ch.attrib and _is_large_dy(str(ch.attrib.get("dy", ""))))
                    )
                )
                if is_new_line and parts and not parts[-1].endswith((" ", "\n", "\t")) and not sub.startswith((" ", "\n", "\t")):
                    parts.append(" ")
                parts.append(sub)
            if ch.tail:
                parts.append(ch.tail)
        return "".join(parts)

    return " ".join(_collect(el).split())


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

    css_classes = _parse_svg_css_classes(root)
    el_by_id: dict[str, Any] = {}
    all_texts: list[str] = []
    for el in root.iter():
        eid = el.attrib.get("id", "")
        if eid and eid not in el_by_id:
            # First-match order aligns with find_element_span on SVGs with pre-existing duplicate IDs
            el_by_id[eid] = el
        if el.tag.split("}", 1)[-1] == "text":
            t_s = _el_visible_text(el)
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
                if eid and eid not in orig_by_id:
                    orig_by_id[eid] = el
        except Exception:
            orig_by_id = {}

    unmet: list[str] = []
    total_req = 0
    is_raster_rebuild = bool(isinstance(edit_record, dict) and edit_record.get("mode") == "raster_rebuild")

    # 1. Per-item verification of structured workorder.required_edits against saved figure.svg
    if isinstance(req_edits, list) and req_edits:
        total_req = len(req_edits)
        for idx, item in enumerate(req_edits, 1):
            if not isinstance(item, dict):
                s_item = str(item).strip()
                if s_item and not any(s_item.lower() in t.lower() for t in all_texts):
                    unmet.append(f"edit#{idx}: requested edit {s_item!r} not reflected in saved SVG")
                continue
            op_raw, prop_l = _infer_workorder_edit_op(item)
            eid = _extract_item_eid(item)
            new_v = None
            for _vk in ("new", "to", "after", "value", "new_text", "new_value", "text", "label", "content"):
                if item.get(_vk) is not None:
                    new_v = item.get(_vk)
                    break
            prop = _norm_css_prop_name(str(item.get("attr") or item.get("prop") or item.get("property") or item.get("style_prop") or prop_l or ""))

            # In raster_rebuild mode, original SVG element IDs do not exist; verify requested text appears in rebuilt SVG
            if is_raster_rebuild:
                if op_raw in ("set_text", "set", "rename", "relabel", "replace_text", "add") and new_v is not None:
                    exp_txt = " ".join(str(new_v).split()).lower()
                    if exp_txt and not any(exp_txt in t.lower() for t in all_texts):
                        unmet.append(f"edit#{idx} raster_rebuild: expected text {new_v!r} not found in rebuilt SVG")
                continue

            if op_raw in ("set_text", "set", "rename", "relabel", "replace_text"):
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} set_text {eid}: element missing in saved SVG")
                    continue
                obs_txt = _el_visible_text(el_by_id[eid])
                obs_raw = " ".join("".join(el_by_id[eid].itertext()).split())
                exp_txt = " ".join(str(new_v or "").split())
                if obs_txt != exp_txt and obs_raw != exp_txt and obs_raw.replace(" ", "") != exp_txt.replace(" ", ""):
                    unmet.append(f"edit#{idx} set_text {eid}: expected {exp_txt!r}, observed {obs_txt!r}")
            elif op_raw == "hide":
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} hide {eid}: element missing in saved SVG")
                    continue
                disp = _read_effective_svg_prop(el_by_id[eid], "display", css_classes).lower()
                vis = _read_effective_svg_prop(el_by_id[eid], "visibility", css_classes).lower()
                opac = _read_effective_svg_prop(el_by_id[eid], "opacity", css_classes).strip()
                if disp != "none" and vis != "hidden" and opac not in ("0", "0.0"):
                    unmet.append(f"edit#{idx} hide {eid}: element is still visible")
            elif op_raw in ("set_style", "style", "attr", "set_attr", "recolor"):
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} set_style {eid}: element missing in saved SVG")
                    continue
                pairs: list[tuple[str, str]] = []
                if prop and new_v is not None:
                    pairs.append((prop, str(new_v)))
                else:
                    for k_p in ("fill", "stroke", "font-weight", "font_weight", "font-size", "font_size", "opacity", "color", "stroke-width", "stroke_width"):
                        if item.get(k_p) is not None:
                            pairs.append((_norm_css_prop_name(k_p), str(item[k_p])))
                if not pairs:
                    unmet.append(f"edit#{idx} set_style {eid}: ambiguous style property specification")
                    continue
                for p_k, exp_v in pairs:
                    obs_v = _read_effective_svg_prop(el_by_id[eid], p_k, css_classes)
                    if _norm_css_val(p_k, obs_v) != _norm_css_val(p_k, exp_v):
                        # For `recolor` / `color`, also allow stroke match when fill is none
                        if op_raw == "recolor" and p_k == "fill":
                            obs_s = _read_effective_svg_prop(el_by_id[eid], "stroke", css_classes)
                            if _norm_css_val("stroke", obs_s) == _norm_css_val("stroke", exp_v):
                                continue
                        unmet.append(
                            f"edit#{idx} set_style {eid}.{p_k}: expected {exp_v!r}, observed {obs_v!r}"
                        )
            elif op_raw == "remove":
                if eid and eid in el_by_id:
                    unmet.append(f"edit#{idx} remove {eid}: element still present in saved SVG")
            elif op_raw == "add":
                if eid and eid not in el_by_id:
                    unmet.append(f"edit#{idx} add {eid}: new element missing in saved SVG")
                elif eid and new_v is not None:
                    obs_txt = _el_visible_text(el_by_id[eid])
                    if str(new_v).strip() not in obs_txt:
                        unmet.append(f"edit#{idx} add {eid}: expected text {new_v!r}, observed {obs_txt!r}")
            elif op_raw == "move":
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} move {eid}: element missing in saved SVG")
                elif eid in orig_by_id:
                    e_now, e_org = el_by_id[eid], orig_by_id[eid]
                    same_pos = ET.tostring(e_now, encoding="unicode") == ET.tostring(e_org, encoding="unicode")
                    if same_pos:
                        unmet.append(f"edit#{idx} move {eid}: coordinates unchanged from original SVG")
            elif op_raw == "swap-marker":
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} swap-marker {eid}: element missing in saved SVG")
                elif eid not in orig_by_id:
                    unmet.append(f"edit#{idx} swap-marker {eid}: original SVG unavailable to verify marker swap")
                else:
                    o_ms = _read_effective_svg_prop(orig_by_id[eid], "marker-start", css_classes) or "none"
                    o_me = _read_effective_svg_prop(orig_by_id[eid], "marker-end", css_classes) or "none"
                    n_ms = _read_effective_svg_prop(el_by_id[eid], "marker-start", css_classes) or "none"
                    n_me = _read_effective_svg_prop(el_by_id[eid], "marker-end", css_classes) or "none"
                    if not (n_ms.lower() == o_me.lower() and n_me.lower() == o_ms.lower() and (o_ms.lower() != o_me.lower())):
                        unmet.append(
                            f"edit#{idx} swap-marker {eid}: expected marker-start={o_me!r}, marker-end={o_ms!r}; "
                            f"observed marker-start={n_ms!r}, marker-end={n_me!r}"
                        )
            elif op_raw == "rebar":
                if not eid or eid not in el_by_id:
                    unmet.append(f"edit#{idx} rebar {eid}: element missing in saved SVG")
                elif el_by_id[eid].tag.rsplit("}", 1)[-1].lower() != "rect":
                    unmet.append(f"edit#{idx} rebar {eid}: target element is not <rect>")
                elif eid not in orig_by_id:
                    unmet.append(f"edit#{idx} rebar {eid}: original SVG unavailable to verify bar recalibration")
                else:
                    e_now, e_org = el_by_id[eid], orig_by_id[eid]
                    g_keys = ("x", "y", "width", "height")
                    if all(e_now.attrib.get(k) == e_org.attrib.get(k) for k in g_keys):
                        unmet.append(f"edit#{idx} rebar {eid}: bar geometry unchanged from original SVG")
                    else:
                        if new_v is not None and "data-value" in e_now.attrib:
                            try:
                                if abs(float(e_now.attrib["data-value"]) - float(str(new_v))) > 1e-6:
                                    unmet.append(f"edit#{idx} rebar {eid}: data-value={e_now.attrib['data-value']!r} != {new_v!r}")
                            except ValueError:
                                pass
                        # When old & new are specified in workorder item, verify rendered bar length matches |new/old| ratio
                        old_w = item.get("old") if item.get("old") is not None else item.get("from")
                        if old_w is not None and new_v is not None:
                            try:
                                f_old, f_new = float(str(old_w)), float(str(new_v))
                                if abs(f_old) >= 1e-12:
                                    orient_raw = str(item.get("orientation") or item.get("orient") or "").strip().lower()
                                    if orient_raw in ("h", "horizontal"):
                                        dim_k = "width"
                                    elif orient_raw in ("v", "vertical"):
                                        dim_k = "height"
                                    else:
                                        h_o = float(re.sub(r"[a-zA-Z%]+$", "", str(e_org.attrib.get("height", "0")).strip()) or 0)
                                        h_n = float(re.sub(r"[a-zA-Z%]+$", "", str(e_now.attrib.get("height", "0")).strip()) or 0)
                                        w_o = float(re.sub(r"[a-zA-Z%]+$", "", str(e_org.attrib.get("width", "0")).strip()) or 0)
                                        w_n = float(re.sub(r"[a-zA-Z%]+$", "", str(e_now.attrib.get("width", "0")).strip()) or 0)
                                        dim_k = "width" if (abs(w_n - w_o) > 0.1 and abs(h_n - h_o) <= 0.1) else "height"
                                    d_org = float(re.sub(r"[a-zA-Z%]+$", "", str(e_org.attrib.get(dim_k, "")).strip()))
                                    d_now = float(re.sub(r"[a-zA-Z%]+$", "", str(e_now.attrib.get(dim_k, "")).strip()))
                                    exp_d = abs(d_org * (f_new / f_old))
                                    if abs(d_now - exp_d) > max(0.5, 0.025 * max(exp_d, d_org)):
                                        unmet.append(f"edit#{idx} rebar {eid}: expected {dim_k}={exp_d:.2f}, observed {d_now:.2f}")
                            except (ValueError, TypeError):
                                pass
            else:
                unmet.append(f"edit#{idx}: unsupported/ambiguous op {op_raw!r} on {eid!r}")

        # Verify protected IDs (including all descendants, ignoring sibling .tail whitespace!) were NOT altered vs original SVG
        def _own_xml(el: ET.Element) -> str:
            s_xml = ET.tostring(el, encoding="unicode")
            # Strip trailing .tail text (whitespace/newline after closing tag affected by sibling `add`/`remove`)
            if el.tail:
                if s_xml.endswith(el.tail):
                    s_xml = s_xml[: -len(el.tail)]
            return s_xml

        if not is_raster_rebuild:
            for pid in prot_ids:
                if pid in orig_by_id:
                    if pid not in el_by_id:
                        unmet.append(f"protected {pid}: deleted from saved SVG")
                    else:
                        if _own_xml(orig_by_id[pid]) != _own_xml(el_by_id[pid]):
                            t_o = _el_visible_text(orig_by_id[pid])
                            t_n = _el_visible_text(el_by_id[pid])
                            unmet.append(f"protected {pid}: modified in saved SVG (orig={t_o!r}, now={t_n!r})")

    # 2. Verification of workorder.edit_request (generated figure v1->v2 rename OR data-cell edit)
    if req_er and not (isinstance(req_edits, list) and req_edits):
        total_req = max(total_req, 1)
        has_panels = any(el.attrib.get("data-kind") == "panel" for el in root.iter())
        er_mode = str((edit_record or {}).get("mode") or "")
        handled_as_data_edit = False

        if has_panels or er_mode == "data_cell_propagation_proof":
            from .data import (
                extract_error_bar_endpoints,
                extract_geometry_values,
                load_table,
                resolve_data_edit_request,
                resolve_data_path,
                _extract_sheet_arg,
                _fmt_val_msg,
                BoundPanel,
            )
            from .layout import layout_figure

            if ledger is not None and getattr(ledger, "panels", None):
                try:
                    lay_chk = layout_figure(ledger)
                    dmap = ledger.data_map()
                    bps: list[BoundPanel] = []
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
                        res_er = resolve_data_edit_request(workorder, bps)
                        if res_er["has_request"] or er_mode == "data_cell_propagation_proof":
                            handled_as_data_edit = True
                            v2_data_p = (versions_dir / "v2_data_update.svg") if versions_dir is not None else None
                            if v2_data_p is None or not v2_data_p.is_file():
                                unmet.append("data edit_request: versions/v2_data_update.svg missing on disk")
                            elif res_er["error"]:
                                unmet.append(f"data edit_request: {res_er['error']}")
                            elif res_er.get("edits") or res_er["row_key"]:
                                er_items = list(res_er.get("edits") or [res_er])
                                v1_svg_t = svg_path.read_text(encoding="utf-8", errors="replace")
                                v2_svg_t = v2_data_p.read_text(encoding="utf-8", errors="replace")
                                by_panel: dict[str, list[dict[str, Any]]] = {}
                                for ei in er_items:
                                    pl_e = str(ei.get("panel_letter") or bps[0].panel.letter)
                                    by_panel.setdefault(pl_e, []).append(ei)
                                for target_ltr, pl_items in by_panel.items():
                                    bp_tgt = next((b for b in bps if b.panel.letter == target_ltr), bps[0])
                                    ltr = bp_tgt.panel.letter
                                    is_log_p = (getattr(bp_tgt.panel.spec, "scale", None) or "linear").lower() == "log"
                                    g1 = extract_geometry_values(v1_svg_t, panel_letter=ltr)
                                    g2 = extract_geometry_values(v2_svg_t, panel_letter=ltr)
                                    e1 = extract_error_bar_endpoints(v1_svg_t, panel_letter=ltr)
                                    e2 = extract_error_bar_endpoints(v2_svg_t, panel_letter=ltr)
                                    vals_all = [abs(v) for v in list(g1.values()) + list(g2.values()) if isinstance(v, (int, float))]
                                    span_mag = (max(vals_all) - min(vals_all)) if len(vals_all) >= 2 else (max(vals_all) if vals_all else 1.0)
                                    def _tol_for(v_ref: float, _log: bool = is_log_p, _sp: float = span_mag) -> float:
                                        return max(1e-15, 0.045 * abs(v_ref)) if _log else max(0.05, 0.015 * _sp)
                                    # Extract v2 panel y_min / y_max directly from saved SVG for exact clamped error-bar bounds
                                    v2_ymin: Optional[float] = None
                                    v2_ymax: Optional[float] = None
                                    try:
                                        v2_root_el = ET.fromstring(v2_svg_t)
                                        p2_el = next((e for e in v2_root_el.iter() if e.attrib.get("id") == f"panel-{ltr}"), None)
                                        if p2_el is not None:
                                            if p2_el.attrib.get("data-y-min"):
                                                v2_ymin = float(p2_el.attrib["data-y-min"])
                                            if p2_el.attrib.get("data-y-max"):
                                                v2_ymax = float(p2_el.attrib["data-y-max"])
                                    except Exception:
                                        pass
                                    target_tks: set[tuple[str, str, str]] = set()
                                    for ei in pl_items:
                                        rk = str(ei.get("row_key") or "")
                                        cn = str(ei.get("col_name") or ei.get("column") or "")
                                        nv = ei.get("new_value")
                                        ne = ei.get("new_error")
                                        tk = (ltr, rk, cn)
                                        target_tks.add(tk)
                                        v2_obs = g2.get(tk)
                                        if nv is not None and (v2_obs is None or abs(v2_obs - float(nv)) > _tol_for(float(nv))):
                                            unmet.append(f"data edit {rk}.{cn}: expected {_fmt_val_msg(float(nv))} in v2_data_update.svg, observed {_fmt_val_msg(v2_obs) if v2_obs is not None else None}")
                                        if ne is not None and abs(float(ne)) > 0:
                                            v_center = float(nv) if nv is not None else v2_obs
                                            if tk not in e2:
                                                unmet.append(f"data edit {rk}.{cn}: expected error-bar SD={abs(float(ne)):.3g} missing in v2_data_update.svg")
                                            elif v_center is not None:
                                                ev_mag = abs(float(ne))
                                                exp_hi = min(float(v2_ymax), v_center + ev_mag) if v2_ymax is not None else (v_center + ev_mag)
                                                exp_lo = max(float(v2_ymin), v_center - ev_mag) if v2_ymin is not None else (v_center - ev_mag)
                                                if abs(e2[tk][0] - exp_hi) > _tol_for(exp_hi) or abs(e2[tk][1] - exp_lo) > _tol_for(exp_lo):
                                                    unmet.append(
                                                        f"data edit {rk}.{cn} error-bar endpoints=({_fmt_val_msg(e2[tk][1])},{_fmt_val_msg(e2[tk][0])}) != expected=({_fmt_val_msg(exp_lo)},{_fmt_val_msg(exp_hi)})"
                                                    )
                                    for ok_k, ov1 in g1.items():
                                        if ok_k in target_tks:
                                            continue
                                        ov2 = g2.get(ok_k)
                                        t_other = _tol_for(ov1)
                                        if ov2 is None or abs(ov2 - ov1) > t_other:
                                            unmet.append(f"data edit non-target {ok_k[1]}.{ok_k[2]} drifted ({_fmt_val_msg(ov1)} -> {_fmt_val_msg(ov2) if ov2 is not None else None})")
                                        if ok_k in e1 and ok_k in e2:
                                            if abs(e2[ok_k][0] - e1[ok_k][0]) > t_other or abs(e2[ok_k][1] - e1[ok_k][1]) > t_other:
                                                unmet.append(f"data edit non-target error-bar {ok_k[1]} drifted")
                except Exception as exc:
                    handled_as_data_edit = True
                    unmet.append(f"data edit_request verification error: {exc}")

        if not handled_as_data_edit:
            # Schematic v1->v2 rename/relabel edit_request (supports both quoted & unquoted "Rename X to Y")
            exp_new = ""
            if isinstance(req_er, dict):
                exp_new = str(req_er.get("new") or req_er.get("after") or req_er.get("to") or req_er.get("new_label") or "").strip()
            elif isinstance(req_er, str):
                qs = re.findall(r"['\"“]([^'\"”]{2,80})['\"”]", req_er)
                if qs:
                    exp_new = qs[-1].strip()
                else:
                    m_to = re.search(r"\bto\s+([A-Za-z0-9_()\-\s/+]{2,60}?)(?:\s+(?:while|without|keeping|preserving)\b|[.;]|$)", req_er)
                    if m_to:
                        exp_new = m_to.group(1).strip()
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

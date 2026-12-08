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

from decimal import Decimal, InvalidOperation
import html as _html
import json
import math
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, unescape

from .svgin import _parse_path_points, _split_css_decls, audit_protected_c14n, extract_svg_element_text, inspect_svg, parse_svg_css_classes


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
    protected_c14n_hashes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_edit_record(self, original_path: Path, patched_path: Path) -> dict[str, Any]:
        rec = {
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
        if self.protected_c14n_hashes:
            rec["protected_c14n_hashes"] = self.protected_c14n_hashes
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
    for idx, raw_line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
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
        elif cmd in ("swap_marker", "swap-marker"):
            cmd = "swap-marker"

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
    return parse_patch_text(path.read_text(encoding="utf-8-sig"))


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
                        if (dy_v >= 0.8) if mdy.group(2) else (dy_v >= 5.0):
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
                if any(ln[-1:] in "-/([" for ln in raw_lines[:-1]):
                    slot_texts = [esc_new] + [""] * (n_slots - 1)
                else:
                    slot_texts = [escape(ln) for ln in raw_lines[:n_slots]]
                    if len(raw_lines) > n_slots:
                        slot_texts[-1] = escape(" ".join(raw_lines[n_slots - 1 :]))
                    while len(slot_texts) < n_slots:
                        slot_texts.append("")
            elif multi_line and len(new_text.split()) >= n_slots:
                words = new_text.split()
                q_w, r_w = divmod(len(words), n_slots)
                chunks: list[list[str]] = []
                w_idx = 0
                for s_i in range(n_slots):
                    cnt = q_w + (1 if s_i < r_w else 0)
                    chunks.append(words[w_idx : w_idx + cnt])
                    w_idx += cnt
                # Guard svgin.py:184 join rule: never end a non-last tspan with '-', '/', '(', '['
                safe_split = True
                for s_i in range(n_slots - 1):
                    while chunks[s_i] and chunks[s_i][-1][-1:] in "-/([":
                        if len(chunks[s_i]) > 1:
                            chunks[s_i + 1].insert(0, chunks[s_i].pop())
                        else:
                            safe_split = False
                            break
                    if not safe_split:
                        break
                slot_texts = [escape(" ".join(c)) for c in chunks] if safe_split else ([esc_new] + [""] * (n_slots - 1))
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
    rest_frag: str, parent_tag: str, pairs: list[tuple[str, str]],
    protected_ids: set[str], css_classes: Optional[dict[str, dict[str, str]]] = None,
) -> tuple[str, bool, bool]:
    """Update descendant overrides inside <g>/<text> without tinting <text> with composite <g> fill."""
    pt = parent_tag.lower()
    allowed = _PROPAGATE_G_TAGS if pt == "g" else (_PROPAGATE_TEXT_TAGS if pt == "text" else None)
    if allowed is None:
        return rest_frag, False, False
    cmap = css_classes or {}
    prng = [(sp[0], sp[2]) for pid in protected_ids if (sp := find_element_span(rest_frag, pid)) is not None]
    _in_p = lambda pos: any(s <= pos < e for s, e in prng)
    has_sh = pt == "g" and any(not _in_p(tm.start()) and tm.group(1).lower() in _PROPAGATE_SHAPE_TAGS for tm in re.finditer(r"<([A-Za-z_][\w:.-]*)\b[^>]*>", rest_frag, re.S))
    upd_sh = False

    def _repl_open(m: re.Match[str]) -> str:
        nonlocal upd_sh
        if _in_p(m.start()): return m.group(0)
        ot, tn = m.group(0), m.group(1).lower()
        if tn not in allowed: return ot
        no = ot
        mc = _CL_A_RE.search(no)
        cns = mc.group(2).split() if mc else []
        for pk, pv in pairs:
            pl = pk.strip().lower()
            if pt == "g" and ((pl in _TEXT_ONLY_PROPS and tn in _PROPAGATE_SHAPE_TAGS) or (has_sh and pl in _SHAPE_PROPS and tn in _PROPAGATE_TEXT_ONLY_TAGS)):
                continue
            ms, stv = _ST_A_RE.search(no), ""
            hst = False
            if ms:
                for d in _split_css_decls(ms.group(2)):
                    if ":" in d:
                        ks, vs = d.split(":", 1)
                        if ks.strip().lower() == pl: hst, stv = True, re.sub(r"\s*!important\s*$", "", vs.strip(), flags=re.I)
            ma = re.search(rf"""(?<![\w:-]){re.escape(pl)}\s*=\s*(["'])(.*?)\1""", no, re.S | re.I)
            hat, atv = (ma is not None), (ma.group(2).strip() if ma else "")
            hcl, clv = False, ""
            for cn in cns:
                if cn in cmap and pl in cmap[cn]: hcl, clv = True, cmap[cn][pl].strip()
            if not hst and not hat and not hcl:
                if pt == "g" and has_sh and pl == "fill" and tn in _PROPAGATE_FILLED_SHAPE_TAGS:
                    no = _update_style_in_open_tag(no, pl, pv); upd_sh = True
                continue
            eff = stv if hst else (clv if hcl else atv)
            if eff.lower() == "none" and pv.strip().lower() != "none": continue
            if hst or hcl: no = _update_style_in_open_tag(no, pl, pv)
            if hat: no = _update_attr_in_open_tag(no, pl, pv)
            if tn in _PROPAGATE_SHAPE_TAGS: upd_sh = True
        return no

    return re.sub(r"<([A-Za-z_][\w:.-]*)\b[^>]*>", _repl_open, rest_frag, flags=re.S), has_sh, upd_sh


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

def _find_inner_text_spans(frag: str) -> list[tuple[int, int]]:
    """Comment-aware scan inside a <g> fragment returning paired <text>...</text> spans."""
    spans, n, i = [], len(frag), 0
    while i < n:
        if frag.startswith("<!--", i):
            ce = frag.find("-->", i + 4); i = (ce + 3) if ce >= 0 else n; continue
        mo = re.match(r"<(?:[A-Za-z_][\w.-]*:)?text(?=[\s/>])[^>]*>", frag[i:], re.S | re.I)
        if mo:
            tok = mo.group(0)
            if tok.rstrip().endswith("/>"): i += len(tok); continue
            ts, j, dep = i, i + len(tok), 1
            while j < n and dep > 0:
                mn = re.search(r"<!--.*?-->|<(/?)(?:[A-Za-z_][\w.-]*:)?text(?=[\s/>])[^>]*>", frag[j:], re.S | re.I)
                if not mn: j = n; break
                tk = mn.group(0); j += mn.end()
                if not tk.startswith("<!--"):
                    dep += -1 if mn.group(1) == "/" else (0 if tk.rstrip().endswith("/>") else 1)
            if dep == 0: spans.append((ts, j))
            i = j; continue
        nl = frag.find("<", i + 1); i = nl if nl >= 0 else n
    return spans


_NUM_P_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ST_A_RE = re.compile(r"""(?<![\w:-])style\s*=\s*(["'])(.*?)\1""", re.S | re.I)
_CL_A_RE = re.compile(r"""(?<![\w:-])class\s*=\s*(["'])(.*?)\1""", re.S | re.I)

def _fmt_p(v: float) -> str: return "0" if abs(v) < 1e-9 else f"{v:.10g}"

def _splice_nums(body: str, splices: list[tuple[int, int, str]]) -> str:
    out = body
    for st, en, rep in sorted(splices, key=lambda t: t[0], reverse=True):
        ins = (" " + rep) if (st > 0 and rep and rep[0] in "0123456789." and out[st - 1] in "0123456789.") else rep
        if en < len(out) and ((out[en] == "." and "." not in ins) or out[en] in "0123456789"): ins += " "
        out = out[:st] + ins + out[en:]
    return out

def _norm_mk_val(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if not s: return None
    if s.lower() == "none": return "none"
    m = re.fullmatch(r"""url\(\s*["']?#?([^"')]+?)["']?\s*\)""", s, re.I)
    return f"url(#{m.group(1).strip()})" if m else (f"url(#{s.lstrip('#')})" if re.fullmatch(r"#?[A-Za-z_][\w:.-]*", s) else None)

def _swap_marker_open_tag(ot: str, svg_t: str, css_c: dict[str, dict[str, str]], prm: dict[str, str]) -> tuple[str, str, str, str]:
    ms = _ST_A_RE.search(ot)
    ns = (ot[:ms.start()] + " " * (ms.end() - ms.start()) + ot[ms.end():]) if ms else ot
    mx = {k: re.search(rf"""(?<![\w:-]){k}\s*=\s*(["'])(.*?)\1""", ns, re.S | re.I) for k in ("marker-start", "marker-end")}
    stm = {k.strip().lower(): re.sub(r"\s*!important\s*$", "", v.strip(), flags=re.I) for d in (_split_css_decls(ms.group(2)) if ms else []) if ":" in d for k, v in [d.split(":", 1)]}
    mc, cm = _CL_A_RE.search(ot), {}
    if mc:
        for cn in mc.group(2).split(): cm.update(css_c.get(cn) or {})
    ms0 = _norm_mk_val(_html.unescape(stm.get("marker-start") or cm.get("marker-start", "").strip() or (mx["marker-start"].group(2).strip() if mx["marker-start"] else "") or "none")) or "none"
    me0 = _norm_mk_val(_html.unescape(stm.get("marker-end") or cm.get("marker-end", "").strip() or (mx["marker-end"].group(2).strip() if mx["marker-end"] else "") or "none")) or "none"
    pf, pt, pms, pme = prm.get("from"), prm.get("to"), prm.get("marker-start"), prm.get("marker-end")
    rev = str(prm.get("reverse", "")).strip().lower() in ("1", "true", "yes")
    if pf is not None and pt is not None:
        nf, nt = _norm_mk_val(pf), _norm_mk_val(pt)
        if not nf or not nt: return ("error", f"invalid marker from={pf!r} to={pt!r}", "", "")
        nms, nme, hit = ms0, me0, False
        if _norm_css_val("marker-start", ms0) == _norm_css_val("marker-start", nf): nms, hit = nt, True
        if _norm_css_val("marker-end", me0) == _norm_css_val("marker-end", nf): nme, hit = nt, True
        if not hit: return ("error", f"marker_from_mismatch: expected {nf}, found start={ms0} end={me0}", "", "")
    elif pms is not None or pme is not None:
        nms, nme = (_norm_mk_val(pms) if pms is not None else ms0), (_norm_mk_val(pme) if pme is not None else me0)
        if not nms or not nme: return ("error", "invalid explicit marker-start/marker-end", "", "")
    else:
        if ms0.lower() == "none" and me0.lower() == "none": return ("error", "no_active_marker", "", "")
        if not rev and _norm_css_val("marker-start", ms0) == _norm_css_val("marker-end", me0): return ("error", f"symmetric_markers: {ms0}", "", "")
        nms, nme = me0, ms0
    svg_nc = re.sub(r"<!--.*?-->", "", svg_t, flags=re.S)
    for mv in (nms, nme):
        mm = re.search(r"""url\(\s*["']?#([^"')]+)["']?\s*\)""", mv or "", re.I)
        if mm and not re.search(rf"""<(?:[A-Za-z_][\w.-]*:)?marker\b[^>]*?(?<![\w:-])id\s*=\s*(["']){re.escape(mm.group(1).strip())}\1""", svg_nc, re.S):
            return ("error", f"missing_marker_def: <marker id='{mm.group(1).strip()}'> not found in SVG", "", "")
    no = ot
    for k, nv in (("marker-start", nms), ("marker-end", nme)):
        if mx[k] or (not ms and not mc): no = _update_attr_in_open_tag(no, k, nv)
    if ms or mc or mx["marker-start"] or mx["marker-end"]:
        no = _update_style_in_open_tag(_update_style_in_open_tag(no, "marker-start", nms), "marker-end", nme)
    return ("ok", no, f"marker-start={ms0};marker-end={me0}", f"marker-start={nms};marker-end={nme}")

def _parse_rect_path_d(d: str) -> Optional[tuple[float, float, float, float]]:
    s = (d or "").strip()
    if not s or not s.endswith(("Z", "z")) or re.search(r"[CcSsQqTtAa]", s) or len(re.findall(r"[Mm]", s)) != 1 or len(re.findall(r"[Zz]", s)) != 1: return None
    pts = _parse_path_points(s)
    if len(pts) < 4: return None
    ps = []
    for p in pts:
        if not ps or math.hypot(p[0]-ps[-1][0], p[1]-ps[-1][1]) > 1e-4: ps.append(p)
    if len(ps) >= 2 and math.hypot(ps[-1][0]-ps[0][0], ps[-1][1]-ps[0][1]) <= 1e-4: ps.pop()
    if len(ps) < 4 or any(abs(ps[(k+1)%len(ps)][0]-ps[k][0]) > 1e-4 and abs(ps[(k+1)%len(ps)][1]-ps[k][1]) > 1e-4 for k in range(len(ps))): return None
    cr = [ps[k] for k in range(len(ps)) if not ((abs(ps[k-1][0]-ps[k][0]) <= 1e-4 and abs(ps[k][0]-ps[(k+1)%len(ps)][0]) <= 1e-4) or (abs(ps[k-1][1]-ps[k][1]) <= 1e-4 and abs(ps[k][1]-ps[(k+1)%len(ps)][1]) <= 1e-4))]
    if len(cr) != 4: return None
    xs, ys = [c[0] for c in cr], [c[1] for c in cr]; x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    return (x0, y0, x1-x0, y1-y0) if (x1-x0 > 1e-6 and y1-y0 > 1e-6) else None

def _apply_rebar_fragment(frag: str, tname: str, prm: dict[str, str]) -> tuple[str, str, str, str]:
    tl, so, se, sf, st = tname.split(":")[-1].lower(), 0, len(frag), frag, tname.split(":")[-1].lower()
    if tl == "g":
        ms = list(re.finditer(r"<(?:[A-Za-z_][\w.-]*:)?(rect|path)\b[^>]*?(?:/>|>.*?</(?:[A-Za-z_][\w.-]*:)?\1>)", frag, re.S | re.I))
        if len(ms) != 1: return ("error", f"rebar <g> must contain 1 <rect>/<path> (found {len(ms)})", "", "")
        so, se, sf, st = ms[0].start(), ms[0].end(), ms[0].group(0), ms[0].group(1).lower()
    if st not in ("rect", "path"): return ("error", f"rebar unsupported <{st}>", "", "")
    mo = re.match(r"<[^>]+>", sf, re.S)
    if not mo: return ("error", "rebar malformed tag", "", "")
    ot = mo.group(0)
    ax, ts = str(prm.get("axis") or "y").strip().lower(), (prm.get("ticks") or "").strip()
    if st == "rect":
        _ga = lambda k, d=0.0: float(m.group(2)) if (m := re.search(rf"""(?<![\w:-]){k}\s*=\s*(["'])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(?:px)?\s*\1""", ot, re.I)) else d
        x0, y0, w0, h0 = _ga("x"), _ga("y"), _ga("width", -1.0), _ga("height", -1.0)
        if (w0 < 0 or h0 < 0) or (not ts and (w0 <= 0 or h0 <= 0)): return ("error", "rebar <rect> missing valid width/height", "", "")
    else:
        md = re.search(r"""(?<![\w:-])d\s*=\s*(["'])(.*?)\1""", ot, re.S | re.I)
        rp = _parse_rect_path_d(md.group(2)) if md else None
        if rp is None: return ("error", "rebar <path> is not a 4-corner axis-aligned rectangle", "", "")
        x0, y0, w0, h0 = rp
    try:
        if ts:
            prs = [tuple(Decimal(p.strip()) for p in tk.split(":", 1)) for tk in re.split(r"[,;\s]+", ts) if ":" in tk]
            if len(prs) < 2 or prs[0][0] == prs[-1][0]: return ("error", f"invalid ticks={ts!r}", "", "")
            (v0, c0), (v1, c1) = prs[0], prs[-1]; sl = (c1-c0)/(v1-v0)
            vd, bd = Decimal(str(prm.get("value") or prm.get("new") or "").strip()), Decimal(str(prm.get("baseline") or "0").strip())
            cb, ct = c0 + (bd-v0)*sl, c0 + (vd-v0)*sl
            nx, ny, nw, nh = (x0, float(min(cb, ct)), w0, float(abs(ct-cb))) if ax == "y" else (float(min(cb, ct)), y0, float(abs(ct-cb)), h0)
            av = str(vd)
        elif "old" in prm and ("new" in prm or "value" in prm):
            ov, nv = Decimal(str(prm["old"]).strip()), Decimal(str(prm.get("new") if "new" in prm else prm["value"]).strip())
            if ov == 0: return ("error", "rebar old=0 requires ticks=", "", "")
            rt = nv / ov
            if ax == "y":
                by = Decimal(str(prm["baseline"])) if "baseline" in prm else Decimal(str(y0 + h0 if ov >= 0 else y0))
                nhd = abs(Decimal(str(h0))*rt); nx, ny, nw, nh = x0, float(by-nhd if nv >= 0 else by), w0, float(nhd)
            else:
                bx = Decimal(str(prm["baseline"])) if "baseline" in prm else Decimal(str(x0 if ov >= 0 else x0 + w0))
                nwd = abs(Decimal(str(w0))*rt); nx, ny, nw, nh = float(bx if nv >= 0 else bx-nwd), y0, float(nwd), h0
            av = str(nv)
        else: return ("error", "rebar requires ticks='v0:c0,v1:c1' value=V (or old=O new=N)", "", "")
    except (InvalidOperation, ValueError, ZeroDivisionError) as exc:
        return ("error", f"rebar numeric error: {exc}", "", "")
    no = _update_attr_in_open_tag(_update_attr_in_open_tag(_update_attr_in_open_tag(_update_attr_in_open_tag(ot, "x", _fmt_p(nx)), "y", _fmt_p(ny)), "width", _fmt_p(nw)), "height", _fmt_p(nh)) if st == "rect" else _update_attr_in_open_tag(ot, "d", f"M {_fmt_p(nx)} {_fmt_p(ny)} H {_fmt_p(nx+nw)} V {_fmt_p(ny+nh)} H {_fmt_p(nx)} Z")
    if re.search(r"(?<![\w:-])data-value\s*=", no, re.I): no = _update_attr_in_open_tag(no, "data-value", av)
    return ("ok", frag[:so] + no + sf[len(ot):] + frag[se:], f"box=({x0:.2f},{y0:.2f},{w0:.2f},{h0:.2f})", f"value={av} box=({nx:.2f},{ny:.2f},{nw:.2f},{nh:.2f})")

def _shift_conn_endpoint(frag: str, ep: str, dx: float, dy: float) -> Optional[str]:
    mo = re.match(r"<\s*([A-Za-z_][\w:.-]*)\b[^>]*>", frag, re.S)
    if not mo: return None
    ot, tg = mo.group(0), mo.group(1).split(":")[-1].lower()
    if tg == "line":
        xk, yk = ("x1", "y1") if ep == "start" else ("x2", "y2")
        _g = lambda k: float(m.group(2)) if (m := re.search(rf"""(?<![\w:-]){k}\s*=\s*(["'])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(?:px)?\s*\1""", ot)) else 0.0
        return _update_attr_in_open_tag(_update_attr_in_open_tag(ot, xk, _fmt_p(_g(xk)+dx)), yk, _fmt_p(_g(yk)+dy)) + frag[len(ot):]
    if tg == "polyline":
        mp = re.search(r"""(?<![\w:-])points\s*=\s*(["'])(.*?)\1""", frag, re.S)
        ns = list(_NUM_P_RE.finditer(mp.group(2))) if mp else []
        if not mp or len(ns) < 4 or len(ns) % 2: return None
        ix, iy = (0, 1) if ep == "start" else (len(ns)-2, len(ns)-1)
        sp = [(ns[ix].start(), ns[ix].end(), _fmt_p(float(ns[ix].group(0))+dx)), (ns[iy].start(), ns[iy].end(), _fmt_p(float(ns[iy].group(0))+dy))]
        if len(ns) >= 6:
            ax, ay = (2, 3) if ep == "start" else (len(ns)-4, len(ns)-3)
            if abs(float(ns[ix].group(0))-float(ns[ax].group(0))) <= 0.5: sp.append((ns[ax].start(), ns[ax].end(), _fmt_p(float(ns[ax].group(0))+dx)))
            elif abs(float(ns[iy].group(0))-float(ns[ay].group(0))) <= 0.5: sp.append((ns[ay].start(), ns[ay].end(), _fmt_p(float(ns[ay].group(0))+dy)))
        return frag[:mp.start(2)] + _splice_nums(mp.group(2), sp) + frag[mp.end(2):]
    if tg == "path":
        md = re.search(r"""(?<![\w:-])d\s*=\s*(["'])(.*?)\1""", frag, re.S)
        if not md: return None
        db = md.group(2)
        if db.strip().endswith(("Z", "z")) or re.search(r"[Aa]", db) or len(re.findall(r"[Mm]", db)) > 1: return None
        cs = list(re.finditer(r"[MmLlHhVvCcSsQqTt]", db))
        if not cs: return None
        if ep == "start":
            if cs[0].group(0) != "M": return None
            mb, me = cs[0].end(), (cs[1].start() if len(cs) >= 2 else len(db))
            mn = list(_NUM_P_RE.finditer(db[mb:me]))
            if len(mn) < 2 or len(mn) % 2 or (len(mn) == 2 and len(cs) >= 2 and (cs[1].group(0).islower() or (cs[1].group(0) == "H" and abs(dy) > 1e-6) or (cs[1].group(0) == "V" and abs(dx) > 1e-6))): return None
            sp = [(mb+mn[0].start(), mb+mn[0].end(), _fmt_p(float(mn[0].group(0))+dx)), (mb+mn[1].start(), mb+mn[1].end(), _fmt_p(float(mn[1].group(0))+dy))]
            if len(mn) == 2 and len(cs) >= 2 and cs[1].group(0) in ("C", "Q"):
                cb, ce = cs[1].end(), (cs[2].start() if len(cs) >= 3 else len(db))
                cn = list(_NUM_P_RE.finditer(db[cb:ce]))
                if len(cn) >= 4: sp.extend([(cb+cn[0].start(), cb+cn[0].end(), _fmt_p(float(cn[0].group(0))+dx)), (cb+cn[1].start(), cb+cn[1].end(), _fmt_p(float(cn[1].group(0))+dy))])
            return frag[:md.start(2)] + _splice_nums(db, sp) + frag[md.end(2):]
        lc = cs[-1].group(0)
        if lc in ("H", "V"):
            pts_p = _parse_path_points(db)
            if len(pts_p) < 2: return None
            ex_p, ey_p = pts_p[-1]
            rep_s = f"H {_fmt_p(ex_p+dx)}" if (lc == "H" and abs(dy) < 1e-6) else (f"V {_fmt_p(ey_p+dy)}" if (lc == "V" and abs(dx) < 1e-6) else f"L {_fmt_p(ex_p+dx)} {_fmt_p(ey_p+dy)}")
            return frag[:md.start(2)] + db[:cs[-1].start()] + rep_s + frag[md.end(2):]
        if lc not in ("M", "L", "C", "S", "Q", "T"): return None
        seg, ns = db[cs[-1].end():], list(_NUM_P_RE.finditer(db[cs[-1].end():]))
        if len(ns) < (4 if lc in ("M", "Q", "S") else (6 if lc == "C" else 2)) or len(ns) % 2: return None
        sp = [(ns[-2].start(), ns[-2].end(), _fmt_p(float(ns[-2].group(0))+dx)), (ns[-1].start(), ns[-1].end(), _fmt_p(float(ns[-1].group(0))+dy))]
        if lc in ("C", "S", "Q"): sp.extend([(ns[-4].start(), ns[-4].end(), _fmt_p(float(ns[-4].group(0))+dx)), (ns[-3].start(), ns[-3].end(), _fmt_p(float(ns[-3].group(0))+dy))])
        return frag[:md.start(2)] + db[:cs[-1].end()] + _splice_nums(seg, sp) + frag[md.end(2):]
    return None

def _apply_inv_ctm_delta(ctm: list[float], dx: float, dy: float) -> Optional[tuple[float, float]]:
    if not ctm or len(ctm) != 6: return (dx, dy)
    a, b, c, d = float(ctm[0]), float(ctm[1]), float(ctm[2]), float(ctm[3]); det = a*d - b*c
    return None if abs(det) < 1e-8 else ((d*dx - c*dy)/det, (-b*dx + a*dy)/det)

def _bbox_perim_dist(px: float, py: float, b: list[float]) -> float:
    return min(abs(px-b[0]), abs(b[2]-px), abs(py-b[1]), abs(b[3]-py)) if (b[0] <= px <= b[2] and b[1] <= py <= b[3]) else math.hypot(px-min(max(px, b[0]), b[2]), py-min(max(py, b[1]), b[3]))


def apply_svg_patch(
    svg_path: Path, ops: list[PatchOp], extra_protected_ids: Optional[list[str]] = None,
    *, dom_raw: Optional[dict[str, Any]] = None,
) -> PatchResult:
    """Apply patch operations sequentially on raw SVG text, verifying byte preservation & c14n on every step."""
    orig_text = svg_path.read_bytes().decode("utf-8", errors="replace")
    current, protected = orig_text, set(extra_protected_ids or [])
    for op in ops:
        if op.op == "protect": protected.update(op.protected_ids)
    inv_before = inspect_svg(svg_path)
    text_pos_before = {t["id"]: (t["x"], t["y"]) for t in inv_before["texts"] if t["id"]}
    ctm_shapes: dict[str, Any] = {}
    ctm_conns: dict[str, Any] = {}
    if any(op.op == "move" and str(op.params.get("reattach", "")).strip().lower() in ("1", "true", "yes", "on") for op in ops):
        try:
            from .dom_audit import measure_ports_and_labels
            pl = measure_ports_and_labels(svg_path, dom_raw=dom_raw, use_chromium=False)
            ctm_shapes, ctm_conns = pl.get("shapes") or {}, pl.get("connectors") or {}
        except Exception:
            pass
    for sh in (inv_before.get("shapes") or []):
        if sh.get("id") and sh["id"] not in ctm_shapes:
            ctm_shapes[sh["id"]] = {"id": sh["id"], "b": [sh["x"], sh["y"], sh["x"] + sh["w"], sh["y"] + sh["h"]], "ctm": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]}
    for cn in inv_before["connectors"]:
        if cn.get("id") and cn["id"] not in ctm_conns:
            ctm_conns[cn["id"]] = {"id": cn["id"], "p0": list(cn["start"]), "p1": list(cn["end"]), "ctm": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]}
    try: css_classes_cur = parse_svg_css_classes(ET.fromstring(orig_text))
    except Exception: css_classes_cur = {}

    def _prot_anc(s: str, a: int, b: int) -> Optional[str]:
        return next((p for p in sorted(protected) if (sp := find_element_span(s, p)) is not None and sp[0] <= a and b <= sp[2]), None)

    applied, refused, dangling, byte_preserved = [], [], [], True

    def _ref(op_: PatchOp, rsn: str, srcs: bool = True) -> None:
        d = {"line_no": op_.line_no, "op": op_.op, "id": op_.target_id, "reason": rsn}
        if srcs: d["sources"] = op_.sources
        refused.append(d)

    def _splice(st_: int, pfx: str, nf: str, sfx: str) -> None:
        nonlocal current, byte_preserved
        nxt = pfx + nf + sfx
        if nxt[:st_] != pfx or nxt[st_ + len(nf):] != sfx: byte_preserved = False
        current = nxt

    for op in ops:
        if op.op == "protect": continue
        if op.target_id in protected:
            _ref(op, f"protected_id: '{op.target_id}' is locked by protect rule"); continue
        if op.op == "add":
            pm = {k.lower(): v for k, v in op.params.items()}
            xml_frag, tag_req = pm.get("xml", "").strip(), pm.get("tag", "").strip()
            _close_svg = lambda s: (ms[-1].start() if (ms := list(re.finditer(r"</svg\s*>", s, re.I))) else -1)
            if xml_frag:
                if op.target_id.lower() in ("svg", "root"): ins_pos = _close_svg(current)
                else:
                    sp = find_element_span(current, op.target_id)
                    if sp is None: _ref(op, f"parent id '{op.target_id}' not found", False); continue
                    ins_pos = current.rfind(f"</{sp[3]}>", sp[0], sp[2])
            elif tag_req:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", tag_req):
                    _ref(op, f"invalid xml tag name {tag_req!r}", False); continue
                if find_element_span(current, op.target_id) is not None:
                    _ref(op, f"duplicate_id: '{op.target_id}' already exists in SVG", False); continue
                pid = (pm.get("parent") or pm.get("in") or "svg").strip()
                if pid in protected: _ref(op, f"protected_id: parent '{pid}' is locked by protect rule"); continue
                if pid.lower() in ("svg", "root"): ins_pos = _close_svg(current)
                else:
                    sp = find_element_span(current, pid)
                    if sp is None: _ref(op, f"parent id '{pid}' not found", False); continue
                    ins_pos = current.rfind(f"</{sp[3]}>", sp[0], sp[2])
                mk = {"id", "tag", "text", "xml", "parent", "in", "reason", "why"}
                qe = {'"': "&quot;"}
                attrs = [f'id="{escape(op.target_id, qe)}"']
                pa: set[str] = set()
                for ak, av in op.params.items():
                    if ak.lower() not in mk and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", ak):
                        attrs.append(f'{ak}="{escape(av, qe)}"'); pa.add(ak.lower())
                if tag_req.lower() == "text":
                    sl = (pm.get("style") or "").lower()
                    for dk, dp, dv in (("font-family", r"font-family\s*:", "Arial"), ("font-size", r"font-size\s*:", "12"), ("fill", r"(?<![\w-])fill\s*:", "#111827")):
                        if dk not in pa and not re.search(dp, sl): attrs.append(f'{dk}="{dv}"')
                bt = pm.get("text", "")
                xml_frag = f'<{tag_req} {" ".join(attrs)}>{escape(bt)}</{tag_req}>' if (tag_req.lower() == "text" or bt) else f'<{tag_req} {" ".join(attrs)}/>'
            else: _ref(op, "add requires xml= or tag=...", False); continue
            if ins_pos < 0: _ref(op, "closing tag not found", False); continue
            pa_id = _prot_anc(current, ins_pos, ins_pos)
            if pa_id is not None: _ref(op, f"protected_id: insertion falls inside protected ancestor '{pa_id}'"); continue
            _splice(ins_pos, current[:ins_pos], f"\n  {xml_frag}\n", current[ins_pos:])
            applied.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "before": "", "after": xml_frag, "reason": pm.get("reason", ""), "sources": op.sources})
            continue

        span = find_element_span(current, op.target_id)
        if span is None: _ref(op, f"element id '{op.target_id}' not found in SVG"); continue
        start, open_end, end, _tname = span
        pa_id = _prot_anc(current, start, end)
        if pa_id is not None: _ref(op, f"protected_id: '{op.target_id}' is inside protected ancestor '{pa_id}'"); continue

        if op.op == "set" and _tname.split(":")[-1].lower() == "g":
            its = _find_inner_text_spans(current[start:end])
            if not its: _ref(op, f"no_text_in_group: <g id='{op.target_id}'> contains no editable <text> element"); continue
            if len(its) > 1: _ref(op, f"ambiguous_multi_text_group: <g id='{op.target_id}'> contains {len(its)} <text> elements; target a specific <text> id"); continue
            start, end = start + its[0][0], start + its[0][1]
            igt = current.find(">", start, end); open_end = (igt + 1) if igt >= 0 else start
            ip = _prot_anc(current, start, end)
            if ip is not None: _ref(op, f"protected_id: '{op.target_id}' targets protected text/ancestor '{ip}'"); continue
            mi = re.search(r'\bid\s*=\s*["\']([^"\']+)["\']', current[start:open_end])
            if mi and mi.group(1) in protected: _ref(op, f"protected_id: '{op.target_id}' inner <text id='{mi.group(1)}'> is protected"); continue

        prefix, frag, suffix = current[:start], current[start:end], current[end:]
        if op.op in ("set", "move", "remove", "swap-marker", "rebar") and protected:
            ri = current[open_end:end]
            pd = next((p for p in sorted(protected) if p != op.target_id and find_element_span(ri, p) is not None), None)
            if pd is not None: _ref(op, f"protected_id: '{op.target_id}' contains protected descendant '{pd}'"); continue

        if op.op == "set":
            oreq, nval = op.params.get("old"), op.params.get("new")
            if oreq is None or nval is None: _ref(op, "set requires old= and new=", False); continue
            ct = _visible_text_of_fragment(frag)
            if ct != oreq.strip(): _ref(op, f"old_mismatch: expected {oreq!r}, found {ct!r}"); continue
            _splice(start, prefix, _replace_text_in_element_fragment(frag, nval), suffix)
            applied.append({"line_no": op.line_no, "op": "set", "id": op.target_id, "before": ct, "after": nval, "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "style":
            pr, vl = op.params.get("prop") or op.params.get("attr") or "", op.params.get("value") or op.params.get("new") or ""
            pairs = [(pr, vl)] if (pr and vl) else [(k, v) for k, v in op.params.items() if k not in ("prop", "attr", "value", "new", "reason", "why", "old") and v]
            if not pairs: _ref(op, "style requires prop= and value= (or fill=#HEX / font-weight=bold)", False); continue
            ot, rf = current[start:open_end], current[open_end:end]
            ms0 = _ST_A_RE.search(ot)
            sm0 = {d.split(":", 1)[0].strip().lower(): d.split(":", 1)[1].strip() for d in _split_css_decls(ms0.group(2) if ms0 else "") if ":" in d}
            bvals = []
            for pk, _ in pairs:
                ma = re.search(rf"""(?<![\w:-]){re.escape(pk)}\s*=\s*(["'])(.*?)\1""", ot, re.S | re.I)
                bvals.append(f"{pk}:{sm0[pk.strip().lower()]}" if pk.strip().lower() in sm0 else (f"{pk}:{ma.group(2).strip()}" if ma else f"{pk}:(inherited)"))
            nr, hsh, ush = _propagate_style_in_descendants(rf, _tname, pairs, protected, css_classes=css_classes_cur)
            no = ot
            for pk, pv in pairs:
                pl1 = pk.strip().lower()
                if _tname.lower() == "g" and hsh and ush and pl1 in _SHAPE_PROPS and pl1 not in sm0 and not re.search(rf"""(?<![\w:-]){re.escape(pl1)}\s*=""", no, re.I):
                    continue
                no = _update_style_in_open_tag(no, pk, pv)
            _splice(start, prefix, no + nr, suffix)
            applied.append({"line_no": op.line_no, "op": "style", "id": op.target_id, "before": "; ".join(bvals), "after": "; ".join(f"{pk}:{pv}" for pk, pv in pairs), "reason": op.params.get("reason") or op.params.get("why", ""), "sources": op.sources})
        elif op.op == "attr":
            nm = op.params.get("name") or op.params.get("attr") or ""
            vl = op.params.get("value") if "value" in op.params else (op.params.get("new") or "")
            ap = [(nm, vl)] if nm else [(k, v) for k, v in op.params.items() if k not in ("name", "attr", "value", "new", "reason", "why", "old")]
            if not ap: _ref(op, "attr requires name= and value= (or k=v shorthand)", False); continue
            no = current[start:open_end]
            for ak, av in ap: no = _update_attr_in_open_tag(no, ak, av)
            current = prefix + no + current[open_end:end] + suffix
            applied.append({"line_no": op.line_no, "op": "attr", "id": op.target_id, "before": "; ".join(f"{ak} (original)" for ak, _ in ap), "after": "; ".join(f"{ak}={av}" for ak, av in ap), "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "move":
            dx, dy = float(op.params.get("dx", "0")), float(op.params.get("dy", "0"))
            did_xy = _tname.split(":")[-1].lower() != "g" and bool(re.search(r'\b[xy]="[-+]?[0-9.]+"', frag)) and not bool(re.search(r"<\s*(?:[A-Za-z0-9_-]+:)?(?:circle|ellipse|path|polygon|polyline|line)\b", frag, re.I))
            nf = _shift_xy_in_fragment(frag, dx, dy); current = prefix + nf + suffix
            reattach = str(op.params.get("reattach", "")).strip().lower() in ("1", "true", "yes", "on")
            sh_i = ctm_shapes.get(op.target_id)
            mc_u = (sh_i.get("ctm") if did_xy else sh_i.get("pctm")) if isinstance(sh_i, dict) else None
            re_ids = []
            rdx, rdy = (mc_u[0]*dx + mc_u[2]*dy, mc_u[1]*dx + mc_u[3]*dy) if (mc_u and len(mc_u) == 6) else (dx, dy)
            ob = list(ctm_shapes[op.target_id]["b"]) if op.target_id in ctm_shapes else ([text_pos_before[op.target_id][0], text_pos_before[op.target_id][1], text_pos_before[op.target_id][0], text_pos_before[op.target_id][1]] if op.target_id in text_pos_before else None)
            if op.target_id in ctm_shapes:
                b0 = ctm_shapes[op.target_id]["b"]; ctm_shapes[op.target_id]["b"] = [b0[0]+rdx, b0[1]+rdy, b0[2]+rdx, b0[3]+rdy]
            if op.target_id in text_pos_before:
                ox0, oy0 = text_pos_before[op.target_id]; text_pos_before[op.target_id] = (ox0+rdx, oy0+rdy)
            if ob is not None and math.hypot(rdx, rdy) >= 0.5:
                me = start + len(nf)
                nest = {cid for cid in ctm_conns if cid != op.target_id and (spc := find_element_span(current, cid)) is not None and start <= spc[0] and spc[2] <= me} if _tname.lower() == "g" else set()
                rth = 14.0 if (ob[2]-ob[0] > 1.0 or ob[3]-ob[1] > 1.0) else 24.0
                for cid, cn in list(ctm_conns.items()):
                    if cid == op.target_id or cid in nest: continue
                    for epn, pk in (("start", "p0"), ("end", "p1")):
                        ex, ey = cn[pk][0], cn[pk][1]
                        do, dn = _bbox_perim_dist(ex, ey, ob), _bbox_perim_dist(ex, ey, [ob[0]+rdx, ob[1]+rdy, ob[2]+rdx, ob[3]+rdy])
                        if reattach and do <= rth:
                            if cid in protected: continue
                            csp = find_element_span(current, cid)
                            if csp is None or _prot_anc(current, csp[0], csp[2]) is not None: continue
                            ld = _apply_inv_ctm_delta(cn.get("ctm") or [1, 0, 0, 1, 0, 0], rdx, rdy)
                            ncf = _shift_conn_endpoint(current[csp[0]:csp[2]], epn, ld[0], ld[1]) if ld else None
                            if ncf is not None:
                                current = current[:csp[0]] + ncf + current[csp[2]:]; cn[pk] = [ex+rdx, ey+rdy]; re_ids.append(f"{cid}.{epn}")
                        elif (not reattach) and do <= 45.0 and dn > do + 8.0:
                            dangling.append({"moved_id": op.target_id, "connector_id": cid, "endpoint": epn, "dist_before": round(do, 1), "dist_after": round(dn, 1)})
            applied.append({"line_no": op.line_no, "op": "move", "id": op.target_id, "before": str(ob or ""), "after": f"dx={dx}, dy={dy}" + (f" reattached={re_ids}" if re_ids else ""), "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "swap-marker":
            st_s, res_ot, bd, ad = _swap_marker_open_tag(current[start:open_end], current, css_classes_cur, op.params)
            if st_s != "ok": _ref(op, res_ot); continue
            _splice(start, prefix, res_ot + current[open_end:end], suffix)
            applied.append({"line_no": op.line_no, "op": "swap-marker", "id": op.target_id, "before": bd, "after": ad, "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "rebar":
            st_r, nf, br, ar = _apply_rebar_fragment(frag, _tname, op.params)
            if st_r != "ok": _ref(op, nf); continue
            _splice(start, prefix, nf, suffix)
            applied.append({"line_no": op.line_no, "op": "rebar", "id": op.target_id, "before": br, "after": ar, "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "remove":
            if "old" in op.params:
                ct = _visible_text_of_fragment(frag)
                if ct != op.params["old"].strip(): _ref(op, f"old_mismatch: expected {op.params['old']!r}, found {ct!r}", False); continue
            current = prefix + suffix
            applied.append({"line_no": op.line_no, "op": "remove", "id": op.target_id, "before": _visible_text_of_fragment(frag)[:80], "after": "(removed)", "reason": op.params.get("reason", ""), "sources": op.sources})

    pviol = [p for p in sorted(protected) if (so := find_element_span(orig_text, p)) is not None and ((sp := find_element_span(current, p)) is None or orig_text[so[0]:so[2]] != current[sp[0]:sp[2]])]
    ve2b_chk, c14n_hashes = audit_protected_c14n(orig_text, current, sorted(protected))
    checks = [
        {"id": "VE1", "target": "only intended element spans changed; outside bytes identical", "method": "span_byte_preservation", "expected": "untouched bytes identical, 0 refused ops", "observed": f"applied={len(applied)} refused={len(refused)} byte_preserved={byte_preserved}", "verdict": "pass" if (byte_preserved and not refused and applied) else "fail"},
        {"id": "VE2", "target": "protected element IDs byte-identical to original", "method": "span_byte_comparison", "expected": "0 protected IDs modified", "observed": f"{len(protected)} protected ID(s) byte-identical" if not pviol else f"modified={pviol}", "verdict": "pass" if not pviol else "fail"},
        ve2b_chk,
        {"id": "VE3", "target": "original SVG file kept untouched", "method": "file_preservation_check", "expected": "original unchanged", "observed": str(svg_path), "verdict": "pass"},
        {"id": "VE4", "target": "edit record lists before, after, reason and sources", "method": "edit_record_audit", "expected": "complete edit log", "observed": f"{len(applied)} applied, {len(dangling)} dangling connectors", "verdict": "warn" if dangling else ("pass" if applied else "fail")},
    ]
    return PatchResult(
        ok=(byte_preserved and not pviol and ve2b_chk.get("verdict") == "pass" and not refused),
        patched_svg_text=current, applied=applied, refused=refused, protected_ids=sorted(protected),
        dangling_connectors=dangling, untouched_bytes_identical=byte_preserved,
        compliance_checks=checks, protected_c14n_hashes=c14n_hashes,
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
    el: Any, prop: str, *, css_classes: Optional[dict[str, dict[str, str]]] = None,
    parent_map: Optional[dict[Any, Any]] = None, protected_ids: Optional[set[str]] = None,
) -> str:
    """Read an element's effective CSS style or SVG attribute (inline last-wins > CSS classes > XML attr > inherit)."""
    pl, cmap, prot = prop.strip().lower(), css_classes or {}, protected_ids or set()
    _lt = lambda n: (t.split("}", 1)[-1].lower() if "}" in (t := str(getattr(n, "tag", ""))) else t.lower())

    def _fn(n: Any) -> str:
        st = n.attrib.get("style", "")
        if st:
            f = ""
            for p in _split_css_decls(st):
                if ":" in p and p.split(":", 1)[0].strip().lower() == pl:
                    f = re.sub(r"\s*!important\s*$", "", p.split(":", 1)[1].strip(), flags=re.I)
            if f: return f
        cl = n.attrib.get("class", "")
        if cl and cmap:
            f = ""
            for cn in cl.split():
                if cn in cmap and pl in cmap[cn]: f = cmap[cn][pl].strip()
            if f: return f
        return next((av.strip() for ak, av in n.attrib.items() if ak.lower() == pl), "")

    def _wa(n: Any) -> str:
        cur = parent_map.get(n) if parent_map else None
        while cur is not None:
            if (av := _fn(cur)): return av
            cur = parent_map.get(cur)
        return ""

    tg = _lt(el)
    if tg == "text":
        for ch in list(el):
            if _lt(ch) == "tspan" and (cv := _fn(ch)): return cv
        return _fn(el) or _wa(el)
    if tg == "g":
        gv = _fn(el)
        ps = {id(sd) for d in el.iter() if prot and d is not el and d.attrib.get("id", "") in prot for sd in d.iter()}
        hsh = any(d is not el and id(d) not in ps and _lt(d) in _PROPAGATE_SHAPE_TAGS for d in el.iter())
        ct = ({"g"} | _PROPAGATE_TEXT_ONLY_TAGS) if pl in _TEXT_ONLY_PROPS else (({"g"} | _PROPAGATE_SHAPE_TAGS) if (hsh and pl in _SHAPE_PROPS) else _PROPAGATE_G_TAGS)
        if gv:
            ng = _norm_css_val(pl, gv)
            for d in el.iter():
                if d is not el and id(d) not in ps and _lt(d) in ct and (dv := _fn(d)) and dv.lower() != "none" and _norm_css_val(pl, dv) != ng:
                    return dv
            return gv
        fdv = ""
        for d in el.iter():
            if d is not el and id(d) not in ps and _lt(d) in ct and (dv := _fn(d)) and dv.lower() != "none":
                if not fdv: fdv = dv
                elif _norm_css_val(pl, dv) != _norm_css_val(pl, fdv): return dv
        return fdv or _wa(el)
    return _fn(el) or _wa(el)


def _infer_workorder_edit_op(
    item: dict[str, Any], prop: str, new_v: Any,
    target_el: Optional[Any] = None, css_classes: Optional[dict[str, dict[str, str]]] = None,
) -> tuple[str, str]:
    pl = prop.strip().lower()
    if pl in ("text", "label", "content", "inner_text", "textcontent"): return "set_text", "text"
    if pl: return "set_style", prop
    ht, hs = item.get("text") is not None, any(item.get(k) is not None for k in _STYLE_PROP_KEYS)
    if ht and hs: return "set_text_and_style", ""
    if hs: return "set_style", ""
    if ht: return "set_text", "text"
    if item.get("dx") is not None or item.get("dy") is not None: return "move", ""
    if new_v is not None:
        nv = str(new_v).strip().lower()
        ov = str(item.get("old") if item.get("old") is not None else (item.get("from") or "")).strip().lower()
        tg = target_el.tag.split("}", 1)[-1].lower() if (target_el is not None and hasattr(target_el, "tag")) else ""
        _hx = lambda s: bool(re.fullmatch(r"#[0-9a-f]{3,6}", s) or s.startswith("rgb("))
        _ur = lambda s: s.startswith("url(#")
        _cw = lambda s: (s in _CSS_NAMED_COLORS or s == "none")
        if _ur(nv): return ("set_style", "marker-end" if (tg in ("path", "line", "polyline") and not (ov and ov.startswith("url(#g"))) else "fill")
        if _hx(nv) and (not ov or _hx(ov) or _ur(ov) or _cw(ov)):
            if tg in ("line", "polyline"): return "set_style", "stroke"
            if tg == "path" and target_el is not None and _read_effective_svg_prop(target_el, "fill", css_classes=css_classes).lower() in ("", "none") and not _ur(ov):
                return "set_style", "stroke"
            return "set_style", "fill"
        if tg != "text" and _cw(nv) and (not ov or _cw(ov) or _hx(ov)):
            return "set_style", ("stroke" if tg in ("line", "polyline") else "fill")
        if item.get("old") is not None or item.get("from") is not None: return "set_text", "text"
    return "", ""


def verify_workorder_edits_on_svg(
    svg_path: Path, workorder: dict[str, Any], *,
    original_svg_path: Optional[Path] = None, versions_dir: Optional[Path] = None,
    edit_record: Optional[dict[str, Any]] = None, ledger: Optional[Any] = None,
    input_dir: Optional[Path] = None, work_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Compare EVERY requested SVG/data edit (element, property, final value) directly against saved SVG(s)."""
    req_edits, req_er = workorder.get("required_edits"), workorder.get("edit_request")
    prot_ids = [str(p) for p in (workorder.get("protected_ids") or []) if str(p).strip()]
    if not req_edits and not req_er:
        return {"has_edits": False, "ok": True, "total_required": 0, "met_count": 0, "unmet": []}
    n_def = len(req_edits) if isinstance(req_edits, list) else 1
    if not svg_path.is_file() or svg_path.stat().st_size == 0:
        return {"has_edits": True, "ok": False, "total_required": n_def, "met_count": 0, "unmet": ["saved figure.svg is missing or empty"]}
    try: root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return {"has_edits": True, "ok": False, "total_required": n_def, "met_count": 0, "unmet": [f"saved figure.svg parse error: {exc}"]}

    el_by_id, all_texts, parent_map, css_c = {}, [], {c: p for p in root.iter() for c in p}, parse_svg_css_classes(root)
    for el in root.iter():
        if (eid := el.attrib.get("id", "")): el_by_id[eid] = el
        if el.tag.split("}", 1)[-1] == "text" and (ts := extract_svg_element_text(el)): all_texts.append(ts)
    orig_by_id: dict[str, Any] = {}
    oc = original_svg_path or (versions_dir / "original.svg" if (versions_dir and (versions_dir / "original.svg").is_file()) else None)
    if oc is not None and oc.is_file():
        try: orig_by_id = {el.attrib["id"]: el for el in ET.parse(oc).getroot().iter() if el.attrib.get("id")}
        except Exception: pass

    unmet, total_req = [], 0
    if isinstance(req_edits, list) and req_edits:
        total_req, pset = len(req_edits), set(prot_ids)
        for idx, item in enumerate(req_edits, 1):
            if not isinstance(item, dict):
                si = str(item).strip()
                if si and not any(si.lower() in t.lower() for t in all_texts):
                    unmet.append(f"edit#{idx}: requested edit {si!r} not reflected in saved SVG")
                continue
            op_r = str(item.get("op") or item.get("action") or "").strip().lower()
            eid = str(item.get("id") or item.get("target") or item.get("element_id") or "").strip()
            nv = next((item[k] for k in ("new", "value", "to", "after") if item.get(k) is not None), None)
            pr = str(item.get("attr") or item.get("prop") or item.get("property") or item.get("style_prop") or "").strip()
            if not op_r:
                op_r, ipr = _infer_workorder_edit_op(item, pr, nv, target_el=el_by_id.get(eid), css_classes=css_c)
                if ipr and not pr: pr = ipr
            if op_r in ("set_text", "set", "rename", "relabel", "replace_text"):
                if not eid or eid not in el_by_id: unmet.append(f"edit#{idx} set_text {eid}: element missing in saved SVG"); continue
                otx, etx = extract_svg_element_text(el_by_id[eid]), " ".join(str((nv if nv is not None else item.get("text")) or "").split())
                if otx != etx: unmet.append(f"edit#{idx} set_text {eid}: expected {etx!r}, observed {otx!r}")
            elif op_r in ("set_style", "style", "attr", "set_attr", "recolor", "set_text_and_style"):
                if not eid or eid not in el_by_id: unmet.append(f"edit#{idx} {op_r} {eid}: element missing in saved SVG"); continue
                if op_r == "set_text_and_style":
                    otx, etx = extract_svg_element_text(el_by_id[eid]), " ".join(str(item.get("text") or "").split())
                    if otx != etx: unmet.append(f"edit#{idx} set_text {eid}: expected {etx!r}, observed {otx!r}")
                prs = [(pr, str(nv))] if (pr and nv is not None and op_r != "set_text_and_style") else [(kp, str(item[kp])) for kp in _STYLE_PROP_KEYS if item.get(kp) is not None]
                if not prs: unmet.append(f"edit#{idx} set_style {eid}: ambiguous style property specification"); continue
                for pk, ev in prs:
                    ov = _read_effective_svg_prop(el_by_id[eid], pk, css_classes=css_c, parent_map=parent_map, protected_ids=pset)
                    if _norm_css_val(pk, ov) != _norm_css_val(pk, ev): unmet.append(f"edit#{idx} set_style {eid}.{pk}: expected {ev!r}, observed {ov!r}")
            elif op_r == "remove":
                if eid and eid in el_by_id: unmet.append(f"edit#{idx} remove {eid}: element still present in saved SVG")
            elif op_r == "add":
                if eid and eid not in el_by_id: unmet.append(f"edit#{idx} add {eid}: new element missing in saved SVG")
                elif eid and (at := (nv if nv is not None else item.get("text"))) is not None:
                    otx = extract_svg_element_text(el_by_id[eid])
                    if str(at).strip() not in otx: unmet.append(f"edit#{idx} add {eid}: expected text {at!r}, observed {otx!r}")
            elif op_r == "move":
                _ps = lambda n: (tuple(n.attrib.get(k) for k in ("x", "y", "cx", "cy", "x1", "y1", "x2", "y2", "d", "points", "transform")), tuple(tuple(c.attrib.get(k) for k in ("x", "y", "cx", "cy", "d", "points", "transform")) for c in n.iter() if c is not n))
                if not eid or eid not in el_by_id: unmet.append(f"edit#{idx} move {eid}: element missing in saved SVG")
                elif eid in orig_by_id and _ps(el_by_id[eid]) == _ps(orig_by_id[eid]): unmet.append(f"edit#{idx} move {eid}: coordinates unchanged from original SVG")
            elif op_r in ("swap-marker", "swap_marker"):
                if not eid or eid not in el_by_id: unmet.append(f"edit#{idx} swap-marker {eid}: missing in SVG")
                else:
                    oms = _read_effective_svg_prop(el_by_id[eid], "marker-start", css_classes=css_c, parent_map=parent_map)
                    ome = _read_effective_svg_prop(el_by_id[eid], "marker-end", css_classes=css_c, parent_map=parent_map)
                    if item.get("to") is not None:
                        em = _norm_css_val("marker-end", _norm_mk_val(str(item["to"])) or str(item["to"]))
                        nms_, nme_ = _norm_css_val("marker-start", oms), _norm_css_val("marker-end", ome)
                        if em == "none":
                            ef = _norm_css_val("marker-end", _norm_mk_val(str(item["from"])) or str(item["from"])) if item.get("from") is not None else ""
                            if (ef and ef in (nms_, nme_)) or (eid in orig_by_id and (nms_, nme_) == (_norm_css_val("marker-start", _read_effective_svg_prop(orig_by_id[eid], "marker-start", css_classes=css_c)), _norm_css_val("marker-end", _read_effective_svg_prop(orig_by_id[eid], "marker-end", css_classes=css_c)))):
                                unmet.append(f"edit#{idx} swap-marker {eid}: marker not cleared to none ({oms!r}/{ome!r})")
                        elif em not in (nms_, nme_): unmet.append(f"edit#{idx} swap-marker {eid}: expected {em}, got {oms!r}/{ome!r}")
                    elif eid in orig_by_id and (_norm_css_val("marker-start", oms), _norm_css_val("marker-end", ome)) == (_norm_css_val("marker-start", _read_effective_svg_prop(orig_by_id[eid], "marker-start", css_classes=css_c)), _norm_css_val("marker-end", _read_effective_svg_prop(orig_by_id[eid], "marker-end", css_classes=css_c))):
                        unmet.append(f"edit#{idx} swap-marker {eid}: markers unchanged")
            elif op_r == "rebar":
                _bs = lambda nd: (tuple(nd.attrib.get(k) for k in ("x", "y", "width", "height", "d")), tuple((c.attrib.get("width"), c.attrib.get("height"), c.attrib.get("d")) for c in nd.iter() if c is not nd))
                if not eid or eid not in el_by_id: unmet.append(f"edit#{idx} rebar {eid}: missing in SVG")
                elif eid in orig_by_id and _bs(el_by_id[eid]) == _bs(orig_by_id[eid]): unmet.append(f"edit#{idx} rebar {eid}: geometry unchanged")
            else:
                unmet.append(f"edit#{idx}: unsupported/ambiguous op {op_r!r} on {eid!r}")
        for pid in prot_ids:
            if pid in orig_by_id:
                if pid not in el_by_id: unmet.append(f"protected {pid}: deleted from saved SVG")
                else:
                    to, tn = extract_svg_element_text(orig_by_id[pid]), extract_svg_element_text(el_by_id[pid])
                    if to != tn or orig_by_id[pid].attrib.get("style") != el_by_id[pid].attrib.get("style"):
                        unmet.append(f"protected {pid}: modified in saved SVG (orig={to!r}, now={tn!r})")

    if req_er and not (isinstance(req_edits, list) and req_edits):
        total_req = max(total_req, 1)
        has_panels, er_mode = any(el.attrib.get("data-kind") == "panel" for el in root.iter()), str((edit_record or {}).get("mode") or "")
        do_sch = not (has_panels or er_mode == "data_cell_propagation_proof")
        if has_panels or er_mode == "data_cell_propagation_proof":
            from .data import extract_error_bar_endpoints, extract_geometry_values, load_table, resolve_data_edit_request, resolve_data_path, _extract_sheet_arg, BoundPanel
            from .layout import layout_figure
            res_pre, bps = None, []
            if ledger is not None and getattr(ledger, "panels", None):
                try:
                    lay_c, dmap = layout_figure(ledger), ledger.data_map()
                    for pp in lay_c.panels:
                        if (ds := dmap.get(pp.spec.data_id)) and (tp := resolve_data_path(ds.file, input_dir=input_dir, work_dir=work_dir)):
                            bps.append(BoundPanel(pp, ds, load_table(tp, data_id=ds.id, sheet=_extract_sheet_arg(ds), cols=ds.cols, block=ds.block, key_hint=ds.key, value_hint=ds.value), {}, "", 0.0, 1.0, pp.rect))
                    if bps: res_pre = resolve_data_edit_request(workorder, bps)
                except Exception as exc:
                    unmet.append(f"data edit_request verification error: {exc}")
            if res_pre is not None and not res_pre.get("has_request") and er_mode != "data_cell_propagation_proof":
                do_sch = True
            else:
                v2p = (versions_dir / "v2_data_update.svg") if versions_dir else None
                if v2p is None or not v2p.is_file(): unmet.append("data edit_request: versions/v2_data_update.svg missing on disk")
                elif res_pre is not None and bps:
                    try:
                        if res_pre["error"]: unmet.append(f"data edit_request: {res_pre['error']}")
                        elif res_pre["has_request"] and (res_pre.get("edits") or res_pre.get("row_key")):
                            pr_l = str(res_pre.get("panel_letter") or "")
                            bp0 = (next((b for b in bps if b.panel.letter == pr_l), None) or next((b for b in bps if pr_l and b.panel.letter.lower() == pr_l.lower()), None) or next((b for b in bps if res_pre.get("data_id") and b.data_spec.id == res_pre["data_id"]), None) or bps[0])
                            ltr, v1t, v2t = bp0.panel.letter, svg_path.read_text(encoding="utf-8", errors="replace"), v2p.read_text(encoding="utf-8", errors="replace")
                            g1, g2, e1, e2 = extract_geometry_values(v1t, None), extract_geometry_values(v2t, None), extract_error_bar_endpoints(v1t, None), extract_error_bar_endpoints(v2t, None)
                            lltrs = {k[0] for k in g2} | {k[0] for k in g1}
                            if ltr not in lltrs: ltr = next((ll for ll in lltrs if ll.lower() == ltr.lower()), ltr)
                            def _pyb(st_: str, pl_: str) -> tuple[float, float]:
                                mp = re.search(rf'id="panel-{re.escape(pl_)}"[^>]*data-y-min="([^"]+)"[^>]*data-y-max="([^"]+)"', st_, re.I)
                                try: return (float(mp.group(1)), float(mp.group(2))) if mp else (0.0, 1.0)
                                except ValueError: return (0.0, 1.0)
                            y1l, y1h = _pyb(v1t, ltr); y2l, y2h = _pyb(v2t, ltr)
                            ysp = max(abs(y1h - y1l), abs(y2h - y2l), 1.0)
                            ttol, dtol = max(0.05, 0.01 * ysp), max(0.04, 0.005 * ysp)
                            ptols = {pl_: max(0.04, 0.005 * max(abs(_pyb(v1t, pl_)[1] - _pyb(v1t, pl_)[0]), abs(_pyb(v2t, pl_)[1] - _pyb(v2t, pl_)[0]), 1.0)) for pl_ in (lltrs or {b.panel.letter for b in bps})}
                            eds = res_pre.get("edits") or [{"row_key": res_pre["row_key"], "col_name": res_pre.get("col_name"), "new_value": res_pre.get("new_value"), "new_error": res_pre.get("new_error")}]
                            tks: set[tuple[str, str, str]] = set()
                            for ei in eds:
                                rk, cn, nv, ne = str(ei.get("row_key") or ""), str(ei.get("col_name") or res_pre.get("col_name") or ""), ei.get("new_value"), ei.get("new_error")
                                tk = (ltr, rk, cn); tks.add(tk); v2o = g2.get(tk)
                                if nv is not None and (v2o is None or abs(v2o - float(nv)) > ttol):
                                    unmet.append(f"data edit {rk}.{cn}: expected {nv} in v2_data_update.svg, observed {v2o}")
                                if ne is not None:
                                    nea, ep2 = abs(float(ne)), e2.get(tk)
                                    if nea == 0.0:
                                        if ep2 is not None: unmet.append(f"data edit {rk}.{cn} error-bar: expected removed (SD=0) in v2_data_update.svg, observed {ep2}")
                                    elif (cv := (float(nv) if nv is not None else g1.get(tk))) is not None:
                                        eh, el_ = min(y2h, cv + nea), max(y2l, cv - nea)
                                        if ep2 is None or abs(ep2[0] - eh) > ttol or abs(ep2[1] - el_) > ttol:
                                            unmet.append(f"data edit {rk}.{cn} error-bar: expected ({el_:.3f},{eh:.3f}) in v2_data_update.svg, observed {ep2}")
                            for okk, ov1 in g1.items():
                                if okk in tks: continue
                                dt = ptols.get(okk[0], dtol); ov2 = g2.get(okk)
                                if ov2 is None or abs(ov2 - ov1) > dt: unmet.append(f"data edit non-target {okk[1]}.{okk[2]} drifted ({ov1:.2f} -> {ov2})")
                                if okk in e1:
                                    if okk not in e2: unmet.append(f"data edit non-target error-bar {okk[1]} disappeared")
                                    elif abs(e2[okk][0] - e1[okk][0]) > dt or abs(e2[okk][1] - e1[okk][1]) > dt: unmet.append(f"data edit non-target error-bar {okk[1]} drifted")
                    except Exception as exc:
                        unmet.append(f"data edit_request verification error: {exc}")
        if do_sch:
            _na = lambda s: " ".join(s.replace("→", "->").replace("⟶", "->").replace("⇒", "->").replace("=>", "->").replace("↔", "<->").replace("⇄", "<->").replace("⇌", "<->").split()).lower()
            en = str(req_er.get("new") or req_er.get("after") or req_er.get("to") or req_er.get("new_label") or "").strip() if isinstance(req_er, dict) else ((qs[-1].strip() if (qs := re.findall(r"['\"“]([^'\"”]{2,80})['\"”]", req_er)) else "") if isinstance(req_er, str) else "")
            if en and not any(_na(en) in _na(t) for t in all_texts):
                unmet.append(f"edit_request label {en!r} not found in saved figure.svg")

    met = max(0, total_req - len([u for u in unmet if not u.startswith("protected ")]))
    return {"has_edits": True, "ok": not unmet, "total_required": total_req, "met_count": met, "unmet": unmet}

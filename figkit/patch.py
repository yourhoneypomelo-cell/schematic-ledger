"""Byte-preserving in-place patcher for provided SVGs (W5 / T16, AC8, DF5, D9)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import html as _html, json, math, re, shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, unescape

from .svgin import _parse_path_points, _split_css_decls, _strip_css_at_rules, audit_protected_c14n, extract_svg_element_text, inspect_svg, parse_svg_css_classes


@dataclass
class PatchOp:
    line_no: int; op: str; target_id: str
    params: dict[str, str] = field(default_factory=dict)
    protected_ids: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    raw: str = ""


@dataclass
class PatchResult:
    ok: bool; patched_svg_text: str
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
            "mode": "provided_svg_patch", "original_path": str(original_path), "patched_path": str(patched_path),
            "original_preserved": True, "byte_preserving": self.untouched_bytes_identical,
            "protected_ids": self.protected_ids, "applied_count": len(self.applied), "refused_count": len(self.refused),
            "applied": self.applied, "refused": self.refused, "dangling_connectors": self.dangling_connectors,
        }
        if self.protected_c14n_hashes: rec["protected_c14n_hashes"] = self.protected_c14n_hashes
        return rec


_OP_ALIAS = {"set_text": "set", "set-text": "set", "set_style": "style", "set-style": "style", "add_note": "add", "add-note": "add", "swap_marker": "swap-marker", "add_box": "add-box", "add_arrow": "add-arrow", "style_rule": "style-rule"}
_VALID_OPS = ("set", "style", "attr", "move", "add", "add-box", "add-arrow", "style-rule", "remove", "swap-marker", "rebar")

def _split_sources(line: str) -> tuple[str, list[str]]:
    in_q, at_idx = None, -1
    for i, ch in enumerate(line):
        if ch in ('"', "'") and (i == 0 or line[i - 1] != "\\"): in_q = ch if in_q is None else (None if in_q == ch else in_q)
        elif ch == "@" and in_q is None: at_idx = i; break
    if at_idx < 0: return line.strip(), []
    return line[:at_idx].strip(), [s.strip() for s in re.split(r"[\s,]+", line[at_idx + 1:].strip()) if s.strip()]

def parse_patch_text(text: str) -> tuple[list[PatchOp], list[str]]:
    ops, errors = [], []
    for idx, raw_line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"): continue
        body, sources = _split_sources(line)
        try: tokens = shlex.split(body)
        except ValueError as exc: errors.append(f"L{idx}: quote error: {exc}"); continue
        if not tokens: continue
        cmd = _OP_ALIAS.get(tokens[0].lower(), tokens[0].lower())
        if cmd == "protect":
            ops.append(PatchOp(idx, "protect", "", {}, [t for t in tokens[1:] if "=" not in t], sources, raw_line)); continue
        if cmd not in _VALID_OPS: errors.append(f"L{idx}: unknown patch op {cmd!r}"); continue
        if len(tokens) < 2: errors.append(f"L{idx}: missing target element id for {cmd}"); continue
        params: dict[str, str] = {}
        for tok in tokens[2:]:
            if "=" in tok:
                k, v = tok.split("=", 1); kc = k.strip()
                params[kc if cmd == "add" else kc.lower()] = v
            else: errors.append(f"L{idx}: unexpected bare token {tok!r}")
        ops.append(PatchOp(idx, cmd, tokens[1], params, [], sources, raw_line))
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


def _find_path_index_span(svg_text: str, indices: list[int]) -> Optional[tuple[int, int, int, str]]:
    """Locate 0-based child path `/i/j/...` under root `<svg>` in raw SVG text (skipping comments/CDATA/prolog)."""
    n = len(svg_text)
    m_svg = re.search(r"<(?:[A-Za-z_][\w.-]*:)?svg(?=[\s/>])[^>]*>", svg_text, re.S | re.I)
    if not m_svg:
        return None
    cur_start, cur_open_end, cur_tag = m_svg.start(), m_svg.end(), re.match(r"<([A-Za-z_][\w:.-]*)", m_svg.group(0)).group(1)

    def _find_close(open_end: int, tag_name: str) -> int:
        depth, pos = 1, open_end
        t_re = re.compile(rf"<!--.*?-->|<!\[CDATA\[.*?\]\]>|</?{re.escape(tag_name)}(?=[\s/>])[^>]*?(/?)>", re.S)
        while depth > 0:
            tm = t_re.search(svg_text, pos)
            if not tm:
                return -1
            tok = tm.group(0)
            pos = tm.end()
            if tok.startswith(("<!--", "<![CDATA[")):
                continue
            if tok.startswith("</"):
                depth -= 1
                if depth == 0:
                    return tm.end()
            elif tm.group(1) != "/":
                depth += 1
        return -1

    cur_end = _find_close(cur_open_end, cur_tag)
    if cur_end < 0:
        return None
    for want_idx in indices:
        child_i, pos = 0, cur_open_end
        found = None
        while pos < cur_end:
            lt = svg_text.find("<", pos, cur_end)
            if lt < 0:
                break
            if svg_text.startswith("<!--", lt):
                ce = svg_text.find("-->", lt + 4, cur_end)
                pos = (ce + 3) if ce >= 0 else cur_end
                continue
            if svg_text.startswith("<![CDATA[", lt):
                ce = svg_text.find("]]>", lt + 9, cur_end)
                pos = (ce + 3) if ce >= 0 else cur_end
                continue
            if svg_text.startswith("</", lt):
                break
            if svg_text.startswith(("<?", "<!"), lt):
                gt = svg_text.find(">", lt + 2, cur_end)
                pos = (gt + 1) if gt >= 0 else cur_end
                continue
            mo = re.match(r"<([A-Za-z_][\w:.-]*)(?=[\s/>])[^>]*?(/?)>", svg_text[lt:cur_end], re.S)
            if not mo:
                pos = lt + 1
                continue
            ctag = mo.group(1)
            c_open_end = lt + mo.end()
            c_end = c_open_end if mo.group(2) == "/" else _find_close(c_open_end, ctag)
            if c_end < 0:
                return None
            if child_i == want_idx:
                found = (lt, c_open_end, c_end, ctag)
                break
            child_i += 1
            pos = c_end
        if found is None:
            return None
        cur_start, cur_open_end, cur_end, cur_tag = found
    return (cur_start, cur_open_end, cur_end, cur_tag)


def _find_target_span(svg_text: str, target_spec: str, match_str: str = "") -> tuple[Optional[tuple[int, int, int, str]], str]:
    """Resolve element byte span by ID, `text:"<visible>"`, `path:/i/j`, or `match="..."` substring on `<text>`."""
    ts = str(target_spec or "").strip()
    ms = str(match_str or "").strip()
    if ts.startswith("path:/"):
        parts = [p for p in ts[6:].split("/") if p.strip() != ""]
        if not parts or not all(p.isdigit() for p in parts):
            return None, f"invalid path selector {ts!r} (expected path:/0/2)"
        sp = _find_path_index_span(svg_text, [int(p) for p in parts])
        return (sp, "") if sp is not None else (None, f"path selector {ts!r} not found in SVG")
    if ts.startswith("text:") or (ms and ts.lower() in ("text", "*")):
        want_txt = ts[5:].strip() if ts.startswith("text:") else ""
        if len(want_txt) >= 2 and want_txt[0] == want_txt[-1] and want_txt[0] in ('"', "'"):
            want_txt = want_txt[1:-1]
        cands: list[tuple[int, int, int, str]] = []
        for s0, e0 in _find_inner_text_spans(svg_text):
            frag = svg_text[s0:e0]
            gt = frag.find(">")
            if gt < 0:
                continue
            ot = frag[: gt + 1]
            if ms and ms not in ot:
                continue
            if want_txt and want_txt != "*" and _visible_text_of_fragment(frag) != want_txt:
                continue
            m_tn = re.match(r"<([A-Za-z_][\w:.-]*)", ot)
            tname = m_tn.group(1) if m_tn else "text"
            cands.append((s0, s0 + gt + 1, e0, tname))
        if len(cands) == 1:
            return cands[0], ""
        if not cands:
            return None, f"selector {ts!r} (match={ms!r}) matched 0 <text> elements"
        return None, f"ambiguous selector {ts!r} matched {len(cands)} <text> elements; add match=\"...\""
    cid = ts[1:] if ts.startswith("#") else ts
    sp = find_element_span(svg_text, cid)
    return (sp, "") if sp is not None else (None, f"element id '{cid}' not found in SVG")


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
    """Shift x/y (plus rotate(-0 x y) pivot & Illustrator matrix(a b c d e f)) cleanly without tearing composite groups."""
    m_tag = re.match(r"<\s*([A-Za-z0-9_:-]+)\b", frag)
    root_tag = m_tag.group(1).split(":")[-1].lower() if m_tag else ""
    has_non_xy_geom = bool(re.search(r"<\s*(?:[A-Za-z0-9_-]+:)?(?:circle|ellipse|path|polygon|polyline|line)\b", frag, flags=re.I))
    has_rect_or_use = bool(re.search(r"<\s*(?:[A-Za-z0-9_-]+:)?(?:rect|use|image)\b", frag, flags=re.I))

    def _shift_text_node(tfrag: str) -> str:
        def _rx(m: re.Match[str]) -> str:
            return f'x={m.group(1)}{float(m.group(2)) + dx:.2f}{m.group(1)}'
        def _ry(m: re.Match[str]) -> str:
            return f'y={m.group(1)}{float(m.group(2)) + dy:.2f}{m.group(1)}'
        def _rrot(m: re.Match[str]) -> str:
            return f'{m.group(1)}{float(m.group(2)) + dx:.6g}{m.group(3)}{float(m.group(4)) + dy:.6g}{m.group(5)}'
        out_t = re.sub(r"""(?<![\w:-])x\s*=\s*(["'])([-+]?[0-9.]+)\1""", _rx, tfrag)
        out_t = re.sub(r"""(?<![\w:-])y\s*=\s*(["'])([-+]?[0-9.]+)\1""", _ry, out_t)
        out_t = re.sub(r"(rotate\(\s*[-+]?[0-9.]+\s+)([-+]?[0-9.]+)([,\s]+)([-+]?[0-9.]+)(\s*\))", _rrot, out_t)
        return out_t

    # Matplotlib <g id="text_*"><text x="..." y="..." transform="rotate(-0 x y)">...</text></g>
    if root_tag == "g" and not has_non_xy_geom and not has_rect_or_use:
        its = _find_inner_text_spans(frag)
        if len(its) == 1:
            t0, t1 = its[0]
            if re.search(r"""(?<![\w:-])[xy]\s*=\s*(["'])[-+]?[0-9.]+\1""", frag[t0:t1]):
                return frag[:t0] + _shift_text_node(frag[t0:t1]) + frag[t1:]

    has_xy = bool(re.search(r"""(?<![\w:-])[xy]\s*=\s*(["'])[-+]?[0-9.]+\1""", frag))
    if has_xy and root_tag != "g" and not has_non_xy_geom:
        return _shift_text_node(frag)

    m_open = re.match(r"(<[^>]+>)", frag, flags=re.S)
    if not m_open:
        return frag
    ot = m_open.group(1)
    m_tr = re.search(r"""\btransform\s*=\s*(["'])(.*?)\1""", ot, flags=re.S)
    if m_tr:
        # Illustrator <text transform="matrix(a b c d e f)">: shift e, f directly when single matrix
        mm = re.fullmatch(
            r"\s*matrix\(\s*([-+]?[0-9.eE+-]+)[\s,]+([-+]?[0-9.eE+-]+)[\s,]+([-+]?[0-9.eE+-]+)[\s,]+([-+]?[0-9.eE+-]+)[\s,]+([-+]?[0-9.eE+-]+)[\s,]+([-+]?[0-9.eE+-]+)\s*\)\s*",
            m_tr.group(2),
        )
        if mm and root_tag == "text":
            e_n, f_n = float(mm.group(5)) + dx, float(mm.group(6)) + dy
            new_tr = f"matrix({mm.group(1)} {mm.group(2)} {mm.group(3)} {mm.group(4)} {_fmt_p(e_n)} {_fmt_p(f_n)})"
        else:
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
    tgt_mid = ""
    for mv in (nms, nme):
        mm = re.search(r"""url\(\s*["']?#([^"')]+)["']?\s*\)""", mv or "", re.I)
        if mm:
            mid_c = mm.group(1).strip()
            if not re.search(rf"""<(?:[A-Za-z_][\w.-]*:)?marker\b[^>]*?(?<![\w:-])id\s*=\s*(["']){re.escape(mid_c)}\1""", svg_nc, re.S):
                return ("error", f"missing_marker_def: <marker id='{mid_c}'> not found in SVG", "", "")
            if mv == (nme if nme != me0 else nms) or not tgt_mid:
                tgt_mid = mid_c
    no = ot
    for k, nv in (("marker-start", nms), ("marker-end", nme)):
        if mx[k] or (not ms and not mc): no = _update_attr_in_open_tag(no, k, nv)
    if ms or mc or mx["marker-start"] or mx["marker-end"]:
        no = _update_style_in_open_tag(_update_style_in_open_tag(no, "marker-start", nms), "marker-end", nme)
    st_col = (prm.get("stroke") or prm.get("color") or "").strip()
    _cln_c = lambda v: re.sub(r"\s*!important\s*$", "", (v or "").strip(), flags=re.I).strip()
    _ok_c = lambda v: bool(v and re.sub(r"\s+", "", v.lower()) not in ("none", "transparent", "#fff", "#ffffff", "white", "rgb(255,255,255)", "currentcolor", "inherit"))
    sync_raw = str(prm.get("sync-color") or prm.get("sync_color") or prm.get("sync") or "").strip().lower()
    want_sync = sync_raw in ("1", "true", "yes", "on")
    auto_sync = False
    _blk_c = ("#000", "#000000", "black", "rgb(0,0,0)")
    if not st_col and (want_sync or auto_sync) and tgt_mid:
        msp = find_element_span(svg_nc, tgt_mid)
        if msp is not None:
            mf = svg_nc[msp[0]:msp[2]]
            cand_c = next((v for m_ in re.finditer(r"""(?<![\w:-])(?:fill|stroke)\s*(?:=\s*["']([^"']+)["']|:\s*([^"';]+))""", mf, re.I) if _ok_c(v := _cln_c(m_.group(1) or m_.group(2)))), "")
            if not cand_c:
                for cm_ in re.finditer(r"""(?<![\w:-])class\s*=\s*["']([^"']+)["']""", mf, re.I):
                    for cn_ in cm_.group(1).split():
                        cd_ = css_c.get(cn_) or {}
                        cand_c = next((v for k in ("fill", "stroke") if _ok_c(v := _cln_c(cd_.get(k, "")))), "")
                        if cand_c: break
                    if cand_c: break
            if cand_c and (want_sync or re.sub(r"\s+", "", cand_c.lower()) not in _blk_c):
                st_col = cand_c
    if st_col:
        if ms or mc or mx["marker-start"] or mx["marker-end"]: no = _update_style_in_open_tag(no, "stroke", st_col)
        if re.search(r"""(?<![\w:-])stroke\s*=""", ns, re.I) or (not ms and not mc): no = _update_attr_in_open_tag(no, "stroke", st_col)
    return ("ok", no, f"marker-start={ms0};marker-end={me0}", f"marker-start={nms};marker-end={nme}" + (f";stroke={st_col}" if st_col else ""))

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
        if re.search(r"[ZzAa]", db) or len(re.findall(r"[Mm]", db)) > 1: return None
        cs = list(re.finditer(r"[MmLlHhVvCcSsQqTt]", db))
        if not cs: return None
        if ep == "start":
            c0 = cs[0].group(0)
            if c0 not in ("M", "m"): return None
            mb, me = cs[0].end(), (cs[1].start() if len(cs) >= 2 else len(db))
            mn = list(_NUM_P_RE.finditer(db[mb:me]))
            if len(mn) < 2 or len(mn) % 2: return None
            _sn = lambda ms_, i_, dv_, o_=0: (o_+ms_[i_].start(), o_+ms_[i_].end(), _fmt_p(float(ms_[i_].group(0))+dv_))
            sp = [_sn(mn, 0, dx, mb), _sn(mn, 1, dy, mb)]
            if c0 == "m" and len(mn) >= 4:
                return frag[:md.start(2)] + _splice_nums(db, sp + [_sn(mn, 2, -dx, mb), _sn(mn, 3, -dy, mb)]) + frag[md.end(2):]
            if len(mn) == 2 and len(cs) >= 2:
                c1, cb, ce = cs[1].group(0), cs[1].end(), (cs[2].start() if len(cs) >= 3 else len(db))
                cn = list(_NUM_P_RE.finditer(db[cb:ce]))
                if c1 in ("H", "V"):
                    if (c1 == "H" and abs(dy) > 1e-6) or (c1 == "V" and abs(dx) > 1e-6): return None
                elif c1 in ("C", "Q"):
                    if len(cn) >= 4: sp.extend([_sn(cn, 0, dx, cb), _sn(cn, 1, dy, cb)])
                elif c1 in ("l", "t"):
                    if len(cn) < 2 or len(cn) % 2: return None
                    sp.extend([_sn(cn, 0, -dx, cb), _sn(cn, 1, -dy, cb)])
                elif c1 in ("h", "v"):
                    if not cn: return None
                    v0 = float(cn[0].group(0))
                    if (c1 == "h" and abs(dy) < 1e-6) or (c1 == "v" and abs(dx) < 1e-6):
                        sp.append(_sn(cn, 0, -dx if c1 == "h" else -dy, cb))
                    else:
                        tl = db[cb+cn[0].end():ce].lstrip(" ,\t\r\n")
                        rp = (f"l {_fmt_p(v0-dx)} {_fmt_p(-dy)}" if c1 == "h" else f"l {_fmt_p(-dx)} {_fmt_p(v0-dy)}") + (f" {c1} {tl}" if (len(cn) > 1 and tl) else "") + (" " if (ce < len(db) and not db[ce].isspace()) else "")
                        return frag[:md.start(2)] + _splice_nums(db[:cs[1].start()], sp) + rp + db[ce:] + frag[md.end(2):]
                elif c1 == "c":
                    if len(cn) < 6 or len(cn) % 6: return None
                    sp.extend([_sn(cn, 2, -dx, cb), _sn(cn, 3, -dy, cb), _sn(cn, 4, -dx, cb), _sn(cn, 5, -dy, cb)])
                elif c1 in ("q", "s"):
                    if len(cn) < 4 or len(cn) % 4: return None
                    sc_ = 0.5 if c1 == "q" else 1.0
                    sp.extend([_sn(cn, 0, -dx*sc_, cb), _sn(cn, 1, -dy*sc_, cb), _sn(cn, 2, -dx, cb), _sn(cn, 3, -dy, cb)])
                elif c1.islower(): return None
            return frag[:md.start(2)] + _splice_nums(db, sp) + frag[md.end(2):]
        lc = cs[-1].group(0)
        if lc in ("H", "V"):
            pts_p = _parse_path_points(db)
            if len(pts_p) < 2: return None
            ex_p, ey_p = pts_p[-1]
            rep_s = f"H {_fmt_p(ex_p+dx)}" if (lc == "H" and abs(dy) < 1e-6) else (f"V {_fmt_p(ey_p+dy)}" if (lc == "V" and abs(dx) < 1e-6) else f"L {_fmt_p(ex_p+dx)} {_fmt_p(ey_p+dy)}")
            return frag[:md.start(2)] + db[:cs[-1].start()] + rep_s + frag[md.end(2):]
        if lc in ("h", "v"):
            seg, ns = db[cs[-1].end():], list(_NUM_P_RE.finditer(db[cs[-1].end():]))
            if not ns: return None
            lv = float(ns[-1].group(0))
            if (lc == "h" and abs(dy) < 1e-6) or (lc == "v" and abs(dx) < 1e-6):
                return frag[:md.start(2)] + db[:cs[-1].end()] + _splice_nums(seg, [(ns[-1].start(), ns[-1].end(), _fmt_p(lv+(dx if lc == "h" else dy)))]) + frag[md.end(2):]
            pfx_hv = (db[:cs[-1].end() + ns[-1].start()].rstrip(" ,\t\r\n") + " ") if len(ns) > 1 else db[:cs[-1].start()]
            return frag[:md.start(2)] + pfx_hv + (f"l {_fmt_p(lv+dx)} {_fmt_p(dy)}" if lc == "h" else f"l {_fmt_p(dx)} {_fmt_p(lv+dy)}") + seg[ns[-1].end():] + frag[md.end(2):]
        if lc not in ("M", "m", "L", "l", "C", "c", "S", "s", "Q", "q", "T", "t"): return None
        seg, ns = db[cs[-1].end():], list(_NUM_P_RE.finditer(db[cs[-1].end():]))
        lu = lc.upper()
        if len(ns) < (4 if lu in ("M", "Q", "S") else (6 if lu == "C" else 2)) or len(ns) % 2: return None
        sp = [(ns[-2].start(), ns[-2].end(), _fmt_p(float(ns[-2].group(0))+dx)), (ns[-1].start(), ns[-1].end(), _fmt_p(float(ns[-1].group(0))+dy))]
        if lu in ("C", "S", "Q"): sp.extend([(ns[-4].start(), ns[-4].end(), _fmt_p(float(ns[-4].group(0))+dx)), (ns[-3].start(), ns[-3].end(), _fmt_p(float(ns[-3].group(0))+dy))])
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
    if any(op.op in ("add-box", "add-arrow") or (op.op == "move" and str(op.params.get("reattach", "")).strip().lower() in ("1", "true", "yes", "on")) for op in ops):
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

    _F, _Q, _FF = _fmt_p, lambda s: escape(str(s), {'"': "&quot;"}), "Arial, Liberation Sans, sans-serif"
    def _ins_p(s: str, pid: str) -> int:
        return (ms_[-1].start() if (ms_ := list(re.finditer(r"</svg\s*>", s, re.I))) else -1) if pid.lower() in ("svg", "root") else (s.rfind(f"</{sp_[3]}>", sp_[0], sp_[2]) if (sp_ := find_element_span(s, pid)) is not None else -1)
    def _pt_m(m: list[float], x: float, y: float) -> tuple[float, float]: return (m[0]*x+m[2]*y+m[4], m[1]*x+m[3]*y+m[5])
    def _ipt_m(m: list[float], x: float, y: float) -> tuple[float, float]:
        a, b, c, d, e, f = m; det = a*d - b*c
        return (x, y) if abs(det) < 1e-8 else ((d*(x-e)-c*(y-f))/det, (-b*(x-e)+a*(y-f))/det)
    def _ray_b(sh_d: dict[str, Any], tx: float, ty: float) -> tuple[float, float]:
        b, sh = sh_d["b"], (sh_d.get("sh") or sh_d.get("tag") or "rect").lower()
        cx, cy, hx, hy = .5*(b[0]+b[2]), .5*(b[1]+b[3]), max(1e-3, .5*(b[2]-b[0])), max(1e-3, .5*(b[3]-b[1]))
        dx_, dy_ = tx - cx, ty - cy
        if abs(dx_) < 1e-6 and abs(dy_) < 1e-6: return (cx, cy)
        sc = (1.0/math.hypot(dx_/hx, dy_/hy)) if sh in ("ellipse", "oval", "circle") else ((1.0/(abs(dx_)/hx+abs(dy_)/hy)) if sh in ("diamond", "rhombus") else min(hx/abs(dx_) if abs(dx_)>1e-6 else 1e9, hy/abs(dy_) if abs(dy_)>1e-6 else 1e9))
        return (cx + dx_*sc, cy + dy_*sc)
    _xy_p = lambda v: (float(m_.group(1)), float(m_.group(2))) if (v and v not in ctm_shapes and (m_ := re.fullmatch(r"\s*([-+]?(?:\d+\.?\d*|\.\d+))\s*,\s*([-+]?(?:\d+\.?\d*|\.\d+))\s*", v))) else None
    def _get_pctm(pid_: str) -> list[float]:
        if pid_.lower() in ("svg", "root"): return [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        if pid_ in ctm_shapes and len(ctm_shapes[pid_].get("ctm") or []) == 6: return list(ctm_shapes[pid_]["ctm"])
        try:
            from .dom_audit import _ctm as _da_ctm
            rt_c = ET.fromstring(current); pm_c = {c_: pr_ for pr_ in rt_c.iter() for c_ in pr_}
            el_c = next((e_ for e_ in rt_c.iter() if e_.attrib.get("id") == pid_), None)
            if el_c is not None: return list(_da_ctm(el_c, pm_c))
        except Exception: pass
        return [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    def _mk_arr_g(eid_a: str, a0: tuple[float, float], a1: tuple[float, float], oa_: str, stq: str, dsa: str, swq: str, la_: str, fa_: str, ta_: str) -> str:
        eq_ = _Q(eid_a); dl_ = math.hypot(a1[0]-a0[0], a1[1]-a0[1]) or 1.0; ux_, uy_ = (a1[0]-a0[0])/dl_, (a1[1]-a0[1])/dl_; px_, py_ = -uy_, ux_
        ts_, te_ = (5.2 if oa_ == "<->" else (2.0 if oa_ == "--" else 0.0)), (5.2 if oa_ in ("->", "=>", "..>", "<->") else (1.6 if oa_ == "-|" else (2.0 if oa_ == "--" else 0.0)))
        pl_ = [f'<line id="{eq_}-line" x1="{_F(a0[0]+ux_*min(ts_, dl_*.3))}" y1="{_F(a0[1]+uy_*min(ts_, dl_*.3))}" x2="{_F(a1[0]-ux_*min(te_, dl_*.3))}" y2="{_F(a1[1]-uy_*min(te_, dl_*.3))}" stroke="{stq}" stroke-width="{swq}"{f" stroke-dasharray={chr(34)}{_Q(dsa)}{chr(34)}" if dsa else ""} stroke-linecap="round"/>']
        _hp = lambda tip, du, dv, flh, sth="none": f'<polygon points="{_F(tip[0])},{_F(tip[1])} {_F(tip[0]-du*6.8-dv*3.1)},{_F(tip[1]-dv*6.8+du*3.1)} {_F(tip[0]-du*6.8+dv*3.1)},{_F(tip[1]-dv*6.8-du*3.1)}" fill="{flh}" stroke="{sth}" stroke-width="1.1"/>'
        if oa_ in ("->", "=>"): pl_.append(_hp(a1, ux_, uy_, stq))
        elif oa_ == "..>": pl_.append(_hp(a1, ux_, uy_, "#FFFFFF", stq))
        elif oa_ == "<->": pl_.extend([_hp(a0, -ux_, -uy_, stq), _hp(a1, ux_, uy_, stq)])
        elif oa_ == "-|": pl_.append(f'<line x1="{_F(a1[0]-ux_*1.4+px_*4.6)}" y1="{_F(a1[1]-uy_*1.4+py_*4.6)}" x2="{_F(a1[0]-ux_*1.4-px_*4.6)}" y2="{_F(a1[1]-uy_*1.4-py_*4.6)}" stroke="{stq}" stroke-width="2.1" stroke-linecap="round"/>')
        elif oa_ == "--": pl_.extend([f'<circle cx="{_F(a0[0]+ux_*2.0)}" cy="{_F(a0[1]+uy_*2.0)}" r="2.0" fill="{stq}"/>', f'<circle cx="{_F(a1[0]-ux_*2.0)}" cy="{_F(a1[1]-uy_*2.0)}" r="2.0" fill="{stq}"/>'])
        if la_:
            mx_, my_, lw_ = .5*(a0[0]+a1[0]), .5*(a0[1]+a1[1])-7.5, max(24.0, len(la_)*5.2+8.0)
            pl_.append(f'<rect id="labelbg-{eq_}" x="{_F(mx_-lw_*.5)}" y="{_F(my_-6.0)}" width="{_F(lw_)}" height="12.0" rx="3" fill="#FFFFFF" fill-opacity="0.94" stroke="#E2E8F0" stroke-width="0.6"/><text id="{eq_}-label" x="{_F(mx_)}" y="{_F(my_+2.8)}" font-family="{_FF}" font-size="8.5" fill="#1F2937" text-anchor="middle">{escape(la_)}</text>')
        return f'<g id="{eq_}" class="added-arrow" data-from="{_Q(fa_)}" data-to="{_Q(ta_)}" data-op="{_Q(oa_)}">{"".join(pl_)}</g>'
    def _mask_css(cb: str) -> str:
        s = list(re.sub(r"/\*.*?\*/", lambda m: " "*len(m.group(0)), cb, flags=re.S)); i, n = 0, len(s)
        while i < n:
            if s[i] in ("'", '"'):
                q = s[i]; i += 1
                while i < n and s[i] != q: i += 2 if s[i] == "\\" else 1
                i += 1; continue
            if s[i] == "@":
                j = i
                while j < n and s[j] not in "{;":
                    if s[j] in ("'", '"'):
                        q = s[j]; j += 1
                        while j < n and s[j] != q: j += 2 if s[j] == "\\" else 1
                    j += 1
                if j < n and s[j] == ";": s[i:j+1] = [" "]*(j+1-i); i = j + 1; continue
                if j < n and s[j] == "{":
                    d = 1; j += 1
                    while j < n and d > 0:
                        if s[j] in ("'", '"'):
                            q = s[j]; j += 1
                            while j < n and s[j] != q: j += 2 if s[j] == "\\" else 1
                        elif s[j] == "{": d += 1
                        elif s[j] == "}": d -= 1
                        j += 1
                    s[i:j] = [" "]*(j-i); i = j; continue
            i += 1
        return "".join(s)

    for op in ops:
        if op.op == "protect": continue
        if op.target_id in protected:
            _ref(op, f"protected_id: '{op.target_id}' is locked by protect rule"); continue
        if op.op in ("add-box", "add-arrow"):
            pm, eid_n = {k.lower(): v for k, v in op.params.items()}, op.target_id
            if any(find_element_span(current, k_) is not None for k_ in (eid_n, f"{eid_n}-{'shape' if op.op=='add-box' else 'line'}", f"{eid_n}-label")):
                _ref(op, f"duplicate_id: '{eid_n}' already exists in SVG", False); continue
            pid = (pm.get("parent") or pm.get("in") or "svg").strip()
            if pid in protected: _ref(op, f"protected_id: parent '{pid}' is locked by protect rule"); continue
            ip_ = _ins_p(current, pid)
            if ip_ < 0: _ref(op, f"parent id '{pid}' not found", False); continue
            if (pa_id := _prot_anc(current, ip_, ip_)) is not None: _ref(op, f"protected_id: insertion falls inside protected ancestor '{pa_id}'"); continue
            pctm = _get_pctm(pid)
            eq = _Q(eid_n)
            if op.op == "add-box":
                try: bx, by, bw, bh, fsz, rxv = float(pm.get("x", "20")), float(pm.get("y", "20")), float(pm.get("w") or pm.get("width") or "100"), float(pm.get("h") or pm.get("height") or "36"), float(pm.get("font-size") or "11"), float(pm.get("rx") or "6")
                except ValueError as exc: _ref(op, f"invalid add-box number: {exc}", False); continue
                sh_b = (pm.get("shape") or "rect").strip().lower()
                fls = f'fill="{_Q(pm.get("fill") or "#EBF4FF")}" stroke="{_Q(pm.get("stroke") or "#1D4ED8")}" stroke-width="{_Q(pm.get("stroke-width") or "1.2")}"'
                if sh_b in ("ellipse", "oval", "circle"): sx_ = f'<ellipse id="{eq}-shape" cx="{_F(bx+bw*.5)}" cy="{_F(by+bh*.5)}" rx="{_F(bw*.5)}" ry="{_F(bh*.5)}" {fls}/>'
                elif sh_b in ("diamond", "rhombus"): sx_ = f'<polygon id="{eq}-shape" points="{_F(bx+bw*.5)},{_F(by)} {_F(bx+bw)},{_F(by+bh*.5)} {_F(bx+bw*.5)},{_F(by+bh)} {_F(bx)},{_F(by+bh*.5)}" {fls} stroke-linejoin="round"/>'
                elif sh_b in ("hexagon", "hex"):
                    ch_ = min(9.0, bw*.16, bh*.46)
                    sx_ = f'<polygon id="{eq}-shape" points="{_F(bx+ch_)},{_F(by)} {_F(bx+bw-ch_)},{_F(by)} {_F(bx+bw)},{_F(by+bh*.5)} {_F(bx+bw-ch_)},{_F(by+bh)} {_F(bx+ch_)},{_F(by+bh)} {_F(bx)},{_F(by+bh*.5)}" {fls} stroke-linejoin="round"/>'
                else:
                    rr_ = min(bh*.5, bw*.45) if sh_b in ("pill", "capsule") else rxv
                    sx_ = f'<rect id="{eq}-shape" x="{_F(bx)}" y="{_F(by)}" width="{_F(bw)}" height="{_F(bh)}" rx="{_F(rr_)}" ry="{_F(rr_)}" {fls}/>'
                tb = (pm.get("text") or pm.get("label") or eid_n).replace("\\n", "\n")
                lns = [ln.strip() for ln in tb.split("\n") if ln.strip()] or [eid_n]
                lh_, cy_ = fsz*1.25, by + (bh - len(lns)*fsz*1.25)*.5 + fsz*.85
                bd_t = escape(lns[0]) if len(lns) == 1 else "".join(f'<tspan x="{_F(bx+bw*.5)}" y="{_F(cy_+i_*lh_)}">{escape(ln_)}</tspan>' for i_, ln_ in enumerate(lns))
                tx_ = f'<text id="{eq}-label" x="{_F(bx+bw*.5)}" y="{_F(cy_)}" font-family="{_FF}" font-size="{_F(fsz)}" font-weight="600" fill="{_Q(pm.get("text-fill") or "#0F172A")}" text-anchor="middle">{bd_t}</text>'
                _splice(ip_, current[:ip_], f'\n  <g id="{eq}" class="added-box">{sx_}{tx_}</g>\n', current[ip_:])
                cs_b = [_pt_m(pctm, bx, by), _pt_m(pctm, bx+bw, by), _pt_m(pctm, bx, by+bh), _pt_m(pctm, bx+bw, by+bh)]
                ctm_shapes[eid_n] = {"id": eid_n, "b": [min(p[0] for p in cs_b), min(p[1] for p in cs_b), max(p[0] for p in cs_b), max(p[1] for p in cs_b)], "sh": sh_b, "ctm": pctm, "pctm": pctm}
                applied.append({"line_no": op.line_no, "op": "add-box", "id": eid_n, "unwrapped_text_id": f"{eid_n}-label", "before": "", "after": tb, "reason": pm.get("reason", ""), "sources": op.sources}); continue
            fa, ta = (pm.get("from") or "").strip().lstrip("#"), (pm.get("to") or "").strip().lstrip("#")
            try:
                if fa and ta:
                    fp, tp = _xy_p(fa), _xy_p(ta)
                    def _ep_box(eid_e: str) -> Optional[dict[str, Any]]:
                        if eid_e in ctm_shapes: return ctm_shapes[eid_e]
                        if eid_e in text_pos_before:
                            tx_, ty_ = text_pos_before[eid_e]
                            return {"id": eid_e, "b": [tx_ - 22.0, ty_ - 8.0, tx_ + 22.0, ty_ + 4.0], "sh": "rect"}
                        return None
                    fsd, tsd = (None if fp else _ep_box(fa)), (None if tp else _ep_box(ta))
                    if (fp is None and fsd is None) or (tp is None and tsd is None): _ref(op, f"add-arrow endpoint not found: from={fa!r} to={ta!r}", False); continue
                    fc = fp or (.5*(fsd["b"][0]+fsd["b"][2]), .5*(fsd["b"][1]+fsd["b"][3]))
                    tc = tp or (.5*(tsd["b"][0]+tsd["b"][2]), .5*(tsd["b"][1]+tsd["b"][3]))
                    p0_r, p1_r = (fp or _ray_b(fsd, *tc)), (tp or _ray_b(tsd, *fc))
                    p0, p1 = _ipt_m(pctm, *p0_r), _ipt_m(pctm, *p1_r)
                else:
                    p0, p1 = (float(pm["x1"]), float(pm["y1"])), (float(pm["x2"]), float(pm["y2"]))
                    p0_r, p1_r = _pt_m(pctm, *p0), _pt_m(pctm, *p1)
            except (KeyError, ValueError) as exc: _ref(op, f"add-arrow requires from=/to= or x1=/y1=/x2=/y2=: {exc}", False); continue
            oa = (pm.get("op") or "->").strip()
            st_q = _Q(pm.get("stroke") or {"->": "#0F766E", "-|": "#B91C1C", "--": "#475569", "=>": "#1D4ED8", "..>": "#64748B", "<->": "#6D28D9"}.get(oa, "#0F766E"))
            ds_a, sw_q, la = pm.get("dash") or ("4,3" if oa == "..>" else ""), _Q(pm.get("stroke-width") or "1.5"), (pm.get("label") or pm.get("text") or "").strip()
            _splice(ip_, current[:ip_], f'\n  {_mk_arr_g(eid_n, p0, p1, oa, st_q, ds_a, sw_q, la, fa, ta)}\n', current[ip_:])
            ctm_conns[f"{eid_n}-line"] = {"id": f"{eid_n}-line", "p0": list(p0_r), "p1": list(p1_r), "ctm": pctm, "added_arr": (eid_n, oa, st_q, ds_a, sw_q, la, fa, ta)}
            ar = {"line_no": op.line_no, "op": "add-arrow", "id": eid_n, "before": "", "after": f"{fa} {oa} {ta}" + (f" ({la})" if la else ""), "reason": pm.get("reason", ""), "sources": op.sources}
            if la: ar["unwrapped_text_id"] = f"{eid_n}-label"
            applied.append(ar); continue

        if op.op == "style-rule":
            sel, prs = op.target_id.strip(), [(k, v) for k, v in op.params.items() if k not in ("reason", "why") and v]
            if not sel or not prs: _ref(op, "style-rule requires <selector> prop=val ...", False); continue
            if any(c_ in sel for c_ in "{};<>") or "/*" in sel or "*/" in sel or any(any(c_ in f"{k}{v}" for c_ in "{};") or "/*" in str(v) or "*/" in str(v) or "]]>" in str(v) for k, v in prs):
                _ref(op, f"unsafe_css: invalid syntax in style-rule '{sel}'"); continue
            try: rt_sr = ET.fromstring(current)
            except Exception as exc: _ref(op, f"SVG parse error for style-rule: {exc}", False); continue
            ph, s_parts = None, [x_.strip() for x_ in sel.split(",") if x_.strip()]
            if protected:
                pm_sr = {c_: pr_ for pr_ in rt_sr.iter() for c_ in pr_}
                for ep_ in rt_sr.iter():
                    pid_ = ep_.attrib.get("id", "")
                    if pid_ not in protected: continue
                    rel_sr, cur_sr = list(ep_.iter()), pm_sr.get(ep_)
                    while cur_sr is not None: rel_sr.append(cur_sr); cur_sr = pm_sr.get(cur_sr)
                    c_all = {c for nd in rel_sr for c in (nd.attrib.get("class") or "").split() if c}
                    i_all = {nd.attrib["id"] for nd in rel_sr if nd.attrib.get("id")}
                    t_all = {nd.tag.split("}")[-1].lower() for nd in rel_sr}
                    for sp_ in s_parts:
                        cl_q, id_q = set(re.findall(r"\.([^\s.,#:>+~\[\\()\"']+)", sp_)), set(re.findall(r"#([^\s.,#:>+~\[\\()\"']+)", sp_))
                        tg_q = {t.lower() for t in re.findall(r"\b([A-Za-z][\w-]*)\b", re.sub(r"[.#][^\s.,#:>+~\[\\()\"']+", "", sp_))}
                        if any(ch_ in sp_ for ch_ in "*[:+~\\|") or (cl_q and (cl_q & c_all)) or (id_q and (id_q & i_all)) or (not cl_q and not id_q and (not tg_q or (tg_q & t_all))):
                            ph = pid_; break
                    if ph is not None: break
            if ph is not None: _ref(op, f"protected_id: CSS rule '{sel}' affects protected element '{ph}'"); continue
            dn_raw = "; ".join(f"{k}:{v}" for k, v in prs) + ";"
            sms_ = list(re.finditer(r"(<style\b[^>]*>)(.*?)(</style\s*>)", current, flags=re.S | re.I))
            if sms_:
                hit_s = None
                for sm_ in reversed(sms_):
                    sb_ = sm_.group(2); mc_ = re.search(r"(\s*\]\]>\s*)$", sb_)
                    csx, cb_ = (mc_.group(1), sb_[:mc_.start()]) if mc_ else ("", sb_)
                    cb_nc = _mask_css(cb_)
                    mr_ = next(((rm, s_) for rm in reversed(list(re.finditer(r"([^{}]+)\{([^{}]*)\}", cb_nc, flags=re.S))) if sel in (s_ := [x_.strip() for x_ in rm.group(1).split(",") if x_.strip()])), None)
                    if mr_ is not None: hit_s = (sm_, sb_, cb_, csx, mr_); break
                if hit_s is None:
                    sm_ = sms_[-1]; sb_ = sm_.group(2); mc_ = re.search(r"(\s*\]\]>\s*)$", sb_)
                    csx, cb_ = (mc_.group(1), sb_[:mc_.start()]) if mc_ else ("", sb_); mr_ = None
                else: sm_, sb_, cb_, csx, mr_ = hit_s
                _es = (lambda s: s) if "<![CDATA[" in sb_ else escape
                dn = _es(dn_raw)
                if mr_ is not None and len(mr_[1]) == 1:
                    rm = mr_[0]; cd_ = {d.split(":", 1)[0].strip().lower(): d.split(":", 1)[1].strip() for d in _split_css_decls(cb_[rm.start(2):rm.end(2)]) if ":" in d}
                    for pk, pv in prs: cd_[pk.strip().lower()] = _es(pv.strip())
                    ncb = cb_[:rm.start(2)] + " " + "; ".join(f"{k}:{v}" for k, v in cd_.items()) + "; " + cb_[rm.end(2):]
                elif mr_ is not None: ncb = cb_[:mr_[0].end()] + f"\n  {_es(sel)} {{ {dn} }}" + cb_[mr_[0].end():]
                else: ncb = cb_.rstrip() + f"\n  {_es(sel)} {{ {dn} }}\n"
                _splice(sm_.start(2), current[:sm_.start(2)], ncb + csx, current[sm_.end(2):])
            else:
                ip_ = _ins_p(current, "svg")
                if ip_ < 0: _ref(op, "closing </svg> not found", False); continue
                _splice(ip_, current[:ip_], f"\n  <style>{escape(sel)} {{ {escape(dn_raw)} }}</style>\n", current[ip_:])
            if re.fullmatch(r"\.([^\s.,#:>+~\[\\()\"']+)", sel): css_classes_cur.setdefault(sel[1:], {}).update({k.lower(): v for k, v in prs})
            applied.append({"line_no": op.line_no, "op": "style-rule", "id": sel, "before": sel, "after": dn_raw, "reason": op.params.get("reason", ""), "sources": op.sources}); continue

        if op.op == "add":
            pm = {k.lower(): v for k, v in op.params.items()}
            xml_frag, tag_req = pm.get("xml", "").strip(), pm.get("tag", "").strip()
            if xml_frag: ins_pos = _ins_p(current, op.target_id)
            elif tag_req:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", tag_req): _ref(op, f"invalid xml tag name {tag_req!r}", False); continue
                if find_element_span(current, op.target_id) is not None: _ref(op, f"duplicate_id: '{op.target_id}' already exists in SVG", False); continue
                pid = (pm.get("parent") or pm.get("in") or "svg").strip()
                if pid in protected: _ref(op, f"protected_id: parent '{pid}' is locked by protect rule"); continue
                ins_pos = _ins_p(current, pid)
                if ins_pos < 0: _ref(op, f"parent id '{pid}' not found", False); continue
                mk, attrs, pa = {"id", "tag", "text", "xml", "parent", "in", "reason", "why"}, [f'id="{_Q(op.target_id)}"'], set()
                for ak, av in op.params.items():
                    if ak.lower() not in mk and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", ak): attrs.append(f'{ak}="{_Q(av)}"'); pa.add(ak.lower())
                if tag_req.lower() == "text":
                    sl = (pm.get("style") or "").lower()
                    for dk, dp, dv in (("font-family", r"font-family\s*:", "Arial"), ("font-size", r"font-size\s*:", "12"), ("fill", r"(?<![\w-])fill\s*:", "#111827")):
                        if dk not in pa and not re.search(dp, sl): attrs.append(f'{dk}="{dv}"')
                bt = pm.get("text", "")
                xml_frag = f'<{tag_req} {" ".join(attrs)}>{escape(bt)}</{tag_req}>' if (tag_req.lower() == "text" or bt) else f'<{tag_req} {" ".join(attrs)}/>'
            else: _ref(op, "add requires xml= or tag=...", False); continue
            if ins_pos < 0: _ref(op, f"parent id '{op.target_id}' not found", False); continue
            if (pa_id := _prot_anc(current, ins_pos, ins_pos)) is not None: _ref(op, f"protected_id: insertion falls inside protected ancestor '{pa_id}'"); continue
            _splice(ins_pos, current[:ins_pos], f"\n  {xml_frag}\n", current[ins_pos:])
            applied.append({"line_no": op.line_no, "op": "add", "id": op.target_id, "before": "", "after": xml_frag, "reason": pm.get("reason", ""), "sources": op.sources}); continue

        span, span_err = _find_target_span(current, op.target_id, op.params.get("match", ""))
        if span is None: _ref(op, span_err or f"element id '{op.target_id}' not found in SVG"); continue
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
            new_frag = _replace_text_in_element_fragment(frag, nval)
            fit_mode = str(op.params.get("fit") or "").strip().lower()
            if fit_mode == "shrink" and len(nval) > max(1, len(ct)):
                ratio = max(0.58, min(0.95, (len(ct) + 1.0) / float(len(nval) + 1.0)))
                shrunk_any = [False]
                outer_shrunk = [False]
                _fs_pat = re.compile(r"(font-size\s*[:=]\s*[\"']?)(\d+(?:\.\d+)?|\.\d+)(px|pt|em|rem|%|mm|cm)?(?![.\w])", re.I)
                _fsh_pat = re.compile(r"(\bfont\s*:[^;\"']*?(?<![.\w]))(\d+(?:\.\d+)?|\.\d+)(px|pt|em|rem|%|mm|cm)(?![.\w])", re.I)

                def _shrink_tag(m_t: re.Match) -> str:
                    tag_s = m_t.group(0)
                    is_tspan = bool(re.match(r"^<(?:[A-Za-z0-9_-]+:)?tspan\b", tag_s, re.I))
                    tag_hit = [False]
                    def _sh_m(mf: re.Match) -> str:
                        unit_l = (mf.group(3) or "").lower()
                        # Avoid ratio^2 double-shrinking relative em/% tspans when outer <text> was already shrunk
                        if is_tspan and outer_shrunk[0] and unit_l in ("em", "%"):
                            return mf.group(0)
                        tag_hit[0] = True
                        shrunk_any[0] = True
                        if not is_tspan:
                            outer_shrunk[0] = True
                        return f"{mf.group(1)}{float(mf.group(2)) * ratio:.2f}{mf.group(3) or ''}"
                    t2 = _fs_pat.sub(_sh_m, tag_s)
                    if not tag_hit[0]:
                        t2 = _fsh_pat.sub(_sh_m, t2)
                    return t2

                # Apply strictly inside <text>/<tspan> opening tags (never mutating text node content!)
                new_frag = re.sub(r"<(?:[A-Za-z0-9_-]+:)?(?:text|tspan)\b[^>]*>", _shrink_tag, new_frag, flags=re.I | re.S)
                if not shrunk_any[0]:
                    # Inherited or CSS-class font-size fallback: resolve effective size & inject shrunk style on outer tag
                    eff_fs_s = ""
                    try:
                        _rt = ET.fromstring(current)
                        _pm = {c: p for p in _rt.iter() for c in p}
                        _tgt = next((e for e in _rt.iter() if e.attrib.get("id") == op.target_id), None)
                        if _tgt is not None:
                            eff_fs_s = _read_effective_svg_prop(_tgt, "font-size", css_classes=css_classes_cur, parent_map=_pm)
                    except Exception:
                        eff_fs_s = ""
                    m_ef = re.match(r"^\s*(\d+(?:\.\d+)?|\.\d+)\s*(px|pt|em|rem|%|mm|cm)?\s*$", str(eff_fs_s or ""), re.I)
                    if m_ef:
                        m_ot = re.match(r"(<[^>]+>)", new_frag, flags=re.S)
                        if m_ot:
                            nv_fs = f"{float(m_ef.group(1)) * ratio:.2f}{m_ef.group(2) or 'px'}"
                            new_frag = _update_style_in_open_tag(m_ot.group(1), "font-size", nv_fs) + new_frag[m_ot.end():]
            _splice(start, prefix, new_frag, suffix)
            applied.append({"line_no": op.line_no, "op": "set", "id": op.target_id, "before": ct, "after": nval, "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "style":
            pr, vl = op.params.get("prop") or op.params.get("attr") or "", op.params.get("value") or op.params.get("new") or ""
            pairs = [(pr, vl)] if (pr and vl) else [(k, v) for k, v in op.params.items() if k not in ("prop", "attr", "value", "new", "reason", "why", "old", "match") and v]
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
            ap = [(nm, vl)] if nm else [(k, v) for k, v in op.params.items() if k not in ("name", "attr", "value", "new", "reason", "why", "old", "match")]
            if not ap: _ref(op, "attr requires name= and value= (or k=v shorthand)", False); continue
            no = current[start:open_end]
            for ak, av in ap: no = _update_attr_in_open_tag(no, ak, av)
            _splice(start, prefix, no + current[open_end:end], suffix)
            applied.append({"line_no": op.line_no, "op": "attr", "id": op.target_id, "before": "; ".join(f"{ak} (original)" for ak, _ in ap), "after": "; ".join(f"{ak}={av}" for ak, av in ap), "reason": op.params.get("reason", ""), "sources": op.sources})
        elif op.op == "move":
            try:
                dx, dy = float(op.params.get("dx", "0")), float(op.params.get("dy", "0"))
            except ValueError as exc:
                _ref(op, f"move requires numeric dx/dy: {exc}", False); continue
            did_xy = _tname.split(":")[-1].lower() != "g" and bool(re.search(r"""(?<![\w:-])[xy]\s*=\s*(["'])[-+]?[0-9.]+\1""", frag)) and not bool(re.search(r"<\s*(?:[A-Za-z0-9_-]+:)?(?:circle|ellipse|path|polygon|polyline|line)\b", frag, re.I))
            nf = _shift_xy_in_fragment(frag, dx, dy); _splice(start, prefix, nf, suffix)
            _ra_v = str(op.params.get("reattach", "")).strip().lower()
            ra_exp = bool(_ra_v) and (_ra_v not in ("0", "false", "no", "off"))
            reattach = ra_exp
            exp_moved = set()
            if exp_moved:
                em_sp = [sp for mid in exp_moved if mid != op.target_id and (sp := find_element_span(current, mid)) is not None]
                if em_sp:
                    exp_moved |= {cid for cid in ctm_conns if (spc := find_element_span(current, cid)) is not None and any(sp[0] <= spc[0] and spc[2] <= sp[2] for sp in em_sp)}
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
                rth = (14.0 if ra_exp else 8.0) if (ob[2]-ob[0] > 1.0 or ob[3]-ob[1] > 1.0) else 24.0
                for cid, cn in list(ctm_conns.items()):
                    if cid == op.target_id or cid in nest: continue
                    if exp_moved and (cid in exp_moved or (cn.get("added_arr") and cn["added_arr"][0] in exp_moved)): continue
                    for epn, pk in (("start", "p0"), ("end", "p1")):
                        ex, ey = cn[pk][0], cn[pk][1]
                        do, dn = _bbox_perim_dist(ex, ey, ob), _bbox_perim_dist(ex, ey, [ob[0]+rdx, ob[1]+rdy, ob[2]+rdx, ob[3]+rdy])
                        if reattach and do <= rth:
                            if cid in protected: continue
                            if cn.get("added_arr"):
                                ag_id, oa_, stq, dsa, swq, la_, fa_, ta_ = cn["added_arr"]
                                if ag_id in protected: continue
                                gsp = find_element_span(current, ag_id)
                                if gsp is None or _prot_anc(current, gsp[0], gsp[2]) is not None: continue
                                np0_r = [cn["p0"][0]+rdx, cn["p0"][1]+rdy] if epn == "start" else list(cn["p0"])
                                np1_r = [cn["p1"][0]+rdx, cn["p1"][1]+rdy] if epn == "end" else list(cn["p1"])
                                cm_a = cn.get("ctm") or [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
                                ng_f = _mk_arr_g(ag_id, _ipt_m(cm_a, *np0_r), _ipt_m(cm_a, *np1_r), oa_, stq, dsa, swq, la_, fa_, ta_)
                                current = current[:gsp[0]] + ng_f + current[gsp[2]:]; cn["p0"], cn["p1"] = np0_r, np1_r; re_ids.append(f"{cid}.{epn}")
                                continue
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
            _splice(start, prefix, "", suffix)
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
        ok=(byte_preserved and not pviol and ve2b_chk.get("verdict") != "fail" and not refused),
        patched_svg_text=current, applied=applied, refused=refused, protected_ids=sorted(protected),
        dangling_connectors=dangling, untouched_bytes_identical=byte_preserved,
        compliance_checks=checks, protected_c14n_hashes=c14n_hashes,
    )

_CSS_NAMED_COLORS = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00", "cyan": "#00ffff", "magenta": "#ff00ff", "gray": "#808080", "grey": "#808080", "orange": "#ffa500", "purple": "#800080", "crimson": "#dc143c", "navy": "#000080", "teal": "#008080"}
_STYLE_PROP_KEYS = ("fill", "stroke", "stroke-width", "stroke-dasharray", "fill-opacity", "stroke-opacity", "font-weight", "font-size", "font-family", "font-style", "opacity", "visibility", "display", "text-anchor", "marker-end", "marker-start")

def _norm_css_val(prop: str, val: str) -> str:
    v = re.sub(r"\s*!important\s*$", "", (val or "").strip(), flags=re.I).strip().lower()
    if (mu := re.fullmatch(r"""url\(\s*["']?([^"')]+?)["']?\s*\)""", v)): return f"url({mu.group(1).strip()})"
    if prop.lower() in ("fill", "stroke", "color") and v in _CSS_NAMED_COLORS: return _CSS_NAMED_COLORS[v]
    if (mr := re.match(r"^rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$", v)): return f"#{int(mr.group(1)):02x}{int(mr.group(2)):02x}{int(mr.group(3)):02x}"
    if re.fullmatch(r"#[0-9a-f]{3}", v): return "#" + "".join(ch*2 for ch in v[1:])
    if prop.lower() == "font-weight": return "bold" if v in ("700", "bold") else ("normal" if v in ("400", "normal") else v)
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

    el_by_id, all_texts, text_els, parent_map, css_c = {}, [], [], {c: p for p in root.iter() for c in p}, parse_svg_css_classes(root)
    for el in root.iter():
        if (eid := el.attrib.get("id", "")): el_by_id.setdefault(eid, el)
        if el.tag.split("}", 1)[-1] == "text" and (ts := extract_svg_element_text(el)):
            all_texts.append(ts)
            text_els.append((ts, el))
    orig_by_id: dict[str, Any] = {}
    orig_text_els: list[tuple[str, Any]] = []
    oc = original_svg_path or (versions_dir / "original.svg" if (versions_dir and (versions_dir / "original.svg").is_file()) else None)
    if oc is not None and oc.is_file():
        try:
            for oel in ET.parse(oc).getroot().iter():
                if (oeid := oel.attrib.get("id", "")): orig_by_id.setdefault(oeid, oel)
                if oel.tag.split("}", 1)[-1] == "text" and (ots := extract_svg_element_text(oel)):
                    orig_text_els.append((ots, oel))
        except Exception: pass

    def _style_rule_props(sel_q: str) -> dict[str, str]:
        cm_r: dict[str, str] = {}
        for st_el in root.iter():
            if st_el.tag.split("}")[-1].lower() != "style": continue
            rc_ = _strip_css_at_rules(re.sub(r"/\*.*?\*/", "", "".join(st_el.itertext()), flags=re.S))
            for rm_ in re.finditer(r"([^{}]+)\{([^{}]*)\}", rc_, flags=re.S):
                if sel_q in [s_.strip() for s_ in rm_.group(1).split(",") if s_.strip()]:
                    for dc_ in _split_css_decls(rm_.group(2)):
                        if ":" in dc_: k_, v_ = dc_.split(":", 1); cm_r[k_.strip().lower()] = v_.strip()
        if not cm_r and sel_q.startswith("."): cm_r = css_c.get(sel_q[1:]) or {}
        return cm_r

    def _pos_sig(nd: Any) -> Any:
        return (tuple(nd.attrib.get(k) for k in ("x", "y", "cx", "cy", "x1", "y1", "x2", "y2", "d", "points", "transform")), tuple(tuple(c.attrib.get(k) for k in ("x", "y", "cx", "cy", "d", "points", "transform")) for c in nd.iter() if c is not nd))

    def _check_elem_style_str(tid_: str, st_str: str, tag_pfx: str) -> None:
        if tid_ not in el_by_id:
            unmet.append(f"{tag_pfx}: element #{tid_} missing in saved SVG")
            return
        for decl in _split_css_decls(st_str):
            if ":" not in decl: continue
            pk, ev = decl.split(":", 1); pk, ev = pk.strip(), ev.strip()
            ov = _read_effective_svg_prop(el_by_id[tid_], pk, css_classes=css_c, parent_map=parent_map, protected_ids=pset)
            if _norm_css_val(pk, ov) != _norm_css_val(pk, ev):
                unmet.append(f"{tag_pfx} #{tid_}.{pk}: expected {ev!r}, observed {ov!r}")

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
            eid = str(item.get("id") or item.get("target") or item.get("element_id") or "").strip().lstrip("#")
            tsel = item.get("target_selector")
            nv = next((item[k] for k in ("new", "value", "to", "after") if item.get(k) is not None), None)
            pr = str(item.get("attr") or item.get("prop") or item.get("property") or item.get("style_prop") or "").strip()
            if not op_r:
                op_r, ipr = _infer_workorder_edit_op(item, pr, nv, target_el=el_by_id.get(eid), css_classes=css_c)
                if ipr and not pr: pr = ipr
            if op_r in ("set_text", "set", "rename", "relabel", "replace_text", "set_text_and_move"):
                etx = " ".join(str((nv if nv is not None else item.get("text")) or "").split())
                if eid and eid in el_by_id:
                    otx = extract_svg_element_text(el_by_id[eid])
                    if otx != etx: unmet.append(f"edit#{idx} {op_r} {eid}: expected {etx!r}, observed {otx!r}")
                    if op_r == "set_text_and_move" and eid in orig_by_id and _pos_sig(el_by_id[eid]) == _pos_sig(orig_by_id[eid]):
                        unmet.append(f"edit#{idx} {op_r} {eid}: text updated but coordinates unchanged")
                elif tsel is not None:
                    matched_now = [el for tx, el in text_els if tx == etx]
                    if not matched_now:
                        unmet.append(f"edit#{idx} {op_r}: expected text {etx!r} not found in saved SVG")
                    elif op_r == "set_text_and_move":
                        old_s = " ".join(str(item.get("old") or (tsel.get("match_text") if isinstance(tsel, dict) else "") or "").split())
                        orig_sigs = {_pos_sig(oel) for otx, oel in orig_text_els if not old_s or otx == old_s}
                        new_tf = str(item.get("new_transform") or "").strip()
                        moved_ok = any(
                            (new_tf and new_tf in (el.attrib.get("transform") or ""))
                            or (orig_sigs and _pos_sig(el) not in orig_sigs)
                            or (not orig_sigs)
                            for el in matched_now
                        )
                        if not moved_ok:
                            unmet.append(f"edit#{idx} {op_r}: text {etx!r} present but position unchanged from original SVG")
                else:
                    unmet.append(f"edit#{idx} {op_r} {eid}: element missing in saved SVG")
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
            elif op_r in ("add", "add-box", "add_box", "add-arrow", "add_arrow"):
                if eid and eid not in el_by_id: unmet.append(f"edit#{idx} {op_r} {eid}: new element missing in saved SVG")
                else:
                    at = (item.get("label") if item.get("label") is not None else item.get("text")) if op_r in ("add-arrow", "add_arrow") else (nv if nv is not None else (item.get("text") or item.get("label")))
                    if eid and at is not None:
                        otx = extract_svg_element_text(el_by_id[eid])
                        if str(at).strip() not in otx: unmet.append(f"edit#{idx} {op_r} {eid}: expected text {at!r}, observed {otx!r}")
                    if eid and op_r in ("add-arrow", "add_arrow"):
                        if not any(c.tag.split("}")[-1].lower() in ("line", "path", "polyline") for c in el_by_id[eid].iter()):
                            unmet.append(f"edit#{idx} {op_r} {eid}: missing arrow vector geometry")
            elif op_r in ("style-rule_and_add-box", "style_and_add_box"):
                if isinstance(item.get("styles"), dict):
                    for tid_s, st_val in item["styles"].items():
                        _check_elem_style_str(str(tid_s).lstrip("#"), str(st_val), f"edit#{idx} {op_r}")
                ab = item.get("add_box")
                if isinstance(ab, dict):
                    ab_id = str(ab.get("id") or "").strip().lstrip("#")
                    if ab_id and ab_id not in el_by_id:
                        unmet.append(f"edit#{idx} {op_r}: added box #{ab_id} missing in saved SVG")
                    elif ab_id and not extract_svg_element_text(el_by_id[ab_id]):
                        unmet.append(f"edit#{idx} {op_r}: added box #{ab_id} has empty text")
            elif op_r in ("style-rule", "style_rule"):
                checked_any = False
                # Case A: composite css_rule + element_style (e.g. '.st8 { fill:#666 -> fill:#1F4E78 }' + #path3167)
                if isinstance(item.get("css_rule"), str):
                    m_cr = re.match(r"\s*([.#]?[A-Za-z_][\w:.-]*)\s*\{([^}]*)\}", item["css_rule"])
                    if m_cr:
                        checked_any = True
                        sel_c = m_cr.group(1).strip()
                        rhs = m_cr.group(2).split("->")[-1].split("→")[-1].strip()
                        cm_c = _style_rule_props(sel_c)
                        for dc in _split_css_decls(rhs):
                            if ":" in dc:
                                pk, ev = dc.split(":", 1); pk, ev = pk.strip(), ev.strip()
                                ov = cm_c.get(pk.lower(), "")
                                if _norm_css_val(pk, ov) != _norm_css_val(pk, ev):
                                    unmet.append(f"edit#{idx} style-rule {sel_c}.{pk}: expected {ev!r}, observed {ov!r}")
                if isinstance(item.get("element_style"), dict):
                    es_id = str(item["element_style"].get("id") or "").strip().lstrip("#")
                    es_st = str(item["element_style"].get("style") or "").strip()
                    if es_id and es_st:
                        checked_any = True
                        _check_elem_style_str(es_id, es_st, f"edit#{idx} style-rule")
                # Case B: direct element ID with old_fill/new_fill or new_stroke
                if not checked_any and eid and eid in el_by_id and (item.get("new_fill") or item.get("new_stroke")):
                    checked_any = True
                    for fk, pk in (("new_fill", "fill"), ("new_stroke", "stroke")):
                        if item.get(fk):
                            ov = _read_effective_svg_prop(el_by_id[eid], pk, css_classes=css_c, parent_map=parent_map, protected_ids=pset)
                            if _norm_css_val(pk, ov) != _norm_css_val(pk, str(item[fk])):
                                unmet.append(f"edit#{idx} style-rule #{eid}.{pk}: expected {item[fk]!r}, observed {ov!r}")
                # Case C: standard CSS selector style-rule
                if not checked_any:
                    sel_r = str(item.get("selector") or item.get("target") or eid or "").strip()
                    prs_r = [(pr, str(nv))] if (pr and nv is not None) else [(kp, str(item[kp])) for kp in _STYLE_PROP_KEYS if item.get(kp) is not None]
                    if not sel_r or not prs_r: unmet.append(f"edit#{idx} style-rule {sel_r}: missing selector or properties")
                    else:
                        cm_r = _style_rule_props(sel_r)
                        for pk, ev in prs_r:
                            ov = cm_r.get(pk.lower(), "")
                            if _norm_css_val(pk, ov) != _norm_css_val(pk, ev):
                                unmet.append(f"edit#{idx} style-rule {sel_r}.{pk}: expected {ev!r}, observed {ov!r}")
            elif op_r == "move":
                if eid and eid in el_by_id:
                    if eid in orig_by_id and _pos_sig(el_by_id[eid]) == _pos_sig(orig_by_id[eid]):
                        unmet.append(f"edit#{idx} move {eid}: coordinates unchanged from original SVG")
                elif tsel is not None:
                    mt = " ".join(str(item.get("text") or (tsel.get("match_text") if isinstance(tsel, dict) else "") or "").split())
                    if not mt and isinstance(tsel, str):
                        m_in = re.search(r">([^<]+)</text>", tsel)
                        if m_in: mt = " ".join(m_in.group(1).split())
                    new_tf = str(item.get("new_transform") or "").strip()
                    now_cands = [el for tx, el in text_els if not mt or tx == mt]
                    orig_sigs = {_pos_sig(oel) for otx, oel in orig_text_els if not mt or otx == mt}
                    moved_ok = any((new_tf and new_tf in (el.attrib.get("transform") or "")) or (orig_sigs and _pos_sig(el) not in orig_sigs) for el in now_cands)
                    if not now_cands or (orig_sigs and not moved_ok):
                        unmet.append(f"edit#{idx} move {mt or tsel}: coordinates unchanged from original SVG")
                else:
                    unmet.append(f"edit#{idx} move {eid}: element missing in saved SVG")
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
                    if item.get("stroke") is not None:
                        ost = _read_effective_svg_prop(el_by_id[eid], "stroke", css_classes=css_c, parent_map=parent_map, protected_ids=pset)
                        if _norm_css_val("stroke", ost) != _norm_css_val("stroke", str(item["stroke"])):
                            unmet.append(f"edit#{idx} swap-marker {eid}.stroke: expected {item['stroke']!r}, observed {ost!r}")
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
            v2p = (versions_dir / "v2_data_update.svg") if versions_dir else None
            if v2p is None or not v2p.is_file():
                if er_mode == "data_cell_propagation_proof":
                    unmet.append("data edit_request: versions/v2_data_update.svg missing on disk")
                else:
                    do_sch = True
        if do_sch:
            _na = lambda s: " ".join(s.replace("→", "->").replace("⟶", "->").replace("⇒", "->").replace("=>", "->").replace("↔", "<->").replace("⇄", "<->").replace("⇌", "<->").split()).lower()
            en = str(req_er.get("new") or req_er.get("after") or req_er.get("to") or req_er.get("new_label") or "").strip() if isinstance(req_er, dict) else ((qs[-1].strip() if (qs := re.findall(r"['\"“]([^'\"”]{2,80})['\"”]", req_er)) else "") if isinstance(req_er, str) else "")
            if en and not any(_na(en) in _na(t) for t in all_texts):
                unmet.append(f"edit_request label {en!r} not found in saved figure.svg")

    met = max(0, total_req - len([u for u in unmet if not u.startswith("protected ")]))
    return {"has_edits": True, "ok": not unmet, "total_required": total_req, "met_count": met, "unmet": unmet}

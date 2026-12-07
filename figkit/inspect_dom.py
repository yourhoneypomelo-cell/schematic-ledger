"""Unified Chromium DOM + XML geometry auditor (LY1-LY10, ports, printed-pt)."""
from __future__ import annotations

import math, re, xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

from .ledger import Ledger
from .svgin import (
    _DEFS_CONTAINERS, _extract_group_main_shape, _ltag, _parse_float, _parse_path_points,
    _parse_polyline_points, _parse_translate_xy, _point_to_rect_perimeter_dist,
    _resolve_el_style, _svg_u_to_pt, _tf_anc, extract_svg_element_text, parse_svg_css_classes,
)

_DOM_INSPECT_JS = r"""() => {
const s=document.querySelector('svg');if(!s)return{error:'no_svg'};
const c=s.getScreenCTM();if(!c)return{error:'no_ctm'};
const I=c.inverse(),P=s.createSVGPoint();
const S=e=>{const m=e.getScreenCTM();if(!m)return 1;const r=I.multiply(m);return Math.hypot(r.a,r.b)||1;};
const T=(x,y,m)=>{P.x=x;P.y=y;const p=P.matrixTransform(m||I);return[p.x,p.y];};
const B=e=>{const r=e.getBoundingClientRect();if(!r||(r.width<=0&&r.height<=0))return null;const a=T(r.left,r.top),b=T(r.right,r.bottom);return[Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])];};
const D=e=>!!e.closest('defs,marker,clipPath,mask,pattern,symbol,linearGradient,radialGradient,filter');
const H=e=>{const z=getComputedStyle(e);return z.display==='none'||z.visibility==='hidden'||+z.opacity<=.01;};
const V=s.viewBox&&s.viewBox.baseVal&&s.viewBox.baseVal.width>0?[s.viewBox.baseVal.x,s.viewBox.baseVal.y,s.viewBox.baseVal.width,s.viewBox.baseVal.height]:[0,0,s.getBoundingClientRect().width||100,s.getBoundingClientRect().height||100];
const ML=d=>{const t=(d||'').match(/[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?/g)||[],o=[];let i=0,k='',x=0,y=0,sx=0,sy=0,f=()=>+t[i++];while(i<t.length){if(/^[A-Za-z]$/.test(t[i])){k=t[i++];if(k==='Z'||k==='z'){o.push([sx,sy]);x=sx;y=sy;}continue;}if(k==='M'){x=f();y=f();sx=x;sy=y;o.push([x,y]);k='L';}else if(k==='m'){x+=f();y+=f();sx=x;sy=y;o.push([x,y]);k='l';}else if(k==='L'){x=f();y=f();o.push([x,y]);}else if(k==='l'){x+=f();y+=f();o.push([x,y]);}else if(k==='H'){x=f();o.push([x,y]);}else if(k==='h'){x+=f();o.push([x,y]);}else if(k==='V'){y=f();o.push([x,y]);}else if(k==='v'){y+=f();o.push([x,y]);}else break;}return o;};
const N=[],G=[],X=[],E=[];
for(const g of s.querySelectorAll('g[id^="node-"]')){if(D(g)||H(g))continue;const fb=B(g);let mb=null,ba=-1;for(const u of g.querySelectorAll('rect,ellipse,circle,polygon,path')){if(D(u)||H(u)||/^(?:accent|header)-/.test(u.id||''))continue;const b=B(u);if(b&&(b[2]-b[0])*(b[3]-b[1])>ba){ba=(b[2]-b[0])*(b[3]-b[1]);mb=b;}}if(mb||fb)N.push({id:g.id.slice(5),m:mb||fb,f:fb||mb});}
for(const g of s.querySelectorAll('g[id^="group-"]')){if(D(g)||H(g))continue;const b=B(g),h=g.querySelector(':scope>[id^="label-group-"],:scope>text')||g.querySelector(':scope>rect[id^="header-group-"]');if(b)G.push({id:g.id.slice(6),b,h:h&&!D(h)&&!H(h)?B(h):null});}
for(const t of s.querySelectorAll('text')){if(D(t)||H(t))continue;const w=(t.textContent||'').replace(/\s+/g,' ').trim(),b=w?B(t):null;if(!b)continue;const z=getComputedStyle(t),fs0=parseFloat(z.fontSize||t.getAttribute('font-size')||'8')||8,fs=fs0*S(t),tl=+t.getAttribute('textLength')||0,nt=t.getComputedTextLength?t.getComputedTextLength():0,cj=(w.match(/[\u4e00-\u9fff]/g)||[]).length,nl=Math.max(1,t.querySelectorAll('tspan[x],tspan[y]').length),est=Math.max(1,((cj*.95+(w.length-cj)*.52)*fs0)/nl),tf=(t.getAttribute('transform')||'')+(t.parentElement?(t.parentElement.getAttribute('transform')||''):''),pn=t.closest('g[id^="node-"]'),pr=t.closest('g[id^="rel-"]'),id=t.id||'',cl=t.getAttribute('class')||'';X.push({id,t:w.slice(0,50),b,u:fs,n:pn?pn.id.slice(5):'',r:pr?pr.id.slice(4):'',k:/^(?:xtick|ytick|tick)-/.test(id)||/\btick\b/i.test(cl),a:/rotate\(/i.test(tf),l:tl>0?Math.min(1,tl/Math.max(nt,est)):1});}
for(const g of s.querySelectorAll('g[id^="rel-"]')){if(E.length>=160||D(g)||H(g))continue;const el=g.querySelector('polyline,path')||g.querySelector('line');if(!el||D(el))continue;const tg=el.tagName.toLowerCase(),gm=el.getScreenCTM()?I.multiply(el.getScreenCTM()):null;let p=[],cv=false;if(tg==='polyline'&&el.points){for(let j=0;j<el.points.numberOfItems;j++){const q=el.points.getItem(j);p.push(gm?T(q.x,q.y,gm):[q.x,q.y]);}}else if(tg==='line'){p=[gm?T(+el.getAttribute('x1')||0,+el.getAttribute('y1')||0,gm):[+el.getAttribute('x1')||0,+el.getAttribute('y1')||0],gm?T(+el.getAttribute('x2')||0,+el.getAttribute('y2')||0,gm):[+el.getAttribute('x2')||0,+el.getAttribute('y2')||0]];}else{const d=el.getAttribute('d')||'';cv=/[QqCcSsTtAa]/.test(d);if(cv&&el.getTotalLength){const L=el.getTotalLength(),n=Math.min(64,Math.max(12,Math.ceil(L/15)));for(let j=0;j<=n;j++){const q=el.getPointAtLength(L*j/n);p.push(gm?T(q.x,q.y,gm):[q.x,q.y]);}}else for(const[x,y]of ML(d))p.push(gm?T(x,y,gm):[x,y]);}const tps=[],ht=[];for(const pl of g.querySelectorAll('polygon')){if(pl.points&&pl.points.numberOfItems){const pm=pl.getScreenCTM()?I.multiply(pl.getScreenCTM()):null,q=pl.points.getItem(0);tps.push(pm?T(q.x,q.y,pm):[q.x,q.y]);}}for(const ln of g.querySelectorAll('line')){if(ln===el||D(ln))continue;const lm=ln.getScreenCTM()?I.multiply(ln.getScreenCTM()):null,mx=((+ln.getAttribute('x1')||0)+(+ln.getAttribute('x2')||0))/2,my=((+ln.getAttribute('y1')||0)+(+ln.getAttribute('y2')||0))/2;ht.push(lm?T(mx,my,lm):[mx,my]);}for(const cc of g.querySelectorAll('circle')){if(D(cc))continue;const cm=cc.getScreenCTM()?I.multiply(cc.getScreenCTM()):null,cx=+cc.getAttribute('cx')||0,cy=+cc.getAttribute('cy')||0;ht.push(cm?T(cx,cy,cm):[cx,cy]);}E.push({id:g.id.slice(4),o:g.getAttribute('data-op')||'',s:g.getAttribute('data-from')||g.getAttribute('data-src')||'',d:g.getAttribute('data-to')||g.getAttribute('data-dst')||'',c:cv,p,tps,ht});}
let mS=null;for(const e of s.querySelectorAll('path,line,polyline,polygon,rect,circle,ellipse')){if(D(e)||H(e)||/^(?:canvas-bg$|fill-group-|header-group-|accent-|legend-swatch-|labelbg-|box-legend-)/.test(e.id||''))continue;const z=getComputedStyle(e),sw=parseFloat(z.strokeWidth||'0');if(z.stroke&&z.stroke!=='none'&&sw>0){const u=sw*S(e);if(mS===null||u<mS)mS=u;}}
return{vb:V,N,G,X,E,ms:mS};}"""


def _simp(pts: list[tuple[float, float]], eps: float = 0.25) -> list[tuple[float, float]]:
    d = []
    for p in pts:
        if not d or math.hypot(p[0] - d[-1][0], p[1] - d[-1][1]) > 1e-3: d.append((float(p[0]), float(p[1])))
    if len(d) <= 2: return d
    o = [d[0]]
    for i in range(1, len(d) - 1):
        ax, ay, bx, by, cx, cy = o[-1][0], o[-1][1], d[i][0], d[i][1], d[i + 1][0], d[i + 1][1]
        L = math.hypot(cx - ax, cy - ay)
        if L > 1e-6 and abs((cx - ax) * (by - ay) - (cy - ay) * (bx - ax)) / L > eps: o.append((bx, by))
    return o + [d[-1]]


def _ov(a: list[float], b: list[float]) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return 0.0 if x2 <= x1 or y2 <= y1 else ((x2 - x1) * (y2 - y1)) / max(1e-6, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))


def _hit(p0: tuple[float, float], p1: tuple[float, float], b: list[float], pad: float = 0.0) -> bool:
    x1, y1, x2, y2 = b[0] + pad, b[1] + pad, b[2] - pad, b[3] - pad
    if x2 <= x1 or y2 <= y1: return False
    dx, dy, t0, t1 = p1[0] - p0[0], p1[1] - p0[1], 0.0, 1.0
    for p, q in ((-dx, p0[0] - x1), (dx, x2 - p0[0]), (-dy, p0[1] - y1), (dy, y2 - p0[1])):
        if abs(p) < 1e-9:
            if q < 0: return False
        else:
            r = q / p
            if p < 0:
                if r > t1: return False
                t0 = max(t0, r)
            else:
                if r < t0: return False
                t1 = min(t1, r)
    return t0 <= t1


def _cross(a0: tuple[float, float], a1: tuple[float, float], b0: tuple[float, float], b1: tuple[float, float]) -> bool:
    z = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (z(a0, a1, b0) * z(a0, a1, b1) < -1e-6) and (z(b0, b1, a0) * z(b0, b1, a1) < -1e-6)


def _xml_fallback(svg_path: Path) -> dict[str, Any]:
    root = ET.parse(svg_path).getroot()
    css, pm = parse_svg_css_classes(root), {c: p for p in root.iter() for c in p}
    def _anc(e: ET.Element, pf: str) -> str:
        while (e := pm.get(e)) is not None:
            if _ltag(e.tag) == "g" and e.attrib.get("id", "").startswith(pf): return e.attrib["id"][len(pf):]
        return ""
    def _in_d(e: ET.Element) -> bool:
        while (e := pm.get(e)) is not None:
            if _ltag(e.tag) in _DEFS_CONTAINERS: return True
        return False
    _tf = lambda e: _tf_anc(e, pm)
    vbn = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", root.attrib.get("viewBox", ""))]
    vb = vbn if len(vbn) == 4 and vbn[2] > 0 else [0.0, 0.0, max(100.0, _parse_float(root.attrib.get("width"), 500.0)), max(100.0, _parse_float(root.attrib.get("height"), 400.0))]
    N, G, X, E, ms = [], [], [], [], None
    for el in root.iter():
        if _in_d(el): continue
        tg, eid = _ltag(el.tag), el.attrib.get("id", "")
        if tg == "g" and eid.startswith(("node-", "group-")):
            ox, oy = _tf(pm.get(el)); sh = _extract_group_main_shape(el, ox, oy)
            if sh:
                x, y, w, h = sh["bbox"]; b = [x, y, x + w, y + h]
                if eid.startswith("node-"): N.append({"id": eid[5:], "m": b, "f": b})
                else:
                    hb, (gox, goy) = None, _tf(el)
                    ht = next((c for c in list(el) if _ltag(c.tag) == "text" and c.attrib.get("id", "").startswith("label-group-")), None)
                    if ht is None: ht = next((c for c in list(el) if _ltag(c.tag) == "text"), None)
                    if ht is not None:
                        sh_h, (hox, hoy) = _resolve_el_style(ht, css), _tf(ht); tf = _parse_float(sh_h.get("font-size"), 7.0)
                        hx, hy = _parse_float(ht.attrib.get("x")) + hox, _parse_float(ht.attrib.get("y")) + hoy
                        tw = max(12.0, len(extract_svg_element_text(ht)) * tf * 0.54)
                        ha = (ht.attrib.get("text-anchor") or sh_h.get("text-anchor") or "start").lower()
                        hx1 = hx - tw * 0.5 if ha == "middle" else (hx - tw if ha == "end" else hx)
                        hb = [hx1, hy - tf, hx1 + tw, hy + tf * 0.25]
                    else:
                        hr = next((c for c in list(el) if _ltag(c.tag) == "rect" and c.attrib.get("id", "").startswith("header-group-")), None)
                        if hr is not None:
                            hox, hoy = _tf(hr); hx, hy = _parse_float(hr.attrib.get("x")) + hox, _parse_float(hr.attrib.get("y")) + hoy
                            hb = [hx, hy, hx + _parse_float(hr.attrib.get("width")), hy + _parse_float(hr.attrib.get("height"))]
                    G.append({"id": eid[6:], "b": b, "h": hb})
        elif tg == "text":
            txt = extract_svg_element_text(el)
            if not txt: continue
            st = _resolve_el_style(el, css); fs, (ox, oy) = _parse_float(st.get("font-size"), 8.0), _tf(el)
            x, y = _parse_float(el.attrib.get("x")) + ox, _parse_float(el.attrib.get("y")) + oy
            if x == ox and y == oy:
                ts = next((c for c in list(el) if _ltag(c.tag) == "tspan"), None)
                if ts is not None: x, y = _parse_float(ts.attrib.get("x")) + ox, _parse_float(ts.attrib.get("y")) + oy
            nl = max(1, sum(1 for c in list(el) if _ltag(c.tag) == "tspan" and ("x" in c.attrib or "y" in c.attrib)))
            nw, tl = max(fs * 0.6, max(1, len(txt) / nl) * fs * 0.54), _parse_float(el.attrib.get("textLength"), 0.0)
            ew, anc = tl or nw, (el.attrib.get("text-anchor") or st.get("text-anchor") or "start").lower()
            bx1 = x - ew * 0.5 if anc == "middle" else (x - ew if anc == "end" else x)
            tfa = el.attrib.get("transform", "") + (pm[el].attrib.get("transform", "") if el in pm else "")
            tfl = tfa.lower(); rot, lh = "rotate(" in tfl, (nl - 1) * fs * 1.18 + fs * 1.1
            if rot:
                up = bool(re.search(r"rotate\(\s*-", tfl))
                ry1 = (y - ew if up else y) if anc == "start" else ((y if up else y - ew) if anc == "end" else y - ew * 0.5)
                tb = [x - lh * 0.5, ry1, x + lh * 0.5, ry1 + ew]
            else: tb = [bx1, y - fs * 0.85, bx1 + ew, y + (nl - 1) * fs * 1.18 + fs * 0.25]
            X.append({"id": eid, "t": txt[:50], "b": tb, "u": fs, "n": _anc(el, "node-"), "r": _anc(el, "rel-"), "k": eid.startswith(("xtick-", "ytick-", "tick-")) or "tick" in el.attrib.get("class", "").lower(), "a": rot, "l": (tl / nw) if tl > 0 else 1.0})
        elif tg == "g" and eid.startswith("rel-") and len(E) < 160:
            ox, oy = _tf(el)
            gm = next((c for c in list(el) if _ltag(c.tag) in ("polyline", "path")), None)
            if gm is None: gm = next((c for c in list(el) if _ltag(c.tag) == "line"), None)
            if gm is not None:
                gx, gy = _parse_translate_xy(gm.attrib.get("transform", "")); dx, dy, gt, cv, pts = ox + gx, oy + gy, _ltag(gm.tag), False, []
                if gt == "polyline": pts = [[x + dx, y + dy] for x, y in _parse_polyline_points(gm.attrib.get("points", ""))]
                elif gt == "line": pts = [[_parse_float(gm.attrib.get("x1")) + dx, _parse_float(gm.attrib.get("y1")) + dy], [_parse_float(gm.attrib.get("x2")) + dx, _parse_float(gm.attrib.get("y2")) + dy]]
                else: d = gm.attrib.get("d", ""); cv, pts = bool(re.search(r"[QqCcSsTtAa]", d)), [[x + dx, y + dy] for x, y in _parse_path_points(d)]
                tps, ht = [], []
                for pl in list(el):
                    ptg = _ltag(pl.tag)
                    if ptg == "polygon":
                        pc = _parse_polyline_points(pl.attrib.get("points", ""))
                        if pc: px, py = _parse_translate_xy(pl.attrib.get("transform", "")); tps.append([pc[0][0] + ox + px, pc[0][1] + oy + py])
                    elif ptg == "line" and pl is not gm:
                        px, py = _parse_translate_xy(pl.attrib.get("transform", ""))
                        ht.append([(_parse_float(pl.attrib.get("x1")) + _parse_float(pl.attrib.get("x2"))) * 0.5 + ox + px, (_parse_float(pl.attrib.get("y1")) + _parse_float(pl.attrib.get("y2"))) * 0.5 + oy + py])
                    elif ptg == "circle":
                        px, py = _parse_translate_xy(pl.attrib.get("transform", ""))
                        ht.append([_parse_float(pl.attrib.get("cx")) + ox + px, _parse_float(pl.attrib.get("cy")) + oy + py])
                E.append({"id": eid[4:], "o": el.attrib.get("data-op", ""), "s": el.attrib.get("data-from") or el.attrib.get("data-src", ""), "d": el.attrib.get("data-to") or el.attrib.get("data-dst", ""), "c": cv, "p": pts, "tps": tps, "ht": ht})
        if tg in ("path", "line", "polyline", "polygon", "rect", "circle", "ellipse") and eid != "canvas-bg" and not eid.startswith(("fill-group-", "header-group-", "accent-", "legend-swatch-", "labelbg-", "box-legend-")):
            st = _resolve_el_style(el, css); sc = (st.get("stroke") or "").strip().lower()
            if sc and sc != "none":
                sw = _parse_float(st.get("stroke-width"), 1.0)
                if sw > 0 and (ms is None or sw < ms): ms = sw
    return {"vb": vb, "N": N, "G": G, "X": X, "E": E, "ms": ms}


def _summarize(raw: dict[str, Any], *, svg_path: Path, ledger: Optional[Ledger], target_width_mm: Optional[float], backend: str) -> dict[str, Any]:
    k, vb = _svg_u_to_pt(ET.parse(svg_path).getroot(), target_width_mm), raw.get("vb") or [0.0, 0.0, 500.0, 400.0]
    vx1, vy1, vx2, vy2 = vb[0], vb[1], vb[0] + vb[2], vb[1] + vb[3]
    N, G, X, E = raw.get("N") or [], raw.get("G") or [], raw.get("X") or [], raw.get("E") or []
    nm, gm = {n["id"]: n for n in N}, {g["id"]: g for g in G}
    ly1, ly2, ly3, ly5, ly9, ly10 = [], [], [], [], [], []
    for i, a in enumerate(X):
        if a["a"] or a["k"] or a["id"].startswith("legend-swatch-"): continue
        for b in X[i + 1:]:
            if not (b["a"] or b["k"] or b["id"].startswith("legend-swatch-") or (a["n"] and a["n"] == b["n"])) and _ov(a["b"], b["b"]) >= 0.22:
                ly1.append(f"text:{a['id'] or a['t'][:12]}~{b['id'] or b['t'][:12]}")
    for i, a in enumerate(N):
        for b in N[i + 1:]:
            if _ov(a["m"], b["m"]) >= 0.08: ly1.append(f"node:{a['id']}~{b['id']}")
    for i, a in enumerate(G):
        for b in G[i + 1:]:
            ga, gb = a["b"], b["b"]
            if not ((gb[0] >= ga[0] - 2 and gb[1] >= ga[1] - 2 and gb[2] <= ga[2] + 2 and gb[3] <= ga[3] + 2) or (ga[0] >= gb[0] - 2 and ga[1] >= gb[1] - 2 and ga[2] <= gb[2] + 2 and ga[3] <= gb[3] + 2)) and _ov(ga, gb) >= 0.08:
                ly1.append(f"group:{a['id']}~{b['id']}")
    for t in X:
        if t["r"]:
            for n in N:
                if _ov(t["b"], n["m"]) >= 0.18: ly1.append(f"elbl:{t['r']}~{n['id']}")
        if float(t["l"]) < 0.34: ly2.append(f"squish:{t['id'] or t['t'][:12]}({t['l']:.2f})")
        if t["n"] in nm:
            nb, tb = nm[t["n"]]["m"], t["b"]; cx, cy = 0.5 * (tb[0] + tb[2]), 0.5 * (tb[1] + tb[3])
            if nb[0] <= cx <= nb[2] and nb[1] <= cy <= nb[3]:
                ov = max(0.0, nb[0] - tb[0], tb[2] - nb[2], nb[1] - tb[1], tb[3] - nb[3]) * k
                if ov > 4.5: ly2.append(f"overflow:{t['n']}({ov:.1f}pt)")
    segs_all, pg, p3, p9 = [], {}, 2.5 / max(1e-6, k), 1.0 / max(1e-6, k)
    em = {e.id: (e.src, e.dst) for e in ledger.edges} if ledger is not None else {}
    dbox = lambda p, b: _point_to_rect_perimeter_dist(p[0], p[1], b[0], b[1], b[2] - b[0], b[3] - b[1]) * k
    for e in E:
        rp = [(float(p[0]), float(p[1])) for p in (e.get("p") or []) if len(p) >= 2]
        pts = rp if e.get("c") else _simp(rp)
        if len(pts) < 2: continue
        segs = list(zip(pts[:-1], pts[1:])); segs_all.append(segs)
        fb_sd = em.get(e["id"], ("", ""))
        si, di = e.get("s") or fb_sd[0], e.get("d") or fb_sd[1]
        tps = [(float(q[0]), float(q[1])) for q in (e.get("tps") or ([e["tp"]] if e.get("tp") else [])) if len(q) >= 2]
        hts = tps + [(float(q[0]), float(q[1])) for q in (e.get("ht") or []) if len(q) >= 2]
        _nt = lambda p0, pool=hts: (lambda t: t if math.hypot(t[0] - p0[0], t[1] - p0[1]) * k <= 9.0 else p0)(min(pool, key=lambda q: math.hypot(q[0] - p0[0], q[1] - p0[1]))) if pool else p0
        for n in N:
            if n["id"] not in (si, di) and any(_hit(a, b, n["m"], p3) for a, b in segs): ly3.append(f"{e['id']}->{n['id']}")
        for g in G:
            if g.get("h") and any(_hit(a, b, g["h"], p9) for a, b in segs): ly9.append(f"{e['id']}~hdr:{g['id']}")
        sb, db = (nm[si]["m"] if si in nm else (gm[si]["b"] if si in gm else None)), (nm[di]["m"] if di in nm else (gm[di]["b"] if di in gm else None))
        if not e.get("c") and len(pts) >= 3:
            ep = _nt(pts[-1]); le = math.hypot(ep[0] - pts[-2][0], ep[1] - pts[-2][1]) * k
            if e["o"] == "-|" and db is not None and not tps: le += min(1.8 * k, dbox(ep, db))
            if le + 0.05 < 11.5: ly10.append(f"{e['id']}(end={le:.1f}pt)")
            if e["o"] == "<->":
                sp = _nt(pts[0]); ls = math.hypot(pts[1][0] - sp[0], pts[1][1] - sp[1]) * k
                if ls + 0.05 < 11.5: ly10.append(f"{e['id']}(start={ls:.1f}pt)")
        if sb or db:
            ds, dd, rev = (dbox(pts[0], sb) if sb else None), (dbox(pts[-1], db) if db else None), False
            if len(tps) == 1 and sb and db:
                td, ts = dbox(tps[0], db), dbox(tps[0], sb)
                if td > 6.5 and ts < td: rev = True
                elif td <= 4.0 and (dd is None or dd <= 8.0): dd = td
            elif hts and sb and db:
                st, et = _nt(pts[0]), _nt(pts[-1])
                if dbox(st, sb) <= 4.0 and (ds is None or ds <= 8.0): ds = dbox(st, sb)
                if dbox(et, db) <= 4.0 and (dd is None or dd <= 8.0): dd = dbox(et, db)
            pg[e["id"]] = {"src": si, "dst": di, "d_src_pt": round(ds, 2) if ds is not None else None, "d_dst_pt": round(dd, 2) if dd is not None else None, "reversed_marker": rev}
    cx = sum(1 for i in range(len(segs_all)) for j in range(i + 1, len(segs_all)) for a0, a1 in segs_all[i] for b0, b1 in segs_all[j] if _cross(a0, a1, b0, b1))
    for lb, b in [(f"node:{n['id']}", n["f"]) for n in N] + [(f"group:{g['id']}", g["b"]) for g in G] + [(f"text:{t['id'] or t['t'][:10]}", t["b"]) for t in X if not t["k"]]:
        cl = max(0.0, vx1 - b[0], b[2] - vx2, vy1 - b[1], b[3] - vy2) * k
        if cl > 3.5: ly5.append(f"{lb}({cl:.1f}pt)")
    ly8 = []
    if ledger is not None and ledger.figure.kind in ("mechanism", "workflow") and len(ledger.edges) >= 2:
        tc, lgm = {e.src for e in ledger.edges} | {e.dst for e in ledger.edges}, {g.id: g for g in ledger.groups}
        for n in ledger.nodes:
            if n.ntype in ("note", "annotation", "metric"): continue
            anc, cg = set(), n.group
            while cg and cg not in anc: anc.add(cg); cg = lgm[cg].parent if cg in lgm else ""
            if n.id not in tc and not (anc & tc): ly8.append(n.id)
    fp, ms = [float(t["u"]) * k for t in X if float(t["u"]) > 0], raw.get("ms")
    return {"backend": backend, "u_to_pt": round(k, 5), "viewBox": vb, "counts": {"nodes": len(N), "groups": len(G), "texts": len(X), "edges": len(E)}, "ly1_items": ly1, "ly2_items": ly2, "ly3_items": ly3, "ly4_crossings": cx, "ly5_items": ly5, "min_font_pt": round(min(fp), 2) if fp else 8.0, "min_stroke_pt": round(float(ms) * k, 3) if ms is not None else 0.75, "ly8_orphans": ly8, "ly9_items": ly9, "ly10_items": ly10, "port_gaps": pg}


def audit_svg_dom(svg_path: Path, *, ledger: Optional[Ledger] = None, target_width_mm: Optional[float] = None, dom_raw: Optional[dict[str, Any]] = None, use_chromium: bool = True) -> dict[str, Any]:
    raw, be = (dom_raw, "chromium") if (isinstance(dom_raw, dict) and "vb" in dom_raw) else (None, "xml_fallback")
    if raw is None and use_chromium:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
            from .export import CHROMIUM_LAUNCH_ARGS, _build_svg_html_wrapper, _svg_dimensions_mm
            nw, nh = _svg_dimensions_mm(svg_path, None)
            wm = float(target_width_mm) if (target_width_mm and target_width_mm > 10.0) else nw
            html, vw, vh, _, _, _ = _build_svg_html_wrapper(svg_path, wm, round(wm * (nh / max(1e-6, nw)), 2), 150)
            with sync_playwright() as p:
                br = p.chromium.launch(args=list(CHROMIUM_LAUNCH_ARGS), timeout=20000)
                try:
                    pg = br.new_page(viewport={"width": vw, "height": vh})
                    pg.route("**/*", lambda r: r.abort() if r.request.url.startswith(("http://", "https://")) else r.continue_())
                    pg.set_content(html, wait_until="load", timeout=20000)
                    ev = pg.evaluate(_DOM_INSPECT_JS)
                    if isinstance(ev, dict) and "vb" in ev: raw, be = ev, "chromium"
                finally: br.close()
        except Exception: raw = None
    if raw is None: raw, be = _xml_fallback(svg_path), "xml_fallback"
    return _summarize(raw, svg_path=svg_path, ledger=ledger, target_width_mm=target_width_mm, backend=be)


def build_dom_layout_checks(dom: dict[str, Any], *, ledger: Optional[Ledger] = None, target_min_font_pt: float = 5.0, target_min_stroke_pt: float = 0.5, target_source: str = "default", differential_base: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    b, m = differential_base or {}, f"dom_geometry_{dom.get('backend', 'xml_fallback')}"
    nk = lambda s: re.sub(r"=[^)]+(?=\)$)", "", re.sub(r"\([0-9.]+(?:pt)?\)$", "", str(s))).strip()
    df = lambda k: [x for x in (dom.get(k) or []) if nk(x) not in {nk(y) for y in (b.get(k) or [])}] if b else (dom.get(k) or [])
    l1, l2, l3, l5, l8, l9, l10 = df("ly1_items"), df("ly2_items"), df("ly3_items"), df("ly5_items"), dom.get("ly8_orphans") or [], df("ly9_items"), df("ly10_items")
    cx, mf, ms = int(dom.get("ly4_crossings", 0)), float(dom.get("min_font_pt", 8.0)), float(dom.get("min_stroke_pt", 0.75))
    ef = min(target_min_font_pt, float(b["min_font_pt"]) - 0.1) if "min_font_pt" in b else target_min_font_pt
    es = min(target_min_stroke_pt, float(b["min_stroke_pt"]) - 0.05) if "min_stroke_pt" in b else target_min_stroke_pt
    fmt = lambda v: "0" if not v else f"{len(v)}: {', '.join(v[:4])}"
    rows = [("LY1", "zero overlaps", "0", fmt(l1), "pass" if not l1 else "fail"), ("LY2", "no text overflow/squish", "0", fmt(l2), "pass" if not l2 else "fail"), ("LY3", "no foreign-node hits", "0", fmt(l3), "pass" if not l3 else "fail"), ("LY4", "minimal crossings", "<=2", f"crossings={cx}", "pass" if cx <= 2 else "warn"), ("LY5", "within viewBox", "0", fmt(l5), "pass" if not l5 else "fail"), ("LY6", f"min font >={ef:.1f}pt", f">={ef:.1f}pt", f"{mf:.2f}pt", "pass" if mf + 0.05 >= ef else "fail"), ("LY7", f"min stroke >={es:.2f}pt", f">={es:.2f}pt", f"{ms:.3f}pt", "pass" if ms + 0.01 >= es else "fail"), ("LY8", "zero orphan nodes", "0", "0" if not l8 else f"orphans={l8[:5]}", "pass" if not l8 else "fail"), ("LY9", "no group header hits", "0", fmt(l9), "pass" if not l9 else "fail"), ("LY10", "lead-in >=11.5pt", "0", fmt(l10), "pass" if not l10 else "fail")]
    return [{"id": c, "target": t, "target_source": target_source, "method": m, "expected": e, "observed": o, "verdict": v} for c, t, e, o, v in rows]


def format_inspect_stdout(dom: dict[str, Any], checks: list[dict[str, Any]]) -> str:
    c, fs, ws = dom.get("counts") or {}, [x for x in checks if x.get("verdict") == "fail"], [x for x in checks if x.get("verdict") == "warn"]
    out = [f"INSPECT backend={dom.get('backend')} u_to_pt={dom.get('u_to_pt')} nodes={c.get('nodes', 0)} groups={c.get('groups', 0)} edges={c.get('edges', 0)} texts={c.get('texts', 0)}", f"Geometry: min_font={dom.get('min_font_pt')}pt min_stroke={dom.get('min_stroke_pt')}pt crossings={dom.get('ly4_crossings', 0)}", f"Checks: pass={sum(1 for x in checks if x.get('verdict') == 'pass')} warn={len(ws)} fail={len(fs)}"]
    out.extend(f"  [{x['id']} FAIL] {x['observed'][:140]}" for x in fs[:10])
    out.extend(f"  [{x['id']} WARN] {x['observed'][:140]}" for x in ws[:4])
    bp = [f"{r}(src={g['d_src_pt']},dst={g['d_dst_pt']})" for r, g in (dom.get("port_gaps") or {}).items() if (g.get("d_src_pt") or 0) > 7.5 or (g.get("d_dst_pt") or 0) > 7.5 or g.get("reversed_marker")]
    if bp: out.append(f"PortGaps ({len(bp)}): {', '.join(bp[:5])}")
    return "\n".join(out[:26])

"""Single-pass Chromium getScreenCTM() + XML-CTM fallback DOM, port & marker auditor (VE6)."""
from __future__ import annotations
import math, re, xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional
from .svgin import (
    _DEFS_CONTAINERS, _ltag, _parse_float, _parse_path_points, _parse_polyline_points,
    _point_to_rect_perimeter_dist, _point_to_shape_perimeter_dist, _resolve_el_style,
    extract_svg_element_text, parse_svg_css_classes,
)

_SUP = re.compile(r"^(?:[+-−–]?\d{1,2}|[+*δ−-])$")
_EXW = re.compile(r"^(?:canvas-bg$|fill-group-|header-group-|accent-|legend-swatch-|legend-badge-|rule-legend-|labelbg-|box-legend-|grid-|hatch-|tick-minor-|mtick-|fit-bg-|hline-bg-|vline-bg-|sig-|ptm-bg-|motif-)")
_TKA = re.compile(r"^(?:xtick_|ytick_|xtick-|ytick-|tick-|matplotlib\.axis)", re.I)
_TFR = re.compile(r"(matrix|translate|scale|rotate)\s*\(([^)]*)\)", re.I)
_NMR = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")

DOM_AUDIT_JS = r"""()=>{
const s=document.querySelector('svg'),c=s&&s.getScreenCTM();if(!c)return{error:'no_ctm'};
const I=c.inverse(),P=s.createSVGPoint(),A=(e,k)=>e.getAttribute(k)||'',G=e=>getComputedStyle(e),Q=q=>s.querySelectorAll(q),L=e=>e.tagName.toLowerCase();
const M=e=>{const m=e.getScreenCTM();if(!m)return[1,0,0,1,0,0];const r=I.multiply(m);return[r.a,r.b,r.c,r.d,r.e,r.f];};
const S=e=>{const r=M(e);return Math.hypot(r[0],r[1])||1;};
const T=(x,y,m)=>{P.x=x;P.y=y;const p=P.matrixTransform(m||I);return[p.x,p.y];};
const B=e=>{const r=e.getBoundingClientRect();if(!r||(r.width<=0&&r.height<=0))return null;const a=T(r.left,r.top),b=T(r.right,r.bottom);return[Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])];};
const D=e=>!!e.closest('defs,marker,clipPath,mask,pattern,symbol,linearGradient,radialGradient,filter');
const H=e=>{for(let q=e;q&&q!==s;q=q.parentElement){const z=G(q);if(z.display==='none'||z.visibility==='hidden'||+z.opacity<=.01)return true;}return false;};
const vb=s.viewBox&&s.viewBox.baseVal,V=vb&&vb.width>0?[vb.x,vb.y,vb.width,vb.height]:[0,0,s.getBoundingClientRect().width||100,s.getBoundingClientRect().height||100];
const MK=new Set([...Q('marker[id]')].map(m=>m.id)),UM=v=>{const m=/url\(\s*["']?#([^"')]+)["']?\s*\)/i.exec(v||'');return m?[m[1],MK.has(m[1])]:['',true];};
const EP=e=>{const tg=L(e),gm=e.getScreenCTM()?I.multiply(e.getScreenCTM()):null;if(tg==='line')return[T(parseFloat(A(e,'x1'))||0,parseFloat(A(e,'y1'))||0,gm),T(parseFloat(A(e,'x2'))||0,parseFloat(A(e,'y2'))||0,gm)];if(tg==='polyline'&&e.points&&e.points.numberOfItems>=2){const a=e.points.getItem(0),b=e.points.getItem(e.points.numberOfItems-1);return[T(a.x,a.y,gm),T(b.x,b.y,gm)];}if(e.getTotalLength){const l=e.getTotalLength();if(l>0){const a=e.getPointAtLength(0),b=e.getPointAtLength(l);return[T(a.x,a.y,gm),T(b.x,b.y,gm)];}}return null;};
const N=[],GR=[],X=[],E=[],C=[],SH=[];
const BOOL=v=>/^(?:1|true|yes)$/i.test((v||'').trim()),SID=(g,p,a)=>{const id=g.id||'',dv=A(g,a).trim();return id.startsWith(p)?id.slice(p.length):((dv&&!BOOL(dv))?dv:(id||dv));};
for(const g of Q('g[id^="node-"],g[data-node]')){if(D(g)||H(g))continue;const nid=SID(g,'node-','data-node');if(!nid||N.some(x=>x.id===nid))continue;const fb=B(g);let mb=null,ba=-1;for(const u of g.querySelectorAll('rect,ellipse,circle,polygon,path')){if(D(u)||H(u)||/^(?:accent|header|ptm)-/.test(u.id||''))continue;const b=B(u);if(b&&(b[2]-b[0])*(b[3]-b[1])>ba){ba=(b[2]-b[0])*(b[3]-b[1]);mb=b;}}if(mb||fb)N.push({id:nid,m:mb||fb,f:fb||mb});}
for(const g of Q('g[id^="group-"],g[data-group]'))if(!D(g)&&!H(g)){const gid=SID(g,'group-','data-group');if(!gid||GR.some(x=>x.id===gid))continue;const b=B(g);if(b)GR.push({id:gid,b});}
for(const t of Q('text')){if(D(t)||H(t))continue;const w=(t.textContent||'').replace(/\s+/g,' ').trim(),rb=w?B(t):null;if(!rb)continue;const z=G(t),f0=parseFloat(z.fontSize||A(t,'font-size')||'8')||8,mt=M(t),u=f0*(Math.hypot(mt[0],mt[1])||1),dy=Math.min((rb[3]-rb[1])*.12,u*.18),b=[rb[0],rb[1]+dy,rb[2],rb[3]-dy],tl=+A(t,'textLength')||0,nt=t.getComputedTextLength?t.getComputedTextLength():0,cj=(w.match(/[\u4e00-\u9fff]/g)||[]).length,nl=Math.max(1,t.querySelectorAll('tspan[x],tspan[y]').length),es=Math.max(1,((cj*.95+(w.length-cj)*.52)*f0)/nl),pe=t.parentElement,pn=t.closest('g[id^="node-"],g[data-node]'),id=t.id||'';let tk=/^(?:xtick|ytick|tick)-/.test(id)||/\btick\b/i.test(A(t,'class'));for(let q=pe;q&&q!==s&&!tk;q=q.parentElement)if(/^(?:xtick_|ytick_|xtick-|ytick-|tick-|matplotlib\.axis)/i.test(q.id||''))tk=true;const ra=Math.abs(Math.atan2(mt[1],mt[0])*180/Math.PI)%180;X.push({id,t:w.slice(0,28),b,u,n:pn?SID(pn,'node-','data-node'):'',pg:pe&&L(pe)==='g'?(pe.id||''):'',k:tk,a:ra>15&&ra<165,l:tl>0?Math.min(1,tl/Math.max(nt,es)):1,sup:w.length<=3&&/^(?:[+-−–]?\d{1,2}|[+*δ−-])$/.test(w)});}
for(const g of Q('g[id^="rel-"],g[data-op]')){if(E.length>=160||D(g)||H(g))continue;const rid=g.id.startsWith('rel-')?g.id.slice(4):(g.id||('r'+E.length));if(E.some(x=>x.id===rid))continue;const e=g.querySelector('polyline,path')||g.querySelector('line'),ep=e&&!D(e)?EP(e):null;if(!ep)continue;const tps=[],ht=[];for(const pl of g.querySelectorAll('polygon'))if(pl.points&&pl.points.numberOfItems){const pm=pl.getScreenCTM()?I.multiply(pl.getScreenCTM()):null,q=pl.points.getItem(0);tps.push(pm?T(q.x,q.y,pm):[q.x,q.y]);}for(const ln of g.querySelectorAll('line'))if(ln!==e&&!D(ln)){const lm=ln.getScreenCTM()?I.multiply(ln.getScreenCTM()):null;ht.push(lm?T(((parseFloat(A(ln,'x1'))||0)+(parseFloat(A(ln,'x2'))||0))/2,((parseFloat(A(ln,'y1'))||0)+(parseFloat(A(ln,'y2'))||0))/2,lm):[0,0]);}const z=G(e),[ms,msOk]=UM(z.markerStart),[me,meOk]=UM(z.markerEnd);E.push({id:rid,s:A(g,'data-from')||A(g,'data-src'),d:A(g,'data-to')||A(g,'data-dst'),p0:ep[0],p1:ep[1],tps,ht,ms,me,msOk,meOk});}
for(const e of Q('line[id],polyline[id],path[id]')){if(C.length>=160||D(e)||H(e))continue;const tg=L(e),z=G(e),[ms,msOk]=UM(z.markerStart),[me,meOk]=UM(z.markerEnd);if(tg==='path'&&/[Zz]\s*$/.test(A(e,'d').trim())&&!ms&&!me)continue;const ep=EP(e);if(ep)C.push({id:e.id,tag:tg,p0:ep[0],p1:ep[1],ms,me,msOk,meOk,ctm:M(e)});}
for(const e of Q('rect[id],circle[id],ellipse[id],polygon[id],g[id]')){if(SH.length>=200||D(e)||H(e))continue;const b=B(e);if(b)SH.push({id:e.id,tag:L(e),b,ctm:M(e),pctm:e.parentElement&&e.parentElement!==s?M(e.parentElement):[1,0,0,1,0,0]});}
let mS=null;for(const e of Q('path,line,polyline,polygon,rect,circle,ellipse')){if(D(e)||H(e)||e.closest('g[id^="motif-"]')||/^(?:canvas-bg$|fill-group-|header-group-|accent-|legend-swatch-|legend-badge-|rule-legend-|labelbg-|box-legend-|grid-|hatch-|tick-minor-|mtick-|fit-bg-|hline-bg-|vline-bg-|sig-|ptm-bg-|motif-)/.test(e.id||''))continue;const z=G(e),sw=parseFloat(z.strokeWidth||'0');if(parseFloat(z.opacity||'1')>=.35&&z.stroke&&z.stroke!=='none'&&sw>0){const u=sw*S(e);if(mS===null||u<mS)mS=u;}}
return{vb:V,N,G:GR,X,E,C,SH,ms:mS};}"""

def _mm(a, b): return [a[0]*b[0]+a[2]*b[1], a[1]*b[0]+a[3]*b[1], a[0]*b[2]+a[2]*b[3], a[1]*b[2]+a[3]*b[3], a[0]*b[4]+a[2]*b[5]+a[4], a[1]*b[4]+a[3]*b[5]+a[5]]
def _pt(m, x, y): return [m[0]*x+m[2]*y+m[4], m[1]*x+m[3]*y+m[5]]
def _ga(e: ET.Element, k: str, d: float = 0.0) -> float: return _parse_float(e.attrib.get(k), d)
def _bb(ps: list[list[float]]) -> list[float]: return [min(p[0] for p in ps), min(p[1] for p in ps), max(p[0] for p in ps), max(p[1] for p in ps)]

def _ctm(el: ET.Element, pm: dict[ET.Element, ET.Element]) -> list[float]:
    ch, cur, m = [], el, [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    while cur is not None: ch.append(cur); cur = pm.get(cur)
    for nd in reversed(ch):
        for k, bd in _TFR.findall(nd.attrib.get("transform", "")):
            vs, kl = [float(x) for x in _NMR.findall(bd)], k.lower()
            if kl == "matrix" and len(vs) >= 6: op = vs[:6]
            elif kl == "translate" and vs: op = [1.0, 0.0, 0.0, 1.0, vs[0], vs[1] if len(vs) > 1 else 0.0]
            elif kl == "scale" and vs: op = [vs[0], 0.0, 0.0, vs[1] if len(vs) > 1 else vs[0], 0.0, 0.0]
            elif kl == "rotate" and vs:
                rd = math.radians(vs[0]); cs, sn = math.cos(rd), math.sin(rd); cx, cy = (vs[1], vs[2]) if len(vs) >= 3 else (0.0, 0.0)
                op = [cs, sn, -sn, cs, cx-cs*cx+sn*cy, cy-sn*cx-cs*cy]
            else: continue
            m = _mm(m, op)
    return m

def _esh(u: ET.Element, m: list[float]) -> Optional[dict[str, Any]]:
    tg = _ltag(u.tag)
    if tg in ("rect", "ellipse", "circle"):
        x, y, w, h = (_ga(u, "x"), _ga(u, "y"), _ga(u, "width"), _ga(u, "height")) if tg == "rect" else (_ga(u, "cx")-(rx := _ga(u, "r") or _ga(u, "rx")), _ga(u, "cy")-(ry := _ga(u, "r") or _ga(u, "ry", rx)), 2*rx, 2*ry)
        bb = _bb([_pt(m, x, y), _pt(m, x+w, y), _pt(m, x, y+h), _pt(m, x+w, y+h)])
        if tg == "rect":
            rr = _ga(u, "rx") * (math.hypot(m[0], m[1]) or 1.0)
            return {"kind": "rounded_rect", "rx": rr, "box": bb} if rr >= 4.0 else {"kind": "rect", "box": bb}
        return {"kind": "ellipse", "cx": .5*(bb[0]+bb[2]), "cy": .5*(bb[1]+bb[3]), "rx": .5*(bb[2]-bb[0]), "ry": .5*(bb[3]-bb[1]), "box": bb}
    if tg in ("polygon", "path"):
        ps = [_pt(m, x, y) for x, y in (_parse_polyline_points(u.attrib.get("points", "")) if tg == "polygon" else _parse_path_points(u.attrib.get("d", "")))]
        return ({"kind": "polygon", "box": _bb(ps), "pts": ps} if tg == "polygon" else {"kind": "rect", "box": _bb(ps)}) if len(ps) >= (3 if tg == "polygon" else 2) else None
    return None

def _sw_act(sw: ET.Element) -> Optional[ET.Element]:
    kids = [c for c in list(sw) if _ltag(c.tag) not in _DEFS_CONTAINERS]
    for c in kids:
        if c.attrib.get("requiredExtensions"): continue
        sl = c.attrib.get("systemLanguage", "").strip()
        if not sl or any(t.strip().lower().split("-")[0] == "en" for t in sl.split(",")): return c
    return kids[0] if kids else None

def _el_hid(el: ET.Element, pm: dict[ET.Element, ET.Element], css: dict[str, dict[str, str]]) -> bool:
    cur: Optional[ET.Element] = el
    while cur is not None:
        if _ltag(cur.tag) in _DEFS_CONTAINERS: return True
        p = pm.get(cur)
        if p is not None and _ltag(p.tag) == "switch" and (act := _sw_act(p)) is not None and cur is not act: return True
        st = _resolve_el_style(cur, css)
        if st.get("display", "").lower() == "none" or st.get("visibility", "").lower() == "hidden" or _parse_float(st.get("opacity"), 1.0) <= 0.01: return True
        cur = p
    return False

def _gsh(g: ET.Element, pm: dict[ET.Element, ET.Element], css: Optional[dict[str, dict[str, str]]] = None) -> Optional[dict[str, Any]]:
    best, ba, cm = None, -1.0, css or {}
    for u in g.iter():
        if u is not g and not u.attrib.get("id", "").startswith(("accent-", "header-", "ptm-")) and not _el_hid(u, pm, cm) and (sh := _esh(u, _ctm(u, pm))):
            if (a := (sh["box"][2]-sh["box"][0])*(sh["box"][3]-sh["box"][1])) > ba: ba, best = a, sh
    return best

def _umk(v: str, mks: set[str]) -> tuple[str, bool]:
    m = re.search(r"""url\(\s*["']?#([^"')]+)["']?\s*\)""", v or "", re.I)
    return (m.group(1).strip(), m.group(1).strip() in mks) if m else ("", True)

def _sd(px: float, py: float, sh: Optional[dict[str, Any]], b: list[float]) -> float:
    return _point_to_shape_perimeter_dist(px, py, sh, (b[0], b[1], b[2]-b[0], b[3]-b[1]))

def _sem_id(el: ET.Element, pfx: str, attr: str) -> str:
    eid = el.attrib.get("id", "")
    if eid.startswith(pfx):
        return eid[len(pfx):]
    dv = (el.attrib.get(attr) or "").strip()
    if dv and dv.lower() not in ("1", "true", "yes"):
        return dv
    return eid or dv

def _pts(el: ET.Element, tg: str) -> list[tuple[float, float]]:
    if tg == "line": return [(_ga(el, "x1"), _ga(el, "y1")), (_ga(el, "x2"), _ga(el, "y2"))]
    return _parse_polyline_points(el.attrib.get("points", "")) if tg == "polyline" else _parse_path_points(el.attrib.get("d", ""))

def _xml_fallback(root: ET.Element) -> dict[str, Any]:
    css, pm = parse_svg_css_classes(root), {c: p for p in root.iter() for c in p}
    mks = {e.attrib["id"] for e in root.iter() if _ltag(e.tag) == "marker" and e.attrib.get("id")}
    vbn = [float(x) for x in _NMR.findall(root.attrib.get("viewBox", ""))]
    vb = vbn if len(vbn) == 4 else [0.0, 0.0, max(100.0, _ga(root, "width", 500.0)), max(100.0, _ga(root, "height", 400.0))]
    N, G, X, E, C, SH, ms = [], [], [], [], [], [], None
    for el in root.iter():
        anc, p = [], pm.get(el)
        while p is not None: anc.append(p); p = pm.get(p)
        if _el_hid(el, pm, css): continue
        tg, eid, st = _ltag(el.tag), el.attrib.get("id", ""), _resolve_el_style(el, css)
        ctm, pctm = _ctm(el, pm), (_ctm(pm[el], pm) if el in pm else [1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
        if tg == "g" and (eid or el.attrib.get("data-op") or el.attrib.get("data-node") or el.attrib.get("data-group")):
            if (eid.startswith("rel-") or el.attrib.get("data-op")) and len(E) < 160:
                ds_r = [c for c in el.iter() if c is not el and not _el_hid(c, pm, css)]
                gm = next((c for c in ds_r if _ltag(c.tag) in ("polyline", "path")), None)
                if gm is None: gm = next((c for c in ds_r if _ltag(c.tag) == "line"), None)
                if gm is not None and len(ps := _pts(gm, _ltag(gm.tag))) >= 2:
                    gm_m, sg = _ctm(gm, pm), _resolve_el_style(gm, css); msi, mso = _umk(sg.get("marker-start", ""), mks); mei, meo = _umk(sg.get("marker-end", ""), mks)
                    tps = [_pt(_ctm(pl, pm), *pc[0]) for pl in ds_r if _ltag(pl.tag) == "polygon" and (pc := _parse_polyline_points(pl.attrib.get("points", "")))]
                    ht = [_pt(_ctm(pl, pm), .5*(_ga(pl, "x1")+_ga(pl, "x2")), .5*(_ga(pl, "y1")+_ga(pl, "y2"))) for pl in ds_r if _ltag(pl.tag) == "line" and pl is not gm]
                    E.append({"id": eid[4:] if eid.startswith("rel-") else (eid or f"e{len(E)+1}"), "s": el.attrib.get("data-from") or el.attrib.get("data-src", ""), "d": el.attrib.get("data-to") or el.attrib.get("data-dst", ""), "p0": _pt(gm_m, *ps[0]), "p1": _pt(gm_m, *ps[-1]), "tps": tps, "ht": ht, "ms": msi, "me": mei, "msOk": mso, "meOk": meo})
            elif (sh := _gsh(el, pm, css)):
                b = sh["box"]
                if eid.startswith("node-") or el.attrib.get("data-node"): N.append({"id": _sem_id(el, "node-", "data-node"), "m": b, "f": b})
                elif eid.startswith("group-") or el.attrib.get("data-group"): G.append({"id": _sem_id(el, "group-", "data-group"), "b": b})
                if eid and len(SH) < 200: SH.append({"id": eid, "tag": "g", "b": b, "ctm": ctm, "pctm": pctm})
        elif tg in ("rect", "circle", "ellipse", "polygon") and eid and len(SH) < 200 and (sh := _esh(el, ctm)):
            SH.append({"id": eid, "tag": tg, "b": sh["box"], "ctm": ctm, "pctm": pctm})
        elif tg in ("line", "polyline", "path") and eid and len(C) < 160 and len(ps := _pts(el, tg)) >= 2:
            msi, mso = _umk(st.get("marker-start", ""), mks); mei, meo = _umk(st.get("marker-end", ""), mks)
            if not (tg == "path" and bool(re.search(r"[Zz]\s*$", el.attrib.get("d", "").strip())) and not msi and not mei):
                C.append({"id": eid, "tag": tg, "p0": _pt(ctm, *ps[0]), "p1": _pt(ctm, *ps[-1]), "ms": msi, "me": mei, "msOk": mso, "meOk": meo, "ctm": ctm})
        elif tg == "text" and (txt := extract_svg_element_text(el)):
            _fs_s = (st.get("font-size") or "").strip()
            if not _fs_s and (_mfs := re.search(r"((?:\d+\.?\d*|\.\d+))\s*(px|pt)\b", st.get("font", ""), re.I)):
                _fs_s = f"{_mfs.group(1)}{_mfs.group(2)}"
            fs = _parse_float(_fs_s, 8.0) * ((4.0 / 3.0) if _fs_s.lower().endswith("pt") else 1.0) * (math.hypot(ctm[0], ctm[1]) or 1.0)
            ts = next((c for c in list(el) if _ltag(c.tag) == "tspan"), el) if ("x" not in el.attrib and "y" not in el.attrib) else el
            x, y = _pt(ctm, _ga(ts, "x"), _ga(ts, "y"))
            nl = max(1, sum(1 for c in list(el) if _ltag(c.tag) == "tspan" and ("x" in c.attrib or "y" in c.attrib)))
            cjk_n = sum(1 for ch in txt if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")
            eff_len = (len(txt) - cjk_n) * 0.54 + cjk_n * 0.95
            nw, tl = max(fs*.6, max(0.6, eff_len/nl)*fs), _ga(el, "textLength")
            ew, an = tl or nw, (el.attrib.get("text-anchor") or st.get("text-anchor") or "start").lower()
            bx1 = x-ew*.5 if an == "middle" else (x-ew if an == "end" else x)
            rot = 15.0 < (abs(math.degrees(math.atan2(ctm[1], ctm[0]))) % 180.0) < 165.0
            lh = (nl-1)*fs*1.18 + fs*1.1
            rb = [x-lh*.5, y-ew*.5, x+lh*.5, y+ew*.5] if rot else [bx1, y-fs*.85, bx1+ew, y+(nl-1)*fs*1.18+fs*.25]
            dy = min((rb[3]-rb[1])*.12, fs*.18)
            tk = eid.startswith(("xtick-", "ytick-", "tick-")) or "tick" in el.attrib.get("class", "").lower() or any(_TKA.match(q.attrib.get("id", "")) for q in anc)
            X.append({"id": eid, "t": txt[:28], "b": [rb[0], rb[1]+dy, rb[2], rb[3]-dy], "u": fs, "n": next((_sem_id(q, "node-", "data-node") for q in anc if _ltag(q.tag) == "g" and (q.attrib.get("id", "").startswith("node-") or q.attrib.get("data-node"))), ""), "pg": pm[el].attrib.get("id", "") if (el in pm and _ltag(pm[el].tag) == "g") else "", "k": tk, "a": rot, "l": (tl/nw) if tl > 0 else 1.0, "sup": bool(len(txt) <= 3 and _SUP.match(txt))})
        if tg in ("path", "line", "polyline", "polygon", "rect", "circle", "ellipse") and not _EXW.match(eid) and not any(q.attrib.get("id", "").startswith("motif-") for q in anc):
            sc = (st.get("stroke") or "").strip().lower()
            if sc and sc != "none" and _parse_float(st.get("opacity"), 1.0) >= 0.35 and (sw := _parse_float(st.get("stroke-width"), 1.0)*(math.hypot(ctm[0], ctm[1]) or 1.0)) > 0:
                ms = sw if (ms is None or sw < ms) else ms
    return {"vb": vb, "N": N, "G": G, "X": X, "E": E, "C": C, "SH": SH, "ms": ms}

_UNIT_PT = {"pt": 1.0, "px": 0.75, "mm": 72.0 / 25.4, "cm": 72.0 / 2.54, "in": 72.0}

def _summarize(raw: dict[str, Any], root: ET.Element, edge_map: Optional[dict[str, tuple[str, str]]], tw_mm: Optional[float], be: str) -> dict[str, Any]:
    vbr = [float(x) for x in _NMR.findall(root.attrib.get("viewBox", ""))]
    has_vb, ws = (len(vbr) == 4 and vbr[2] > 0), (root.attrib.get("width") or "").strip().lower()
    has_u = len(ws) >= 3 and ws[-2:] in _UNIT_PT
    vw = vbr[2] if has_vb else ((_parse_float(ws[:-2], 500.0) * (_UNIT_PT[ws[-2:]] / 0.75)) if has_u else _ga(root, "width", 500.0))
    k = ((float(tw_mm)*72.0/25.4)/vw) if (tw_mm and tw_mm > 10.0 and vw > 0) else (((_parse_float(ws[:-2], vw)*_UNIT_PT[ws[-2:]])/vw) if (has_vb and has_u and vw > 0) else (0.75 if has_u else 1.0))
    vb = raw.get("vb") or [0.0, 0.0, 500.0, 400.0]; vx1, vy1, vx2, vy2 = vb[0], vb[1], vb[0]+vb[2], vb[1]+vb[3]
    N, G, X, E, C = raw.get("N") or [], raw.get("G") or [], raw.get("X") or [], raw.get("E") or [], raw.get("C") or []
    nm, gm = {n["id"]: n for n in N}, {g["id"]: g for g in G}
    pm, css_s = ({c: p for p in root.iter() for c in p}, parse_svg_css_classes(root)) if N else ({}, {})
    nsh = {_sem_id(el, "node-", "data-node"): sh for el in root.iter() if N and _ltag(el.tag) == "g" and (el.attrib.get("id", "").startswith("node-") or el.attrib.get("data-node")) and (sh := _gsh(el, pm, css_s))}
    ly1, ly2, ly5, brk = [], [], [], []
    sup = {i for i, a in enumerate(X) if a.get("sup") and any(i != j and float(b["u"]) > float(a["u"])*1.05 and math.hypot(max(0.0, a["b"][0]-b["b"][2], b["b"][0]-a["b"][2]), max(0.0, a["b"][1]-b["b"][3], b["b"][1]-a["b"][3])) <= 1.2*float(b["u"]) for j, b in enumerate(X))}
    for i, a in enumerate(X):
        if a["a"] or a["k"] or a["id"].startswith(("legend-swatch-", "legend-badge-")) or i in sup: continue
        ay, ah = .5*(a["b"][1]+a["b"][3]), a["b"][3]-a["b"][1]
        for j in range(i+1, len(X)):
            b = X[j]
            if b["a"] or b["k"] or b["id"].startswith(("legend-swatch-", "legend-badge-")) or j in sup or (a["n"] and a["n"] == b["n"]): continue
            x1, y1, x2, y2 = max(a["b"][0], b["b"][0]), max(a["b"][1], b["b"][1]), min(a["b"][2], b["b"][2]), min(a["b"][3], b["b"][3])
            if x2 <= x1 or y2 <= y1: continue
            bh = b["b"][3]-b["b"][1]
            # Only exempt tightly stacked single-line sibling <text> rows with slight (<35%) vertical bbox graze, NEVER multi-line captions or direct overlaps
            if a.get("pg") and a["pg"] == b.get("pg") and ah <= 1.65*float(a["u"]) and bh <= 1.65*float(b["u"]) and (y2-y1) < 0.35*min(ah, bh) and abs(ay-.5*(b["b"][1]+b["b"][3])) >= .85*min(float(a["u"]), float(b["u"])): continue
            if ((x2-x1)*(y2-y1))/max(1e-6, min((a["b"][2]-a["b"][0])*ah, (b["b"][2]-b["b"][0])*bh)) >= 0.22:
                ly1.append(f"text:{a['id'] or a['t'][:12]}~{b['id'] or b['t'][:12]}({(x2-x1)*k:.1f}x{(y2-y1)*k:.1f}pt)")
    for t in X:
        if float(t["l"]) < 0.34: ly2.append(f"squish:{t['id'] or t['t'][:12]}({t['l']:.2f})")
        if t["n"] in nm and not t["id"].startswith("ptm-lbl-"):
            nb, tb = nm[t["n"]]["m"], t["b"]
            nb_h = (nb[3] - nb[1]) * k
            ov_thr = min(4.5, max(1.8, nb_h * 0.12)) if nb_h >= 12.0 else 4.5
            if nb[0] <= .5*(tb[0]+tb[2]) <= nb[2] and nb[1] <= .5*(tb[1]+tb[3]) <= nb[3] and (ov := max(0.0, nb[0]-tb[0], tb[2]-nb[2], nb[1]-tb[1], tb[3]-nb[3])*k) > ov_thr:
                ly2.append(f"overflow:{t['n']}({ov:.1f}pt)")
    pg, em = {}, (dict(edge_map) if edge_map else {})
    for e in E:
        for mk, ok, lb in ((e.get("ms"), e.get("msOk", True), "marker-start"), (e.get("me"), e.get("meOk", True), "marker-end")):
            if mk and not ok: brk.append(f"rel-{e['id']}:{lb}=#{mk}")
        p0, p1 = e.get("p0"), e.get("p1")
        if not p0 or not p1: continue
        fb = em.get(e["id"], ("", "")); si, di = e.get("s") or fb[0], e.get("d") or fb[1]
        sb, db = (nm[si]["m"] if si in nm else (gm[si]["b"] if si in gm else None)), (nm[di]["m"] if di in nm else (gm[di]["b"] if di in gm else None))
        if sb or db:
            ds, dd, rev, tps = (_sd(p0[0], p0[1], nsh.get(si), sb)*k if sb else None), (_sd(p1[0], p1[1], nsh.get(di), db)*k if db else None), bool(e.get("ms") and not e.get("me")), e.get("tps") or []
            if len(tps) == 1 and sb and db:
                td, ts = _sd(tps[0][0], tps[0][1], nsh.get(di), db)*k, _sd(tps[0][0], tps[0][1], nsh.get(si), sb)*k
                if td > 6.5 and ts < td: rev = True
                elif td <= 4.5 and (dd is None or dd <= 18.0): dd = td
            elif len(tps) >= 2 and sb and db:
                tsm, tdm = min(_sd(q[0], q[1], nsh.get(si), sb)*k for q in tps), min(_sd(q[0], q[1], nsh.get(di), db)*k for q in tps)
                if tsm <= 4.5 and (ds is None or ds <= 18.0): ds = tsm
                if tdm <= 4.5 and (dd is None or dd <= 18.0): dd = tdm
            elif (e.get("ht") or []) and sb and db:
                et = min(e["ht"], key=lambda q: math.hypot(q[0]-p1[0], q[1]-p1[1]))
                if math.hypot(et[0]-p1[0], et[1]-p1[1])*k <= 14.0 and (dd2 := _sd(et[0], et[1], nsh.get(di), db)*k) <= 4.5 and (dd is None or dd <= 18.0): dd = dd2
            pg[e["id"]] = {"src": si, "dst": di, "d_src_pt": round(ds, 2) if ds is not None else None, "d_dst_pt": round(dd, 2) if dd is not None else None, "reversed_marker": rev}
    for cn in C:
        for mk, ok, lb in ((cn.get("ms"), cn.get("msOk", True), "marker-start"), (cn.get("me"), cn.get("meOk", True), "marker-end")):
            if mk and not ok: brk.append(f"#{cn['id']}:{lb}=#{mk}")
    mg_m = None
    for lb, b in [(f"node:{n['id']}", n["f"]) for n in N] + [(f"group:{g['id']}", g["b"]) for g in G] + [(f"text:{t['id'] or t['t'][:10]}", t["b"]) for t in X if not t["k"]]:
        cl, mg = max(0.0, vx1-b[0], b[2]-vx2, vy1-b[1], b[3]-vy2)*k, min(b[0]-vx1, vx2-b[2], b[1]-vy1, vy2-b[3])*k
        mg_m = mg if (mg_m is None or mg < mg_m) else mg_m
        if cl > 3.5: ly5.append(f"{lb}({cl:.1f}pt)")
    fp, ms = [float(t["u"])*k for i, t in enumerate(X) if float(t["u"]) > 0 and i not in sup and not t["id"].startswith(("ptm-lbl-", "legend-badge-lbl-"))], raw.get("ms")
    # Lightweight warn-only text-on-container-border & text-on-arrow-shaft collision probes
    b_hits: list[str] = []
    a_hits: list[str] = []
    def _seg_hits_box(p0_: list[float], p1_: list[float], bx: list[float]) -> bool:
        x1, y1, x2, y2 = bx[0] + 1.0, bx[1] + 1.0, bx[2] - 1.0, bx[3] - 1.0
        if x2 <= x1 or y2 <= y1: return False
        if max(p0_[0], p1_[0]) < x1 or min(p0_[0], p1_[0]) > x2 or max(p0_[1], p1_[1]) < y1 or min(p0_[1], p1_[1]) > y2: return False
        for t_s in (0.2, 0.35, 0.5, 0.65, 0.8):
            qx, qy = p0_[0] + (p1_[0] - p0_[0]) * t_s, p0_[1] + (p1_[1] - p0_[1]) * t_s
            if x1 <= qx <= x2 and y1 <= qy <= y2: return True
        return False
    for i, t in enumerate(X):
        if t["k"] or t["a"] or i in sup or t["n"] or t["id"].startswith(("label-rel-", "legend-", "ptm-lbl-", "fig-title")):
            continue
        tb = t["b"]
        for g in G:
            if t["id"] == f"label-group-{g['id']}":
                continue
            gb = g["b"]
            cross_v = ((tb[0] < gb[0] - 2.5 < tb[2] - 2.5) or (tb[0] < gb[2] - 2.5 < tb[2] - 2.5)) and (tb[3] > gb[1] + 2.0 and tb[1] < gb[3] - 2.0)
            cross_h = ((tb[1] < gb[1] - 2.5 < tb[3] - 2.5) or (tb[1] < gb[3] - 2.5 < tb[3] - 2.5)) and (tb[2] > gb[0] + 2.0 and tb[0] < gb[2] - 2.0)
            if (cross_v or cross_h) and len(b_hits) < 6:
                b_hits.append(f"text_on_border:{t['id'] or t['t'][:12]}~group-{g['id']}")
        if t["id"] == "fig-caption":
            for sh in (raw.get("SH") or []):
                if sh.get("tag") == "rect" and not _EXW.match(sh.get("id", "")):
                    sb = sh["b"]
                    if min(tb[2], sb[2]) > max(tb[0], sb[0]) + 4.0 and min(tb[3], sb[3]) > max(tb[1], sb[1]) + 4.0 and len(b_hits) < 6:
                        b_hits.append(f"text_on_border:fig-caption~{sh['id']}")
        if not t["id"].startswith("label-group-"):
            for e in E:
                if e.get("p0") and e.get("p1") and _seg_hits_box(e["p0"], e["p1"], tb) and len(a_hits) < 6:
                    a_hits.append(f"text_on_arrow:{t['id'] or t['t'][:12]}~rel-{e['id']}")
    return {"backend": be, "u_to_pt": round(k, 5), "viewBox": vb, "counts": {"nodes": len(N), "groups": len(G), "texts": len(X), "edges": len(E), "connectors": len(C)}, "ly1_items": ly1, "ly2_items": ly2, "ly5_items": ly5, "border_hits": b_hits, "arrow_hits": a_hits, "min_font_pt": round(min(fp), 2) if fp else 8.0, "min_stroke_pt": round(float(ms)*k, 3) if ms is not None else 0.75, "min_margin_pt": round(mg_m, 2) if mg_m is not None else 0.0, "max_port_gap_pt": round(max((max(g.get("d_src_pt") or 0.0, g.get("d_dst_pt") or 0.0) for g in pg.values()), default=0.0), 2), "port_gaps": pg, "broken_markers": brk, "connectors": C, "shapes": raw.get("SH") or []}

def audit_svg_dom(svg_path: Path, *, edge_map: Optional[dict[str, tuple[str, str]]] = None, target_width_mm: Optional[float] = None, dom_raw: Optional[dict[str, Any]] = None, use_chromium: bool = True) -> dict[str, Any]:
    raw, be = (dom_raw, "chromium") if (isinstance(dom_raw, dict) and "vb" in dom_raw) else (None, "xml_fallback")
    if raw is None and use_chromium:
        try:
            from .export import _export_chromium, _svg_dimensions_mm
            nw, nh = _svg_dimensions_mm(svg_path, None); wm = float(target_width_mm) if (target_width_mm and target_width_mm > 10.0) else nw
            _, _, _, _, ev = _export_chromium(svg_path, None, None, wm, round(wm*(nh/max(1e-6, nw)), 2), 150, dom_eval_js=DOM_AUDIT_JS)
            if isinstance(ev, dict) and "vb" in ev: raw, be = ev, "chromium"
        except Exception: raw = None
    try:
        root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return {"backend": "xml_error", "u_to_pt": 1.0, "viewBox": [0.0, 0.0, 0.0, 0.0], "counts": {"nodes": 0, "groups": 0, "texts": 0, "edges": 0, "connectors": 0}, "ly1_items": [], "ly2_items": [], "ly5_items": [], "min_font_pt": 8.0, "min_stroke_pt": 0.75, "min_margin_pt": 0.0, "max_port_gap_pt": 0.0, "port_gaps": {}, "broken_markers": [f"malformed_svg_xml:{str(exc)[:60]}"], "connectors": [], "shapes": []}
    if raw is None: raw, be = _xml_fallback(root), "xml_fallback"
    return _summarize(raw, root, edge_map, target_width_mm, be)

def measure_ports_and_labels(svg_path: Path, *, dom_raw: Optional[dict[str, Any]] = None, use_chromium: bool = False) -> dict[str, Any]:
    d = audit_svg_dom(svg_path, dom_raw=dom_raw, use_chromium=use_chromium)
    return {"backend": d["backend"], "shapes": {s["id"]: s for s in (d.get("shapes") or []) if s.get("id")}, "connectors": {c["id"]: c for c in (d.get("connectors") or []) if c.get("id")}}

_MAG_RE = re.compile(r"^(.*?)\(([0-9.]+)(?:pt)?\)$")

def _parse_mag_map(items: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for it in items:
        m = _MAG_RE.match(it)
        if m:
            out[m.group(1)] = max(out.get(m.group(1), 0.0), float(m.group(2)))
        else:
            out[it] = 0.0
    return out

def _norm_ov_key(it: str) -> str:
    return re.sub(r"\([0-9.]+x[0-9.]+pt\)$", "", it)

def build_ve6_dom_check(dom: dict[str, Any], *, baseline_dom: Optional[dict[str, Any]] = None, touched_ids: Optional[set[str]] = None, mode: str = "verify") -> dict[str, Any]:
    be, ts, bbm = str(dom.get("backend") or "xml_fallback"), set(touched_ids or ()), set(baseline_dom.get("broken_markers") or []) if isinstance(baseline_dom, dict) else set()
    iss, wrn, bpg = [x for x in (dom.get("broken_markers") or []) if x not in bbm], [], (baseline_dom.get("port_gaps") or {}) if isinstance(baseline_dom, dict) else {}
    for eid, g in (dom.get("port_gaps") or {}).items():
        bg = bpg.get(eid) or {}
        if g.get("reversed_marker") and not bg.get("reversed_marker"): iss.append(f"rel-{eid}: reversed marker/arrowhead")
        si, di = str(g.get("src") or ""), str(g.get("dst") or "")
        touched = bool({eid, f"rel-{eid}", si, f"node-{si}", f"group-{si}", di, f"node-{di}", f"group-{di}"} & ts)
        thr = max(7.5, 4.0 * float(dom.get("u_to_pt", 1.0)))
        for s in ("d_src_pt", "d_dst_pt"):
            dv, bv = g.get(s), bg.get(s)
            if dv is not None and dv > thr and (bv is None or dv > float(bv) + 2.0):
                (iss if (not baseline_dom or touched) else wrn).append(f"rel-{eid}:{s}={dv:.1f}pt")
    is_patch = isinstance(baseline_dom, dict) or mode == "patch"
    if is_patch and isinstance(baseline_dom, dict):
        b_ly1 = {_norm_ov_key(x) for x in (baseline_dom.get("ly1_items") or [])}
        b_ly2 = _parse_mag_map(baseline_dom.get("ly2_items") or [])
        b_ly5 = _parse_mag_map(baseline_dom.get("ly5_items") or [])
        ts_exp = set(ts)
        for _tid in list(ts):
            for _pfx in ("label-node-", "label-group-", "node-", "group-", "rel-"):
                if _tid.startswith(_pfx) and len(_tid) > len(_pfx):
                    ts_exp.add(_tid[len(_pfx):])
            if not _tid.startswith(("node-", "group-", "rel-", "label-")):
                ts_exp.add(f"node-{_tid}")
                ts_exp.add(f"group-{_tid}")
        def _hit_ts(item_s: str) -> bool:
            return bool(ts_exp) and any(tid and re.search(rf"(?:^|[:~\s]){re.escape(tid)}(?:$|[:~(\s])", item_s) for tid in ts_exp)
        for it in (dom.get("ly5_items") or []):
            m = _MAG_RE.match(it)
            k_it, mag = (m.group(1), float(m.group(2))) if m else (it, 0.0)
            old_mag = b_ly5.get(k_it)
            if old_mag is None or mag > old_mag + 1.5:
                (iss if (_hit_ts(it) and be == "chromium") else wrn).append(f"clip:{it}")
        for it in (dom.get("ly2_items") or []):
            m = _MAG_RE.match(it)
            k_it, mag = (m.group(1), float(m.group(2))) if m else (it, 0.0)
            old_mag = b_ly2.get(k_it)
            is_worse = (old_mag is None) or (mag < old_mag - 0.05 if k_it.startswith("squish:") else mag > old_mag + 1.5)
            if is_worse:
                (iss if _hit_ts(it) else wrn).append(it)
        for it in (dom.get("ly1_items") or []):
            if _norm_ov_key(it) not in b_ly1:
                (iss if (_hit_ts(it) and be == "chromium") else wrn).append(f"overlap:{it}")
    elif not is_patch:
        for it in (dom.get("ly5_items") or [])[:5]:
            m = _MAG_RE.match(it)
            mag = float(m.group(2)) if m else 0.0
            (iss if (be == "chromium" or mag > 15.0) else wrn).append(f"clip:{it}")
        for it in (dom.get("ly2_items") or [])[:5]:
            (iss if be == "chromium" else wrn).append(it)
        for it in (dom.get("ly1_items") or [])[:5]:
            (iss if be == "chromium" else wrn).append(f"overlap:{it}")
        for it in (dom.get("border_hits") or [])[:3]:
            if be == "chromium" and (":fig-caption~" in it or ":label-group-" in it):
                iss.append(it)
            else:
                wrn.append(it)
        for it in (dom.get("arrow_hits") or [])[:3]:
            wrn.append(it)
        if float(dom.get("min_font_pt") or 8.0) < 5.0 and (dom.get("counts") or {}).get("texts", 0) > 0:
            wrn.append(f"min_font_pt={dom.get('min_font_pt'):.1f}pt (<5.0pt; advisory)")
    obs = f"[{be}] " + ("; ".join((iss or wrn)[:4]) if (iss or wrn) else f"max_port_gap={dom.get('max_port_gap_pt', 0.0):.2f}pt min_margin={dom.get('min_margin_pt', 0.0):.1f}pt broken_markers=0")
    return {"id": "LY1", "target": "DOM getScreenCTM() layout, overlaps, margins, port anchoring & marker integrity", "method": f"dom_ctm_port_audit_{be}", "expected": "0 broken markers, 0 detached ports, 0 text overlaps or canvas clips", "observed": obs, "verdict": "fail" if iss else ("warn" if wrn else "pass")}

def format_dom_audit_line(dom: dict[str, Any]) -> str:
    return f"DOM_AUDIT: backend={dom.get('backend', 'xml_fallback')} text_overflow={len(dom.get('ly2_items') or [])} overlaps={len(dom.get('ly1_items') or [])} min_margin_pt={dom.get('min_margin_pt', 0.0):.1f} max_port_gap_pt={dom.get('max_port_gap_pt', 0.0):.1f} min_font_pt={dom.get('min_font_pt', 8.0):.1f} broken_markers={len(dom.get('broken_markers') or [])}"

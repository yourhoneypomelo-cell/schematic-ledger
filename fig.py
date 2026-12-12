#!/usr/bin/env python3
"""fig.py: Thin CLI router for the v1.0.5 Decoupled Scientific Schematic & Chart Toolkit."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Optional

# Ensure local submission/ directory is importable regardless of cwd
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from figkit import __version__
from figkit.contract import load_case_contract
from figkit.dom_audit import format_dom_audit_line
from figkit.export import export_figure, make_before_after_png
from figkit.fallback_grid import build_from_ledger
from figkit.ingest import format_scan_stdout, run_scan
from figkit.patch import apply_svg_patch, parse_patch_file
from figkit.selfcheck import run_selfcheck
from figkit.svgin import diff_svgs
from figkit.verify import verify_figure


def _elapsed_since_scan(wk_d: Optional[Path]) -> Optional[int]:
    if wk_d is None:
        return None
    ts_p = wk_d / ".scan_start_ts"
    if ts_p.is_file():
        try:
            return max(0, int(time.time() - float(ts_p.read_text(encoding="utf-8").strip())))
        except Exception:
            pass
    return None


def _budget_tag(wk_d: Optional[Path]) -> str:
    dt = _elapsed_since_scan(wk_d)
    return f" [elapsed {dt}s/900s]" if dt is not None else ""


def _bump_ready_count(wk_d: Optional[Path]) -> int:
    if wk_d is None:
        return 1
    rc_p = wk_d / ".ready_count"
    cnt = 0
    if rc_p.is_file():
        try:
            cnt = int(rc_p.read_text(encoding="utf-8").strip())
        except Exception:
            cnt = 0
    cnt += 1
    try:
        wk_d.mkdir(parents=True, exist_ok=True)
        rc_p.write_text(f"{cnt}\n", encoding="utf-8")
    except OSError:
        pass
    return cnt


def _default_dirs(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    in_d = Path(getattr(args, "input", None) or os.environ.get("FIG_INPUT") or "/input")
    wk_d = Path(getattr(args, "work", None) or os.environ.get("FIG_WORK") or "/app/work")
    out_d = Path(getattr(args, "out", None) or os.environ.get("FIG_OUT") or "/app/output")
    return in_d, wk_d, out_d


def _parse_disabled_routes(raw: Optional[list[str]]) -> set[str]:
    out: set[str] = set()
    for item in raw or []:
        for tok in str(item).split(","):
            t = tok.strip().lower()
            if t:
                out.add(t)
    return out


def _print_verify_summary(res: dict[str, Any], t0: float, wk_d: Optional[Path] = None) -> int:
    checks = res.get("checks") or []
    n_pass = sum(1 for c in checks if c.get("verdict") == "pass")
    n_na = sum(1 for c in checks if c.get("verdict") == "not_applicable")
    n_warn = sum(1 for c in checks if c.get("verdict") == "warn")
    n_fail = sum(1 for c in checks if c.get("verdict") == "fail")
    print(format_dom_audit_line(res.get("dom") or {}))
    print(f"CHECKS: pass={n_pass}/{len(checks) - n_na} na={n_na} warn={n_warn} fail={n_fail} status={res.get('status')}")
    for c in res.get("warn_checks") or []:
        print(f"  WARN {c['id']}: {c['observed']}")
    for c in res.get("failed_checks") or []:
        print(f"  FAIL {c['id']}: {c['observed']}")
    print(f"DELIVERABLES: svg={res['format_paths'].get('svg', '')} png={res['format_paths'].get('png', '')} pdf={res['format_paths'].get('pdf', '')}")
    print(f"RECORDS: result={res.get('result_path', '')} report={res.get('report_path', '')}")
    elapsed = time.monotonic() - t0
    btag = _budget_tag(wk_d)
    scan_dt = _elapsed_since_scan(wk_d)
    if res.get("ready"):
        rc_cnt = _bump_ready_count(wk_d)
        if rc_cnt >= 2 or (scan_dt is not None and scan_dt >= 600):
            print(f"READY_TO_FINISH elapsed={elapsed:.1f}s{btag} | HARD STOP: all checks passed & deliverables (incl. before_after.png/difference.png) ready — output final reply NOW with ZERO further tool calls (never run rsvg-convert/playwright).")
        else:
            print(f"READY_TO_FINISH elapsed={elapsed:.1f}s{btag} | Next: inspect figure.png ONCE; if clean, STOP immediately (at most 1 polish pass; never manually overwrite before_after.png with rsvg-convert/playwright).")
        return 0
    if res.get("ready_partial"):
        rc_cnt = _bump_ready_count(wk_d)
        if rc_cnt >= 2 or (scan_dt is not None and scan_dt >= 600):
            print(f"READY_PARTIAL (missing material declared honestly) elapsed={elapsed:.1f}s{btag} | HARD STOP: deliverables ready — output final reply NOW with ZERO further tool calls (never run rsvg-convert/playwright).")
        else:
            print(f"READY_PARTIAL (missing material declared honestly) elapsed={elapsed:.1f}s{btag} | Next: inspect figure.png ONCE; if clean, STOP immediately (never manually overwrite before_after.png with rsvg-convert/playwright).")
        return 0
    fids = ",".join(c["id"] for c in (res.get("failed_checks") or []))
    print(f"FAILED_CHECKS={fids} FIX_AND_REVERIFY elapsed={elapsed:.1f}s{btag}")
    return 1


def cmd_scan(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    in_d, wk_d, out_d = _default_dirs(args)
    try:
        rc_p = wk_d / ".ready_count"
        if rc_p.is_file():
            rc_p.unlink()
    except OSError:
        pass
    res = run_scan(in_d, wk_d, out_d)
    print(format_scan_stdout(res))
    print(f"SCAN_OK elapsed={time.monotonic() - t0:.1f}s{_budget_tag(wk_d)}")
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    _in_d, wk_d, _out_d = _default_dirs(args)
    ev_p = wk_d / "evidence_units.json"
    if not ev_p.is_file():
        print(f"ERROR: {ev_p} not found; run 'fig.py scan' first. elapsed={time.monotonic() - t0:.1f}s")
        return 1
    obj = json.loads(ev_p.read_text(encoding="utf-8"))
    units = obj.get("units") if isinstance(obj, dict) else (obj if isinstance(obj, list) else [])
    query = " ".join(args.query or []).strip()
    terms = [t.lower() for t in re.findall(r"[A-Za-z0-9_.\-+/]+|[\u4e00-\u9fff]{1,4}", query) if len(t) >= 2 or ("\u4e00" <= t[0] <= "\u9fff")]
    if not terms:
        terms = [query.lower()] if query else []

    scored: list[tuple[int, dict[str, Any]]] = []
    for u in units or []:
        if not isinstance(u, dict):
            continue
        txt = str(u.get("text") or "")
        low = txt.lower()
        hits = sum(1 for t in terms if t in low)
        if hits > 0:
            scored.append((hits, u))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("id") or "")))
    top_k = max(1, int(args.top or 12))
    print(f"FIND query={query!r} matches={len(scored)} showing={min(top_k, len(scored))}")
    for hits, u in scored[:top_k]:
        snippet = re.sub(r"\s+", " ", str(u.get("text") or "")).strip()[:240]
        src_name = u.get("source_file") or u.get("source") or u.get("file") or ""
        print(f"  [{u.get('id')}] ({src_name} score={hits}) {snippet}")
    print(f"FIND_OK elapsed={time.monotonic() - t0:.1f}s")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    in_d, wk_d, out_d = _default_dirs(args)
    svg_p = Path(args.svg) if args.svg else (out_d / "figure.svg")
    if not svg_p.is_file():
        print(f"ERROR: SVG file not found: {svg_p} elapsed={time.monotonic() - t0:.1f}s")
        return 1
    sc_sum = None if getattr(args, "no_selfcheck", False) else run_selfcheck()
    res = verify_figure(
        svg_p,
        input_dir=in_d,
        work_dir=wk_d,
        out_dir=out_d,
        claims_path=Path(args.claims) if args.claims else None,
        plot_manifest_path=Path(args.manifest) if args.manifest else None,
        script_path=Path(args.script) if args.script else None,
        mode="verify",
        no_export=bool(args.no_export),
        disabled_routes=_parse_disabled_routes(args.disable_route),
        target_width_mm=args.width_mm,
        dpi=args.dpi,
        selfcheck_summary=sc_sum,
    )
    return _print_verify_summary(res, t0, wk_d)


def _locate_original_svg(args: argparse.Namespace, in_d: Path, wk_d: Path) -> Optional[Path]:
    if getattr(args, "svg", None):
        p = Path(args.svg)
        return p if p.is_file() else None
    st_p = wk_d / "scan_state.json"
    if st_p.is_file():
        try:
            st = json.loads(st_p.read_text(encoding="utf-8"))
            cand = st.get("primary_svg") or st.get("provided_svg")
            if cand and Path(cand).is_file():
                return Path(cand)
        except Exception:
            pass
    svgs = sorted(in_d.rglob("*.svg")) if in_d.is_dir() else []
    return svgs[0] if svgs else None


def cmd_patch(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    in_d, wk_d, out_d = _default_dirs(args)
    patch_p = Path(args.patch_file) if args.patch_file else (wk_d / "patch.txt")
    if not patch_p.is_file():
        print(f"ERROR: patch file not found: {patch_p} elapsed={time.monotonic() - t0:.1f}s")
        return 1
    orig_svg = _locate_original_svg(args, in_d, wk_d)
    if orig_svg is None or not orig_svg.is_file():
        print(f"ERROR: provided SVG not found in {in_d}; pass --svg <path>. elapsed={time.monotonic() - t0:.1f}s")
        return 1

    ops, parse_errs = parse_patch_file(patch_p)
    extra_prot: list[str] = []
    # Also inherit protected_ids from contract workorder if present
    try:
        wo = load_case_contract(in_d, [wk_d]).workorder
        if isinstance(wo, dict) and isinstance(wo.get("protected_ids"), list):
            extra_prot.extend(str(x) for x in wo["protected_ids"])
    except Exception:
        pass

    out_d.mkdir(parents=True, exist_ok=True)
    out_svg = out_d / "figure.svg"
    # Snapshot original v1 before overwriting when patching an SVG already inside out_d
    orig_ref = orig_svg
    try:
        if orig_svg.resolve() == out_svg.resolve() or out_d.resolve() in orig_svg.resolve().parents:
            v1_snap = out_d / "versions" / "v1_original.svg"
            v1_snap.parent.mkdir(parents=True, exist_ok=True)
            if not v1_snap.is_file():
                shutil.copy2(orig_svg, v1_snap)
            orig_ref = v1_snap
    except Exception:
        pass

    pres = apply_svg_patch(orig_ref, ops, extra_protected_ids=extra_prot)
    # Preserve original CRLF vs LF line endings verbatim (never corrupt untouched CRLF bytes!)
    out_svg.write_bytes(pres.patched_svg_text.encode("utf-8"))
    # Save edit_record.json under out_dir
    ed_rec = pres.to_edit_record(orig_ref, out_svg)
    (out_d / "edit_record.json").write_bytes((json.dumps(ed_rec, ensure_ascii=False, indent=2) + "\n").replace("\r\n", "\n").encode("utf-8"))

    res = verify_figure(
        out_svg,
        input_dir=in_d,
        work_dir=wk_d,
        out_dir=out_d,
        mode="patch",
        patch_result=pres,
        patch_parse_errors=parse_errs,
        original_svg_path=orig_ref,
        no_export=bool(args.no_export),
        disabled_routes=_parse_disabled_routes(args.disable_route),
        target_width_mm=args.width_mm,
        dpi=args.dpi,
        selfcheck_summary=run_selfcheck(),
    )
    return _print_verify_summary(res, t0, wk_d)


def cmd_build(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    in_d, wk_d, out_d = _default_dirs(args)
    ledger_p = Path(args.ledger_file) if args.ledger_file else (wk_d / "ledger.txt")
    if not ledger_p.is_file():
        print(f"ERROR: ledger file not found: {ledger_p} elapsed={time.monotonic() - t0:.1f}s")
        return 1
    out_d.mkdir(parents=True, exist_ok=True)
    out_svg = out_d / "figure.svg"
    binfo = build_from_ledger(ledger_p, out_svg, input_dir=in_d, work_dir=wk_d)
    if binfo.get("parse_errors"):
        print("BUILD_PARSE_NOTES: " + "; ".join(binfo["parse_errors"][:4]))
    res = verify_figure(
        out_svg,
        input_dir=in_d,
        work_dir=wk_d,
        out_dir=out_d,
        claims_path=Path(binfo["claims_path"]),
        mode="verify",
        no_export=bool(args.no_export),
        disabled_routes=_parse_disabled_routes(args.disable_route),
        target_width_mm=args.width_mm,
        dpi=args.dpi,
        selfcheck_summary=run_selfcheck(),
    )
    return _print_verify_summary(res, t0, wk_d)


def cmd_check(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    in_d, wk_d, out_d = _default_dirs(args)
    svg_p = Path(args.svg) if args.svg else (out_d / "figure.svg")
    if not svg_p.is_file():
        print(f"ERROR: {svg_p} not found; generate or patch figure.svg first. elapsed={time.monotonic() - t0:.1f}s")
        return 1
    # Detect whether this output was a provided-SVG patch via edit_record.json
    mode = "verify"
    orig_svg: Optional[Path] = None
    ed_p = out_d / "edit_record.json"
    if ed_p.is_file():
        try:
            ed = json.loads(ed_p.read_text(encoding="utf-8"))
            if isinstance(ed, dict) and ed.get("mode") == "provided_svg_patch":
                mode = "patch"
                op = ed.get("original_path")
                if op and Path(op).is_file():
                    orig_svg = Path(op)
        except Exception:
            pass
    chk_script: Optional[Path] = Path(args.script) if args.script else None
    if chk_script is None:
        vs_p = wk_d / "verify_state.json"
        if vs_p.is_file():
            try:
                vs = json.loads(vs_p.read_text(encoding="utf-8"))
                lsp = str(vs.get("last_script_path") or "").strip() if isinstance(vs, dict) else ""
                if lsp and Path(lsp).is_file():
                    chk_script = Path(lsp)
            except Exception:
                pass
    res = verify_figure(
        svg_p,
        input_dir=in_d,
        work_dir=wk_d,
        out_dir=out_d,
        claims_path=Path(args.claims) if args.claims else None,
        script_path=chk_script,
        mode=mode,
        original_svg_path=orig_svg,
        no_export=bool(args.no_export),
        disabled_routes=_parse_disabled_routes(args.disable_route),
        target_width_mm=args.width_mm,
        dpi=args.dpi,
        selfcheck_summary=run_selfcheck(),
    )
    return _print_verify_summary(res, t0, wk_d)


def cmd_compare(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    _in_d, wk_d, out_d = _default_dirs(args)
    v1_p, v2_p = Path(args.v1_svg), Path(args.v2_svg)
    if not v1_p.is_file() or not v2_p.is_file():
        print(f"ERROR: both SVGs must exist ({v1_p}, {v2_p})")
        return 1
    v_dir = Path(args.out_dir) if args.out_dir else (out_d / "versions")
    v_dir.mkdir(parents=True, exist_ok=True)
    cache_d = wk_d / "_compare_cache"
    cache_d.mkdir(parents=True, exist_ok=True)
    dpi = int(args.dpi or 180)
    dis = _parse_disabled_routes(args.disable_route)
    b1 = export_figure(v1_p, cache_d, formats=["png"], dpi=dpi, stem="cmp_v1", disabled_routes=dis)
    b2 = export_figure(v2_p, cache_d, formats=["png"], dpi=dpi, stem="cmp_v2", disabled_routes=dis)
    p1, p2 = b1.path_of("png"), b2.path_of("png")
    ba_p, df_p = v_dir / "before_after.png", v_dir / "difference.png"
    ok_ba = bool(p1 and p2 and make_before_after_png(p1, p2, ba_p, dpi=dpi, diff_out=df_p))
    ds = diff_svgs(v1_p, v2_p)
    print(f"COMPARE_OK ok={ok_ba} added={len(ds['added'])} removed={len(ds['removed'])} changed={len(ds['changed'])} unchanged={ds['unchanged_count']} before_after={ba_p} diff={df_p} elapsed={time.monotonic() - t0:.1f}s{_budget_tag(wk_d)}")
    return 0 if ok_ba else 1


def cmd_selftest(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    disabled = _parse_disabled_routes(args.disable_route)
    res = run_selfcheck(disabled_routes=disabled, test_export_fallback=bool(args.test_export or disabled))
    for pr in res["probes"]:
        tag = "PASS" if pr["caught"] else "FAIL"
        print(f"  [{tag}] {pr['name']} ({pr['check']}): {pr['detail']}")
    if res.get("export_probe"):
        ep = res["export_probe"]
        print(f"  EXPORT_PROBE ok={ep['ok']} routes={ep['routes']}")
    elapsed = time.monotonic() - t0
    if res["ok"]:
        print(f"SELFTEST_OK ok=True {res['passed']}/{res['total']} version={__version__} elapsed={elapsed:.2f}s")
        return 0
    print(f"SELFTEST_FAIL ok=False {res['passed']}/{res['total']} elapsed={elapsed:.2f}s")
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fig.py", description=f"figkit {__version__} scientific figure CLI")
    p.add_argument("--version", action="version", version=f"figkit {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def _add_io(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--input", default=None, help="Input directory (default /input)")
        sp.add_argument("--work", default=None, help="Working directory (default /app/work)")
        sp.add_argument("--out", default=None, help="Output directory (default /app/output)")

    def _add_ex(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--no-export", action="store_true", help="Skip PNG/PDF export")
        sp.add_argument("--disable-route", action="append", default=[], help="Disable export route(s) for testing")
        sp.add_argument("--width-mm", type=float, default=None, help="Override target width in mm")
        sp.add_argument("--dpi", type=int, default=None, help="Override PNG DPI")

    s_scan = sub.add_parser("scan", help="Scan /input materials, build evidence_units.json, brief.md, and starter script")
    _add_io(s_scan)
    s_scan.set_defaults(func=cmd_scan)

    s_find = sub.add_parser("find", help="Search evidence_units.json by keywords")
    _add_io(s_find)
    s_find.add_argument("query", nargs="+", help="Search keywords")
    s_find.add_argument("--top", type=int, default=12, help="Max results")
    s_find.set_defaults(func=cmd_find)

    s_ver = sub.add_parser("verify", help="Export, DOM-audit, verify, and record any SVG + optional claims/manifest/script")
    _add_io(s_ver)
    _add_ex(s_ver)
    s_ver.add_argument("svg", nargs="?", default=None, help="Path to figure.svg (default <out>/figure.svg)")
    s_ver.add_argument("--claims", default=None, help="Path to claims.json")
    s_ver.add_argument("--manifest", default=None, help="Path to plot_manifest.json")
    s_ver.add_argument("--script", default=None, help="Path to draw_figure.py for v2_data_update propagation")
    s_ver.add_argument("--run-selfcheck", action="store_true", help="Embed in-run selfcheck summary into result.json (enabled by default)")
    s_ver.add_argument("--no-selfcheck", action="store_true", help="Skip default in-run selfcheck")
    s_ver.set_defaults(func=cmd_verify)

    s_pat = sub.add_parser("patch", help="Byte-preserving patch of a provided SVG followed by full verification")
    _add_io(s_pat)
    _add_ex(s_pat)
    s_pat.add_argument("patch_file", nargs="?", default=None, help="Path to patch.txt (default <work>/patch.txt)")
    s_pat.add_argument("--svg", default=None, help="Explicit path to original provided SVG")
    s_pat.set_defaults(func=cmd_patch)

    s_bld = sub.add_parser("build", help="Emergency/compatibility ledger.txt -> svgkit builder + full verification")
    _add_io(s_bld)
    _add_ex(s_bld)
    s_bld.add_argument("ledger_file", nargs="?", default=None, help="Path to ledger.txt (default <work>/ledger.txt)")
    s_bld.set_defaults(func=cmd_build)

    s_chk = sub.add_parser("check", help="Re-verify live /app/output/figure.svg on disk")
    _add_io(s_chk)
    _add_ex(s_chk)
    s_chk.add_argument("--svg", default=None, help="Explicit SVG path (default <out>/figure.svg)")
    s_chk.add_argument("--claims", default=None, help="Explicit claims.json path")
    s_chk.add_argument("--script", default=None, help="Explicit draw_figure.py path")
    s_chk.set_defaults(func=cmd_check)

    s_cmp = sub.add_parser("compare", help="Generate before_after.png and difference.png comparing two SVGs")
    _add_io(s_cmp)
    s_cmp.add_argument("v1_svg", help="Baseline / v1 SVG path")
    s_cmp.add_argument("v2_svg", help="Edited / v2 SVG path")
    s_cmp.add_argument("--out-dir", default=None, help="Directory for before_after.png & difference.png (default <out>/versions)")
    s_cmp.add_argument("--dpi", type=int, default=180, help="Comparison PNG DPI")
    s_cmp.add_argument("--disable-route", action="append", default=[], help="Disable export route(s)")
    s_cmp.set_defaults(func=cmd_compare)

    s_st = sub.add_parser("selftest", help="Run fast 16-defect verification selfcheck")
    s_st.add_argument("--disable-route", action="append", default=[], help="Disable export route(s)")
    s_st.add_argument("--test-export", action="store_true", help="Also verify PNG/PDF export fallback")
    s_st.set_defaults(func=cmd_selftest)

    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SystemExit:
        raise
    except Exception as exc:
        if os.environ.get("FIG_DEBUG"):
            raise
        print(f"ERROR: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

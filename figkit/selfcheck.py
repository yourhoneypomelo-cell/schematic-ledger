"""Fast (<3s) 15-defect verification self-check suite for figkit v1.0.0."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .dom_audit import audit_svg_dom, build_ve6_dom_check
from .export import export_figure
from .patch import apply_svg_patch, parse_patch_text
from .svgkit import Canvas
from .verify import verify_figure


def _make_case_env(root: Path, units: list[dict[str, Any]], wo: Optional[dict[str, Any]] = None) -> tuple[Path, Path, Path]:
    in_d, wk_d, out_d = root / "in", root / "work", root / "out"
    in_d.mkdir(parents=True, exist_ok=True)
    wk_d.mkdir(parents=True, exist_ok=True)
    out_d.mkdir(parents=True, exist_ok=True)
    (in_d / "case.json").write_text(json.dumps({"case_id": "SELFTEST"}, indent=2), encoding="utf-8")
    if wo is not None:
        (in_d / "figure-workorder.json").write_text(json.dumps(wo, ensure_ascii=False, indent=2), encoding="utf-8")
    (wk_d / "evidence_units.json").write_text(json.dumps({"units": units}, ensure_ascii=False, indent=2), encoding="utf-8")
    return in_d, wk_d, out_d


def _verdict_of(res: dict[str, Any], cid: str) -> str:
    for c in res.get("checks") or []:
        if c.get("id") == cid:
            return str(c.get("verdict") or "")
    return ""


def _build_two_node_svg(
    out_svg: Path,
    *,
    a_lbl: str = "Kinase A",
    b_lbl: str = "Factor B",
    op: str = "->",
    elbl: str = "activates",
    basis: str = "direct",
    why: str = "",
    sources: str = "T1",
    extra_text: str = "",
    calc: Optional[tuple[str, str, float, float, float]] = None,
    dashed_override: Optional[bool] = None,
) -> Path:
    cv = Canvas(160.0, 75.0, title="Selfcheck Figure", kind="mechanism")
    cv.node("A", a_lbl, 20.0, 38.0, 120.0, 34.0, kind="kinase", sources=sources)
    cv.node("B", b_lbl, 220.0, 38.0, 120.0, 34.0, kind="tf", sources=sources)
    cv.arrow("A", "B", op=op, label=elbl, basis=basis, why=why, dashed=dashed_override, sources=sources)
    if extra_text:
        cv.text(extra_text, 20.0, 95.0, tid="extra-note")
    if calc is not None:
        cv.add_calc(calc[0], calc[1], calc[2], calc[3], calc[4], sources)
    cv.legend(20.0, 118.0)
    cv.save(out_svg)
    return out_svg


def run_selfcheck(*, disabled_routes: Optional[set[str]] = None, test_export_fallback: bool = False) -> dict[str, Any]:
    """Run 15 injected-defect probes + 1 clean positive control against verify.py."""
    t0 = time.monotonic()
    results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="figkit_sc_") as td:
        base = Path(td)

        def _rec(name: str, expected_id: str, passed: bool, detail: str) -> None:
            results.append({"name": name, "check": expected_id, "caught": bool(passed), "detail": detail[:160]})

        # 0. Positive clean control (must have 0 failed checks)
        in0, wk0, out0 = _make_case_env(base / "d00", [{"id": "T1", "text": "Kinase A activates Factor B at 2.15 eV."}])
        s0 = _build_two_node_svg(out0 / "figure.svg", extra_text="Barrier 2.15 eV")
        r0 = verify_figure(s0, input_dir=in0, work_dir=wk0, out_dir=out0, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("clean_positive_control", "ALL", len(r0["failed_checks"]) == 0, f"failed={[c['id'] for c in r0['failed_checks']]}")

        # 1. Wrong polarity (-> where source inhibits)
        in1, wk1, out1 = _make_case_env(base / "d01", [{"id": "T1", "text": "Kinase A inhibits Factor B directly."}])
        s1 = _build_two_node_svg(out1 / "figure.svg", op="->", elbl="inhibits")
        r1 = verify_figure(s1, input_dir=in1, work_dir=wk1, out_dir=out1, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("wrong_polarity_arrow", "JD1", _verdict_of(r1, "JD1") == "fail", next((c["observed"] for c in r1["checks"] if c["id"] == "JD1"), ""))

        # 2. English passive-voice direction reversal
        in2, wk2, out2 = _make_case_env(base / "d02", [{"id": "T1", "text": "Kinase A is activated by Factor B."}])
        s2 = _build_two_node_svg(out2 / "figure.svg", op="->", elbl="activates")
        r2 = verify_figure(s2, input_dir=in2, work_dir=wk2, out_dir=out2, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("passive_direction_reversal", "JD1", _verdict_of(r2, "JD1") == "fail", next((c["observed"] for c in r2["checks"] if c["id"] == "JD1"), ""))

        # 3. Chinese passive-voice direction reversal (被/由/受)
        in3, wk3, out3 = _make_case_env(base / "d03", [{"id": "T1", "text": "蛋白A被蛋白B激活并诱导表达。"}])
        s3 = _build_two_node_svg(out3 / "figure.svg", a_lbl="蛋白A", b_lbl="蛋白B", op="->", elbl="激活")
        r3 = verify_figure(s3, input_dir=in3, work_dir=wk3, out_dir=out3, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("chinese_passive_reversal", "JD1", _verdict_of(r3, "JD1") == "fail", next((c["observed"] for c in r3["checks"] if c["id"] == "JD1"), ""))

        # 4. LOF double-negation inversion (knockout of A increases B => A -| B, not A -> B)
        in4, wk4, out4 = _make_case_env(base / "d04", [{"id": "T1", "text": "Knockout of Kinase A increases Factor B expression."}])
        s4 = _build_two_node_svg(out4 / "figure.svg", op="->", elbl="promotes", basis="perturbation")
        r4 = verify_figure(s4, input_dir=in4, work_dir=wk4, out_dir=out4, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("lof_double_negation", "JD1", _verdict_of(r4, "JD1") == "fail", next((c["observed"] for c in r4["checks"] if c["id"] == "JD1"), ""))

        # 5. Perturbation-target mismatch
        in5, wk5, out5 = _make_case_env(base / "d05", [{"id": "T1", "text": "Deletion of Factor X suppresses Factor B signaling."}])
        s5 = _build_two_node_svg(out5 / "figure.svg", op="->", elbl="activates", basis="perturbation")
        r5 = verify_figure(s5, input_dir=in5, work_dir=wk5, out_dir=out5, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("perturbation_target_mismatch", "JD1", _verdict_of(r5, "JD1") == "fail", next((c["observed"] for c in r5["checks"] if c["id"] == "JD1"), ""))

        # 6. Negated relation asserted as active
        in6, wk6, out6 = _make_case_env(base / "d06", [{"id": "T1", "text": "Kinase A did not activate Factor B in vitro."}])
        s6 = _build_two_node_svg(out6 / "figure.svg", op="->", elbl="activates")
        r6 = verify_figure(s6, input_dir=in6, work_dir=wk6, out_dir=out6, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("negated_relation", "JD1", _verdict_of(r6, "JD1") == "fail", next((c["observed"] for c in r6["checks"] if c["id"] == "JD1"), ""))

        # 7. Containment drawn as edge instead of nested compartment
        in7, wk7, out7 = _make_case_env(base / "d07", [{"id": "T1", "text": "Kinase A is located in Nucleus."}])
        s7 = _build_two_node_svg(out7 / "figure.svg", b_lbl="Nucleus", op="->", elbl="located in")
        r7 = verify_figure(s7, input_dir=in7, work_dir=wk7, out_dir=out7, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("containment_as_edge", "RL1", _verdict_of(r7, "RL1") == "fail", next((c["observed"] for c in r7["checks"] if c["id"] == "RL1"), ""))

        # 8. Hedged relation rendered solid (dasharray stripped)
        in8, wk8, out8 = _make_case_env(base / "d08", [{"id": "T1", "text": "Kinase A may regulate Factor B."}])
        s8 = _build_two_node_svg(out8 / "figure.svg", op="->", elbl="may regulate", basis="hedged", dashed_override=False)
        r8 = verify_figure(s8, input_dir=in8, work_dir=wk8, out_dir=out8, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("hedged_solid_mismatch", "RL1", _verdict_of(r8, "RL1") == "fail", next((c["observed"] for c in r8["checks"] if c["id"] == "RL1"), ""))

        # 9. Unknown citation ID
        in9, wk9, out9 = _make_case_env(base / "d09", [{"id": "T1", "text": "Kinase A activates Factor B."}])
        s9 = _build_two_node_svg(out9 / "figure.svg", sources="T999")
        r9 = verify_figure(s9, input_dir=in9, work_dir=wk9, out_dir=out9, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("unknown_citation_id", "PR1", _verdict_of(r9, "PR1") == "fail", next((c["observed"] for c in r9["checks"] if c["id"] == "PR1"), ""))

        # 10. Ungrounded quantitative measurement in SVG
        in10, wk10, out10 = _make_case_env(base / "d10", [{"id": "T1", "text": "Kinase A activates Factor B at 2.15 eV."}])
        s10 = _build_two_node_svg(out10 / "figure.svg", extra_text="Hallucinated 99.9 eV")
        r10 = verify_figure(s10, input_dir=in10, work_dir=wk10, out_dir=out10, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("ungrounded_quantity", "PR2", _verdict_of(r10, "PR2") == "fail", next((c["observed"] for c in r10["checks"] if c["id"] == "PR2"), ""))

        # 11. Missing required element & broken causal chain in workorder
        in11, wk11, out11 = _make_case_env(
            base / "d11",
            [{"id": "T1", "text": "Kinase A activates Factor B leading to Target C."}],
            wo={"required_elements": ["Kinase A", "Target C"], "causal_chains": ["Kinase A -> Factor B -> Target C"]},
        )
        s11 = _build_two_node_svg(out11 / "figure.svg")
        r11 = verify_figure(s11, input_dir=in11, work_dir=wk11, out_dir=out11, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("missing_chain_element", "CP1", _verdict_of(r11, "CP1") == "fail", next((c["observed"] for c in r11["checks"] if c["id"] == "CP1"), ""))

        # 12. Wrong data value & mismatched paired error column
        in12, wk12, out12 = _make_case_env(base / "d12", [{"id": "D1", "text": "Synthetic benchmark data table"}])
        (in12 / "data.csv").write_text("Sample,MetricA_mean,MetricA_sd,MetricB_sd\nMatA,40.0,1.2,5.0\nMatA/30B,82.5,2.1,9.5\n", encoding="utf-8")
        s12 = _build_two_node_svg(out12 / "figure.svg", sources="D1")
        pm12 = {
            "schema": "plot_manifest.v1",
            "panels": [{
                "panel_id": "b", "file": str(in12 / "data.csv"), "file_name": "data.csv",
                "key_col": "Sample", "val_cols": ["MetricA_mean"], "err_col": "MetricB_sd",
                "marks": [{"gid": "m1", "key": "MatA/30B", "col": "MetricA_mean", "row_num": 2, "value": 40.0, "err": 9.5}],
            }],
        }
        (wk12 / "plot_manifest.json").write_text(json.dumps(pm12), encoding="utf-8")
        r12 = verify_figure(s12, input_dir=in12, work_dir=wk12, out_dir=out12, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("wrong_data_and_err_col", "DT1", _verdict_of(r12, "DT1") == "fail", next((c["observed"] for c in r12["checks"] if c["id"] == "DT1"), ""))

        # 13. Wrong Decimal calc arithmetic
        in13, wk13, out13 = _make_case_env(base / "d13", [{"id": "T1", "text": "Shift from 2.15 eV to 2.75 eV."}])
        s13 = _build_two_node_svg(out13 / "figure.svg", extra_text="Delta = 0.99 eV", calc=("c1", "diff", 2.75, 2.15, 0.99))
        r13 = verify_figure(s13, input_dir=in13, work_dir=wk13, out_dir=out13, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("wrong_calc_arithmetic", "DT1", _verdict_of(r13, "DT1") == "fail", next((c["observed"] for c in r13["checks"] if c["id"] == "DT1"), ""))

        # 14. Protected-ID C14N mutation & unmet required edit
        in14, wk14, out14 = _make_case_env(
            base / "d14",
            [{"id": "S1", "text": "Provided SVG"}],
            wo={"protected_ids": ["t_prot"], "required_edits": [{"id": "t_edit", "op": "set", "text": "Updated Label"}]},
        )
        orig14 = in14 / "orig.svg"
        orig14.write_text(
            '<?xml version="1.0" encoding="UTF-8"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80">'
            '<text id="t_prot" x="10" y="30">Keep Me</text><text id="t_edit" x="10" y="60">Old Label</text></svg>',
            encoding="utf-8",
        )
        bad14 = out14 / "figure.svg"
        bad14.write_text(
            '<?xml version="1.0" encoding="UTF-8"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80">'
            '<text id="t_prot" x="10" y="30">MUTATED</text><text id="t_edit" x="10" y="60">Old Label</text></svg>',
            encoding="utf-8",
        )
        r14 = verify_figure(bad14, input_dir=in14, work_dir=wk14, out_dir=out14, mode="patch", original_svg_path=orig14, no_export=True, disabled_routes={"chromium"}, write_records=False)
        _rec("protected_c14n_and_unmet_edit", "ED1", _verdict_of(r14, "ED1") == "fail", next((c["observed"] for c in r14["checks"] if c["id"] == "ED1"), ""))

        # 15. Broken SVG marker url(#missing_mk) & duplicate ID
        in15, wk15, out15 = _make_case_env(base / "d15", [{"id": "T1", "text": "Broken marker test"}])
        bad15 = out15 / "figure.svg"
        bad15.write_text(
            '<?xml version="1.0" encoding="UTF-8"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80">'
            '<line id="dup" x1="10" y1="20" x2="100" y2="20" stroke="#000" marker-end="url(#missing_mk)"/>'
            '<text id="dup" x="10" y="50">Label</text></svg>',
            encoding="utf-8",
        )
        r15 = verify_figure(bad15, input_dir=in15, work_dir=wk15, out_dir=out15, no_export=True, disabled_routes={"chromium"}, write_records=False)
        caught15 = (_verdict_of(r15, "LY1") == "fail") and (_verdict_of(r15, "EX1") == "fail")
        _rec("broken_marker_and_dup_id", "LY1+EX1", caught15, f"LY1={_verdict_of(r15,'LY1')} EX1={_verdict_of(r15,'EX1')}")

        # Optional fallback export probe
        export_probe: Optional[dict[str, Any]] = None
        if test_export_fallback:
            ex_dir = base / "ex_probe"
            ex_dir.mkdir(parents=True, exist_ok=True)
            b_ex = export_figure(s0, ex_dir, formats=["png", "pdf"], dpi=150, target_width_mm=160.0, disabled_routes=disabled_routes)
            export_probe = {
                "ok": bool(b_ex.path_of("png") and b_ex.path_of("pdf")),
                "routes": {it.fmt: it.route for it in b_ex.items.values()},
            }

    passed_n = sum(1 for r in results if r["caught"])
    total_n = len(results)
    out = {
        "ok": passed_n == total_n and (export_probe["ok"] if export_probe is not None else True),
        "passed": passed_n,
        "total": total_n,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "probes": results,
    }
    if export_probe is not None:
        out["export_probe"] = export_probe
    return out


run_inrun_selfcheck = run_selfcheck

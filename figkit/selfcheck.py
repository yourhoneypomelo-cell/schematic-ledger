"""Fast in-run 20-defect self-check (`fig.py check`) and package self-test (`fig.py selftest`) (W8 / T19, AC6, DF7, D13).

Runs strictly without emitting self-scores: injects 20 representative defects spanning provenance,
judgement, domain typing, geometric read-back, layout, data binding/error-bar pairing/propagation,
derived arithmetic, byte-preserving patching, and export compliance into a tiny synthetic figure in a
temporary directory and records the exact check IDs and verdicts observed in the live sandbox (< 10 s).
"""
from __future__ import annotations

import copy
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .data import build_data_panels, run_propagation_proof, verify_data_svg, verify_derived_values
from .evidence import audit_ledger_evidence
from .export import encode_rgb_png, export_figure
from .ingest import EvidenceUnit
from .layout import Rect, _compute_metrics, layout_figure
from .ledger import parse_ledger_text
from .measure import build_compliance_checks, measure_pdf, measure_png, measure_svg
from .patch import apply_svg_patch, parse_patch_text
from .svgin import readback_generated_svg
from .svgout import write_svg


def run_inrun_selfcheck(tmp_root: Optional[Path] = None) -> dict[str, Any]:
    """Inject 20 defects into a tiny synthetic figure and verify every check fires `fail` (< 10 s)."""
    t0 = time.time()
    ctx = tempfile.TemporaryDirectory(dir=str(tmp_root) if tmp_root else None)
    try:
        td = Path(ctx.name)
        units = [
            EvidenceUnit(id="A:p1.s1", source_file="syn.pdf", kind="pdf", locator="p1.s1", text="Alpha inhibits Beta at 10 mA in cells.", page=1),
            EvidenceUnit(id="A:p1.s2", source_file="syn.pdf", kind="pdf", locator="p1.s2", text="Gamma is activated by Beta with 20% yield in the nucleus.", page=1),
            EvidenceUnit(id="A:p1.s3", source_file="syn.pdf", kind="pdf", locator="p1.s3", text="Alpha is located in the nucleus.", page=1),
            EvidenceUnit(id="A:p1.s4", source_file="syn.pdf", kind="pdf", locator="p1.s4", text="Alpha does not activate Beta in quiescent cells.", page=1),
            EvidenceUnit(id="A:p1.s5", source_file="syn.pdf", kind="pdf", locator="p1.s5", text="Delta knockout raised Beta levels in assay.", page=1),
            EvidenceUnit(id="A:p1.s6", source_file="syn.pdf", kind="pdf", locator="p1.s6", text="TiO2 active site catalyzes substrate conversion.", page=1),
            EvidenceUnit(id="B:r1", source_file="syn.csv", kind="table", locator="r1", text="cat=A val=10", page=0),
            EvidenceUnit(id="B:r2", source_file="syn.csv", kind="table", locator="r2", text="cat=B val=20", page=0),
        ]
        (td / "syn.csv").write_text("cat,val\nA,10\nB,20\n", encoding="utf-8")
        (td / "syn_pair.csv").write_text("cat,Alpha_val,err_Alpha,Beta_val,err_Beta\nS1,10,1.0,20,2.5\nS2,15,1.5,25,3.0\n", encoding="utf-8")

        ledger = parse_ledger_text(
            "\n".join([
                'figure kind=mechanism size=single title="Self-Check" scale=none',
                'group nuc "Nucleus" at=1,1-3 @A:p1.s3',
                'node a "Alpha" in=nuc at=1,1 @A:p1.s1',
                'node b "Beta" in=nuc at=1,2 @A:p1.s1',
                'node g "Gamma" in=nuc at=1,3 @A:p1.s2',
                'edge a -| b verb="inhibits" @A:p1.s1',
                'edge b -> g verb="activated" @A:p1.s2',
                'data B file="syn.csv" key=cat value=val unit="a.u."',
                'panel b chart=bar data=B x=cat y=val unit="a.u." @B:r1,B:r2',
                'caption "Synthetic self-check figure. Not to scale." @A:p1.s1',
            ])
        )
        layout = layout_figure(ledger)
        extras, bound, _ = build_data_panels(layout, input_dir=td, work_dir=td)
        clean_svg = td / "clean.svg"
        write_svg(layout, clean_svg, extra_panel_svgs=extras)
        clean_text = clean_svg.read_text(encoding="utf-8")

        # Fast baseline check using PyMuPDF / matplotlib / fallback (avoids Chromium launch latency inside check)
        clean_audit = audit_ledger_evidence(ledger, units)
        clean_rb = readback_generated_svg(clean_svg, ledger)
        clean_dt = verify_data_svg(clean_text, bound)
        clean_svg_info = measure_svg(clean_svg)
        clean_exp = export_figure(
            clean_svg, td / "clean_out", layout=layout, bound_panels=bound,
            formats=["png", "pdf"], dpi=300, disabled_routes={"chromium"},
        )
        clean_png_p = clean_exp.path_of("png")
        clean_pdf_p = clean_exp.path_of("pdf")
        clean_meas, _ = build_compliance_checks(
            svg_info=clean_svg_info,
            png_info=measure_png(clean_png_p, layout=layout, target_dpi=300) if clean_png_p else None,
            pdf_info=measure_pdf(clean_pdf_p) if clean_pdf_p else None,
            layout=layout,
            requested_formats=["svg", "png", "pdf"],
            target_dpi=300,
            format_paths={k: v for k, v in (("svg", clean_svg), ("png", clean_png_p), ("pdf", clean_pdf_p)) if v},
        )
        base_v = {c["id"]: c["verdict"] for c in (clean_audit.compliance_checks + clean_rb["checks"] + clean_dt + clean_meas)}
        clean_ok = all(base_v.get(cid) == "pass" for cid in ("JD2", "JD3", "RL2", "RL3", "RL4", "LY1", "LY2", "DT1", "DT3", "ED4"))

        results: list[dict[str, Any]] = []

        def rec(defect: str, check_ids: list[str], observed_map: dict[str, str]) -> None:
            obs = {cid: observed_map.get(cid, "missing") for cid in check_ids}
            matched = all(v == "fail" for v in obs.values())
            results.append({
                "defect": defect,
                "checks": check_ids,
                "expected": "fail",
                "observed": obs,
                "matched": matched,
            })

        # 1. Inverted sign -> JD2 + RL4
        l_inv = parse_ledger_text('figure kind=mechanism title="D1"\nnode a "Alpha" @A:p1.s1\nnode b "Beta" @A:p1.s1\nedge a -> b verb="inhibits" @A:p1.s1')
        v_d1 = {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_inv, units).compliance_checks}
        svg_d1 = td / "d1.svg"
        svg_d1.write_text(
            re.sub(
                r'(<g id="rel-e1"[^>]*>.*?)(<line [^>]+/>)(.*?</g>)',
                r'\1<polygon points="100,100 92,96 92,104" fill="#0F766E"/>\3',
                clean_text, count=1, flags=re.S,
            ),
            encoding="utf-8",
        )
        v_d1.update({c["id"]: c["verdict"] for c in readback_generated_svg(svg_d1, ledger)["checks"]})
        rec("inverted_sign", ["JD2", "RL4"], v_d1)

        # 2. Reversed direction -> JD3 + RL3
        l_rev = parse_ledger_text('figure kind=mechanism title="D2"\nnode b "Beta" @A:p1.s2\nnode g "Gamma" @A:p1.s2\nedge g -> b verb="activated" @A:p1.s2')
        v_d2 = {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_rev, units).compliance_checks}
        m_e2_poly = re.search(r'(<g id="rel-e2"[^>]*>.*?<polyline[^>]*\bpoints=")([^"]+)(")', clean_text, flags=re.S)
        m_e2_path = None if m_e2_poly else re.search(r'(<g id="rel-e2"[^>]*>.*?<path[^>]*\bid="line-rel-e2"[^>]*\bd=")([^"]+)(")', clean_text, flags=re.S)
        svg_d2 = td / "d2.svg"
        if m_e2_poly:
            coords = re.findall(r"[-0-9.]+,[-0-9.]+", m_e2_poly.group(2))
            svg_d2.write_text(clean_text[: m_e2_poly.start(2)] + " ".join(reversed(coords)) + clean_text[m_e2_poly.end(2) :], encoding="utf-8")
            v_d2.update({c["id"]: c["verdict"] for c in readback_generated_svg(svg_d2, ledger)["checks"]})
        elif m_e2_path:
            coords = re.findall(r"[-0-9.]+,[-0-9.]+", m_e2_path.group(2))
            rev_d = f"M {coords[-1]} L {coords[0]}" if len(coords) >= 2 else "M 0.00,0.00 L 5.00,5.00"
            svg_d2.write_text(clean_text[: m_e2_path.start(2)] + rev_d + clean_text[m_e2_path.end(2) :], encoding="utf-8")
            v_d2.update({c["id"]: c["verdict"] for c in readback_generated_svg(svg_d2, ledger)["checks"]})
        rec("reversed_direction", ["JD3", "RL3"], v_d2)

        # 3. Containment as edge -> RL2
        l_cont = parse_ledger_text('figure kind=mechanism title="D3"\nnode a "Alpha" @A:p1.s3\nnode n "Nucleus" @A:p1.s3\nedge a -- n verb="located in" @A:p1.s3')
        rec("containment_as_edge", ["RL2"], {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_cont, units).compliance_checks})

        # 4. Arrow ending off target -> RL3
        svg_d4 = td / "d4.svg"
        if m_e2_poly:
            svg_d4.write_text(clean_text[: m_e2_poly.start(2)] + "0.00,0.00 5.00,5.00" + clean_text[m_e2_poly.end(2) :], encoding="utf-8")
            v_d4 = {c["id"]: c["verdict"] for c in readback_generated_svg(svg_d4, ledger)["checks"]}
        elif m_e2_path:
            svg_d4.write_text(clean_text[: m_e2_path.start(2)] + "M 0.00,0.00 L 5.00,5.00" + clean_text[m_e2_path.end(2) :], encoding="utf-8")
            v_d4 = {c["id"]: c["verdict"] for c in readback_generated_svg(svg_d4, ledger)["checks"]}
        else:
            v_d4 = {}
        rec("arrow_off_target", ["RL3"], v_d4)

        # 5. Node overlap -> LY1
        lay_ov = copy.deepcopy(layout)
        lay_ov.nodes[1].rect = Rect(lay_ov.nodes[0].rect.x + 2.0, lay_ov.nodes[0].rect.y + 2.0, lay_ov.nodes[1].rect.w, lay_ov.nodes[1].rect.h)
        lay_ov.metrics = _compute_metrics(lay_ov.width_pt, lay_ov.height_pt, lay_ov.nodes, lay_ov.groups, lay_ov.edges, 10.0, 7.0, 7.0)
        c_d5, _ = build_compliance_checks(svg_info=clean_svg_info, png_info=None, pdf_info=None, layout=lay_ov, requested_formats=["svg"], format_paths={"svg": clean_svg})
        rec("node_overlap", ["LY1"], {c["id"]: c["verdict"] for c in c_d5})

        # 6. Text overflow -> LY2
        lay_to = copy.deepcopy(layout)
        lay_to.nodes[0].lines = ["SuperLongUnwrappedLabelExceedingNodeWidthByLargeMargin"]
        lay_to.metrics = _compute_metrics(lay_to.width_pt, lay_to.height_pt, lay_to.nodes, lay_to.groups, lay_to.edges, 10.0, 7.0, 7.0)
        c_d6, _ = build_compliance_checks(svg_info=clean_svg_info, png_info=None, pdf_info=None, layout=lay_to, requested_formats=["svg"], format_paths={"svg": clean_svg})
        rec("text_overflow", ["LY2"], {c["id"]: c["verdict"] for c in c_d6})

        # 7. Legend and data mismatch -> DT1
        mut_dt1 = clean_text.replace('data-category="A"', 'data-category="WRONG"', 1)
        rec("legend_data_mismatch", ["DT1"], {c["id"]: c["verdict"] for c in verify_data_svg(mut_dt1, bound)})

        # 8. Colour count mismatch -> DT3
        cols = sorted(set(bound[0].color_map.values()))
        mut_dt3 = clean_text.replace(cols[1], cols[0]) if len(cols) >= 2 else clean_text
        rec("color_count_mismatch", ["DT3"], {c["id"]: c["verdict"] for c in verify_data_svg(mut_dt3, bound)})

        # 9. Raster-only output -> ED4
        svg_d9 = td / "d9.svg"
        svg_d9.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="90mm" height="60mm"><image id="i1" href="x.png" width="90" height="60"/></svg>\n', encoding="utf-8")
        c_d9, _ = build_compliance_checks(svg_info=measure_svg(svg_d9), png_info=None, pdf_info=None, requested_formats=["svg"], format_paths={"svg": svg_d9})
        rec("raster_only_output", ["ED4"], {c["id"]: c["verdict"] for c in c_d9})

        # 10. Font not embedded -> EX4 (disable all external renderers incl. chromium_cli & svg_tools so stdlib fallback runs on Linux!)
        fb_pdf = export_figure(
            clean_svg,
            td / "d10",
            layout=layout,
            formats=["pdf"],
            disabled_routes={"chromium", "chromium_cli", "pymupdf", "svg_tools", "matplotlib"},
        )
        c_d10, _ = build_compliance_checks(svg_info=clean_svg_info, png_info=None, pdf_info=measure_pdf(fb_pdf.items["pdf"].path), layout=layout, requested_formats=["svg", "pdf"], format_paths={"svg": clean_svg, "pdf": fb_pdf.items["pdf"].path})
        rec("font_not_embedded", ["EX4"], {c["id"]: c["verdict"] for c in c_d10})

        # 11. Low DPI -> EX1
        low_png = td / "d11.png"
        low_png.write_bytes(encode_rgb_png(100, 70, bytes([30] * (100 * 70 * 3)), dpi=72))
        c_d11, _ = build_compliance_checks(svg_info=clean_svg_info, png_info=measure_png(low_png, layout=layout, target_dpi=300, pure_python=True), pdf_info=None, layout=layout, requested_formats=["svg", "png"], target_dpi=300, format_paths={"svg": clean_svg, "png": low_png})
        rec("low_dpi", ["EX1"], {c["id"]: c["verdict"] for c in c_d11})

        # 12. Blank PNG -> EX2
        blank_png = td / "d12.png"
        bw, bh = 360, 240
        blank_png.write_bytes(encode_rgb_png(bw, bh, bytes([255] * (bw * bh * 3)), dpi=300))
        c_d12, _ = build_compliance_checks(svg_info=clean_svg_info, png_info=measure_png(blank_png, layout=layout, target_dpi=300, pure_python=True), pdf_info=None, layout=layout, requested_formats=["svg", "png"], target_dpi=300, format_paths={"svg": clean_svg, "png": blank_png})
        rec("blank_png", ["EX2"], {c["id"]: c["verdict"] for c in c_d12})

        # 13. Swapped condition-value pairing across separate sentences -> PR5
        l_d13 = parse_ledger_text('figure kind=mechanism title="D13"\nnode a "Alpha (10 mA, 20%)" @A:p1.s1,A:p1.s2')
        rec("swapped_condition_pr5", ["PR5"], {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_d13, units).compliance_checks})

        # 14. Negated verb drawn on positive arrow -> JD4
        l_d14 = parse_ledger_text('figure kind=mechanism title="D14"\nnode a "Alpha" @A:p1.s4\nnode b "Beta" @A:p1.s4\nedge a -> b verb="does not activate" @A:p1.s4')
        rec("negated_verb_positive_arrow", ["JD4"], {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_d14, units).compliance_checks})

        # 15. Perturbation-target mismatch (cited sentence perturbs Delta, not Alpha) -> JD6
        l_d15 = parse_ledger_text('figure kind=mechanism title="D15"\nnode a "Alpha" @A:p1.s1\nnode b "Beta" @A:p1.s5\nedge a -| b verb="raised" basis=perturbation why="Delta knockout raised Beta levels" @A:p1.s5')
        rec("perturbation_target_mismatch", ["JD6"], {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_d15, units).compliance_checks})

        # 16. Inorganic metal site tagged as biological protein -> NT1
        l_d16 = parse_ledger_text('figure kind=mechanism title="D16"\nnode m "TiO2 Active Site" type=protein @A:p1.s6')
        rec("inorganic_protein_type_mismatch", ["NT1"], {c["id"]: c["verdict"] for c in audit_ledger_evidence(l_d16, units).compliance_checks})

        # 17. Swapped paired error column across series -> DT4
        l_d17 = parse_ledger_text(
            'figure kind=mechanism title="D17"\n'
            'data P file="syn_pair.csv" key=cat value=Alpha_val err=err_Beta unit="a.u."\n'
            'panel b chart=bar data=P x=cat y=Alpha_val err=err_Beta unit="a.u." @B:r1,B:r2'
        )
        lay_d17 = layout_figure(l_d17)
        ext_d17, bnd_d17, _ = build_data_panels(lay_d17, input_dir=td, work_dir=td)
        svg_d17 = td / "d17.svg"
        write_svg(lay_d17, svg_d17, extra_panel_svgs=ext_d17)
        rec("paired_error_column_swap", ["DT4"], {c["id"]: c["verdict"] for c in verify_data_svg(svg_d17.read_text(encoding="utf-8"), bnd_d17)})

        # 18. Single-cell data propagation targeting non-existent row key -> DT5
        dt5_d18 = run_propagation_proof(ledger, input_dir=td, work_dir=td, row_key="NONEXISTENT_ROW")
        rec("single_cell_propagation_row_miss", ["DT5"], {dt5_d18["id"]: dt5_d18["verdict"]})

        # 19. Derived arithmetic mismatch -> DT6
        l_d19 = parse_ledger_text('figure kind=mechanism title="D19"\ncalc c1 op=ratio a=20 b=10 value=5.0 @B:r1,B:r2')
        dt6_d19, _ = verify_derived_values(l_d19, {u.id: u for u in units}, {})
        rec("derived_calc_mismatch", ["DT6"], {dt6_d19["id"]: dt6_d19["verdict"]})

        # 20. Protected SVG element mutation attempt -> VE1
        orig_d20 = td / "d20_orig.svg"
        orig_d20.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"><text id="p1" x="5" y="20">Keep</text></svg>\n', encoding="utf-8")
        ops_d20, _ = parse_patch_text('protect p1\nset p1 old="Keep" new="Tampered" @W:/required_edits\n')
        pres_d20 = apply_svg_patch(orig_d20, ops_d20)
        rec("protected_svg_id_refusal", ["VE1"], {c["id"]: c["verdict"] for c in pres_d20.compliance_checks})

        detected = sum(1 for r in results if r["matched"])
        return {
            "executed": True,
            "elapsed_s": round(time.time() - t0, 2),
            "clean_baseline_ok": clean_ok,
            "defects_tested": len(results),
            "defects_detected": detected,
            "all_detected": detected == len(results),
            "results": results,
        }
    finally:
        ctx.cleanup()


def run_package_selftest(package_root: Path) -> dict[str, Any]:
    """Run bundled self-tests: 12-defect check + minimal example deterministic rebuild in temp dir."""
    sc = run_inrun_selfcheck()
    ex_min = package_root / "examples" / "minimal"
    minimal_ok = False
    minimal_note = "examples/minimal not yet populated"
    if (ex_min / "ledger.txt").is_file():
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ledger = parse_ledger_text((ex_min / "ledger.txt").read_text(encoding="utf-8"))
            lay = layout_figure(ledger)
            s1, s2 = tdp / "m1.svg", tdp / "m2.svg"
            write_svg(lay, s1)
            write_svg(lay, s2)
            rb = readback_generated_svg(s1, ledger)
            minimal_ok = (s1.read_bytes() == s2.read_bytes()) and all(c["verdict"] == "pass" for c in rb["checks"])
            minimal_note = "byte-identical and readback passed" if minimal_ok else "determinism or readback failed"
    return {
        "selfcheck": sc,
        "minimal_example_ok": minimal_ok,
        "minimal_note": minimal_note,
        "ok": bool(sc["all_detected"] and sc["clean_baseline_ok"] and (minimal_ok or not (ex_min / "ledger.txt").is_file())),
    }

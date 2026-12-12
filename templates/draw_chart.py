#!/usr/bin/env python3
"""Starter template for data-bound multi-panel figures using figkit.svgkit + figkit.plotkit."""
from __future__ import annotations

import os
import sys
from pathlib import Path

for _cand in (Path(os.environ.get("FIG_SKILL_DIR", "/skills/weekly-skill")), Path(__file__).resolve().parent.parent):
    if (_cand / "figkit").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))
        break

from figkit.plotkit import append_plot_manifest, load_plot_table, plot_bar
from figkit.svgkit import Canvas


def main() -> None:
    work_dir = Path(os.environ.get("FIG_WORK", "/app/work"))
    out_svg = Path(os.environ.get("FIG_OUT", "/app/output")) / "figure.svg"

    # load_plot_table automatically applies FIG_DATA_OVERRIDE during v2_data_update verification
    tbl, ovs = load_plot_table("data.csv", key_col="Sample", work_dir=work_dir)
    panel_svg = work_dir / "panel_b.svg"
    mf = plot_bar(
        tbl,
        "Sample",
        "Value",
        panel_svg,
        err_col="SD",
        panel_id="b",
        title="Quantitative Comparison",
        xlabel="Sample",
        ylabel="Response (%)",
        overrides_applied=ovs,
        work_dir=work_dir,
    )
    append_plot_manifest(work_dir, mf)

    cv = Canvas(
        width_mm=180.0,
        height_mm=100.0,
        title="Structure-Performance Overview",
        kind="chart",
        journal="nature",
        caption="Panel a: schematic overview. Panel b: quantitative data bound to source table.",
        caption_sources="A:p1.s1",
    )
    cv.panel_letter("a", 12.0, 36.0, "Mechanism")
    cv.node("cat", "Catalyst", 24.0, 66.0, 96.0, 34.0, kind="catalyst", sources="A:p1.s1")
    cv.node("prod", "Product", 148.0, 66.0, 96.0, 34.0, kind="output", sources="A:p1.s1")
    cv.arrow("cat", "prod", op="=>", label="converts", basis="direct", sources="A:p1.s1")
    cv.legend(24.0, 128.0)

    cv.panel_letter("b", 268.0, 36.0, "Performance")
    cv.embed_svg(panel_svg, 268.0, 44.0, 232.0, 195.0, panel_id="b", data_meta=mf)
    cv.save(out_svg)


if __name__ == "__main__":
    main()

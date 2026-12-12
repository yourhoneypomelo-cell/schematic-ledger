#!/usr/bin/env python3
"""Starter template for bespoke publication-grade scientific schematics using figkit.svgkit."""
from __future__ import annotations

import os
import sys
from pathlib import Path

for _cand in (Path(os.environ.get("FIG_SKILL_DIR", "/skills/weekly-skill")), Path(__file__).resolve().parent.parent):
    if (_cand / "figkit").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))
        break

from figkit.svgkit import Canvas


def main() -> None:
    out_svg = Path(os.environ.get("FIG_OUT", "/app/output")) / "figure.svg"
    cv = Canvas(
        width_mm=180.0,
        height_mm=105.0,
        title="Mechanism Overview",
        kind="mechanism",
        journal="nature",
        caption="Schematic mechanism grounded in input materials. Not to scale.",
        caption_sources="A:p1.s1",
    )
    cv.compartment("cyto", "Cytoplasm", 18.0, 28.0, 200.0, 175.0, style="compartment", sources="A:p1.s1")
    cv.compartment("nuc", "Nucleus", 236.0, 28.0, 260.0, 175.0, style="nucleus", sources="A:p1.s1")

    cv.node("S", "Signal S", 38.0, 62.0, 96.0, 34.0, kind="ligand", shape="pill", parent="cyto", sources="A:p1.s1")
    cv.node("K", "Kinase K", 38.0, 134.0, 96.0, 34.0, kind="kinase", ptm="P", parent="cyto", sources="A:p1.s1")
    cv.node("TF", "Factor TF", 250.0, 96.0, 86.0, 34.0, kind="tf", parent="nuc", sources="A:p1.s1")
    cv.dna_promoter(376.0, 113.0, 66.0, gene_label="Target Gene", marks=["H3K4me3"], tss_x_frac=0.50)

    cv.arrow("S", "K", op="->", label="activates", basis="direct", sources="A:p1.s1")
    cv.arrow("K", "TF", op="->", label="phosphorylates", basis="direct", sources="A:p1.s1")
    cv.arrow("TF", (376.0, 113.0), op="->", label="transcribes", basis="direct", sources="A:p1.s1")

    cv.legend(18.0, 224.0)
    cv.save(out_svg)


if __name__ == "__main__":
    main()

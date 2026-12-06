# Engineering Lessons & Reusable Practices

Practical design lessons verified during the construction and testing of `schematic-ledger` that generalize to other scientific figure and document workflows.

## 1. Cite by Sentence ID — Never Ask an LLM to Retype PDF Quotes
Verbatim string matching on model-typed quotes breaks constantly on PDF ligatures (`fi`, `fl`), hyphenated line breaks, Greek symbols (`α`, `β`, `χ`), and whitespace differences, causing false drops of valid scientific entities. Slicing every input file into deterministic sentence IDs (`A:p3.s12`) and letting the script extract the verbatim text guarantees exact traceability while keeping ledger authoring fast and error-free.

## 2. Check Perturbation Cues Locally Near the Source Entity
In multi-panel figure captions, a loss-of-function construct (`DN-AMPKα2`) in Panel `a` often sits inside the same caption block as an unrelated direct activation (`TGF-β stimulated EMT`) in Panel `h`. Scoping loss-of-function cue detection (`JD6`) to a character window around the edge's primary source entity (excluding parenthetical annotations) eliminates false positives while catching genuine unreversed knockout/knockdown sign errors.

## 3. Distinguish Passive Voice from Hyphenated Agent Modifiers
In English scientific prose, `"X is inhibited by Y"` places the target before the verb and the source after `"by"`, whereas `"Y-induced X"` places the source immediately before `"-induced"` and the target after it. Modeling passive patterns and hyphenated agent-modifier patterns separately prevents inverted direction checks.

## 4. Inline SVG XML in Headless Chromium Instead of `<img src="file://">`
Rendering local SVGs via `<img src="file://...">` inside Playwright's `page.set_content()` fails silently under Chromium's `about:blank` origin isolation, producing blank PNGs with broken-image icons. Stripping the XML prolog and inlining `<svg>...</svg>` directly into the HTML document yields pixel-exact 300 DPI PNGs and true vector PDFs with embedded TrueType fonts in a single browser launch.

## 5. Use Relative `dy` (Never Absolute `y`) on Centered Inline `<tspan>` Subscripts
In SVG `<text text-anchor="middle">`, placing an absolute `y="..."` attribute on an inline non-first `<tspan>` starts a new SVG text chunk and re-centers the subscript directly on top of the base text. Setting `x`/`y` only on the first `<tspan>` of each line and using relative `dy` shifts for chemical subscripts and unit superscripts renders clean formulas (`CH3NH3PbI3`, `SnO2-Ti3C2`, `cm-2`) while preserving exact searchable `itertext()`.

## 6. Draw Group Borders Last & Penalize Border Overlap in Edge Routing
Filling a group header rectangle on top of a dashed outer container border obscures the top-left and top-right rounded corners. Rendering the outer fill, an inset top-rounded header `<path>`, and the outer border `<rect>` last keeps all four corners crisp. Adding group perimeters as high-cost segments during orthogonal routing prevents bypass lines from stacking collinearly on container edges.

## 7. Span-Based Patching Preserves Third-Party Inkscape/Illustrator SVGs
Re-serializing a third-party SVG through `ElementTree.tostring()` rewrites namespaces, attribute order, whitespace, and Inkscape metadata, breaking diffability and potentially disturbing editor behavior. Locating the exact character span of target element IDs in raw UTF-8 text keeps 100% of bytes outside edited spans bit-identical.

## 8. Keep Tool Output Short with Conclusions & Next Action Last
Agent harnesses truncate long stdout to its tail. Capping command output to `<= 40` lines (`<= 80` for `scan`), writing detailed tables to disk (`/app/work/brief.md`, `/app/output/REPORT.md`), and printing `Elapsed:` and `Next:` in the final line prevents critical failures from being clipped.

## 9. Flatten SVG Gradients Before PyMuPDF Fallback & Prefer `indent=1` Multi-Line JSON
When headless Chromium is absent on minimal Linux containers, PyMuPDF (`fitz`) parses SVG `<linearGradient>` fills inconsistently, turning cards dark/black and tripping `EX2`. Flattening `<defs>` gradients to crisp solid editorial colors strictly in-memory for the PyMuPDF route preserves bright, legible fallback exports without altering `figure.svg`. Similarly, trying `indent=1` multi-line JSON (~22% smaller than `indent=2`, still human-readable) BEFORE offloading `source_excerpts` or stratifying `content_map` keeps full-schema `compliance_checks` and readable inline excerpts intact under the 32 KB ceiling.

## 10. Keep `SKILL.md` & `brief.md` Under 8 KB to Prevent Tool Truncation
Agent harnesses often cap single tool responses at `8,192 B`. Keeping `SKILL.md` (`<= 7.2 KB`, `< 60` lines), `docs/GRAMMAR.md` (`~6.7 KB`, 5 runnable recipes), `work/brief.md` (`<= 7.4 KB`, with full overflow in `brief_full.md`), and `scan` stdout (`<= 5.5 KB`) comfortably beneath that boundary ensures pacing rules, `gap` exception syntax, and copy-paste table hints are never clipped, while optional incremental drafting (`ledger_a.txt` + `ledger_b.txt`) avoids 16,384-token output stalls on large figures.

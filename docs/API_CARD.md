# figkit Quick API Card

Single-read reference for `/app/work/draw_figure.py` and `/app/work/patch.txt`. Never browse `figkit/*.py`.

## Units (`mm` vs `pt`)
- `Canvas(width_mm, height_mm)` uses **mm**; all coords (`x,y,w,h,cx,cy,r`) use **pt (`1 mm = 2.83465 pt`)**. Stay inside `(0..cv.w, 0..cv.h)`.
- Widths: `57mm=161.6pt` (Science 1-col) | `89mm=252.3pt` (Nature/Cell 1-col) | `120mm=340.2pt` | `180mm=510.2pt` (2-col).

## `figkit.svgkit.Canvas`
- `Canvas(width_mm=180, height_mm=115, *, title='', subtitle='', caption='', caption_sources=None, journal='nature', size='double', kind='mechanism', scale='none', font='Arial', bg='#FFFFFF')`
- `cv.panel_letter(letter, x, y, title='', font_size=11)`
- `cv.compartment(gid, label, x, y, w, h, *, style='box', fill=None, stroke=None, dashed=False, parent='', label_pos='top-left', sources=None, rx=8)` (`style`: `box|cell|nucleus|bilayer|membrane|slab`; `label_pos`: `top-left|top-right|bottom-right|header-bar`)
- `cv.node(nid, label, x, y, w=104, h=34, *, kind='protein', shape='rect', subtitle='', fill=None, stroke=None, parent='', ptm='', font_size=8.4, sources=None)` (`shape`: `rect|pill|capsule|ellipse|diamond|hexagon`; `parent` nests inside `group-<parent>`)
- `cv.arrow(src, dst, *, op='->', label='', basis='direct', cond='', why='', curve=0, waypoints=None, label_pos=0.5, label_dx=0, label_dy=-7.5, color=None, dashed=None, sources=None)` (`op`: `->|-||--|=>|..>|<->`; `basis`: `direct|perturbation|hedged`)
- `cv.text(text, x, y, *, tid=None, font_size=8, weight='400', color='#1E293B', anchor='start', italic=False, max_w=None)`
- `cv.embed_svg(svg_path, x, y, w, h, *, panel_id='b', title='', data_meta=None)` | `cv.legend(x, y, *, items=None, cn=None, font_size=7.4)`
- `cv.add_calc(cid, op, a, b, value, sources=None, *, unit='', a_ref='', b_ref='')` (`diff|ratio|pct_change|pct_decrease|pct_points|pp|mean`)
- `cv.add_gap(kind, about, note, sources=None)` (`missing|conflict|undecidable`) | `cv.add_raw(xml, layer='layer-structures')` | `cv.save(svg_path)`

### Domain Primitives (pt)
- `cv.lattice_slab(x, y, w, h, *, label='', sublabel='', rows=2, cols=5, atom_r=5.2)`
- `cv.nanoparticle(cx, cy, r=18, *, core_label='Ag', shell_count=10, shell_r=4.2)`
- `cv.molecule(cx, cy, *, atoms=None, label='', spacing=9.5)` | `cv.membrane_bilayer(x1, y1, x2, y2, *, thickness=11, label='')`
- `cv.dna_promoter(x, y, w=110, *, gene_label='Target Gene', tss_x_frac=0.65, marks=None)`
- `cv.callout_card(x, y, w, h, *, heading='', big_value='', lines=None, bar_ratios=None, accent='#B91C1C')`

## `figkit.plotkit` (Editable-Vector Matplotlib)
- `tbl, ovs = load_plot_table(file_ref, *, sheet='', cols='', block='', key_col='', input_dir=None, work_dir=None)`
- `mf = plot_bar(tbl, x_col, y_col, out_svg, *, err_col='', panel_id='b', y_scale='linear', figsize=(3.4,2.3), show_values=True, hline=None, sig_pairs=None, overrides_applied=ovs, work_dir=None)`
- `mf = plot_lines(tbl, x_col, y_cols, out_svg, *, err_cols=None, panel_id='c', x_scale='linear', y_scale='linear', invert_y=False, right_y_cols=None, right_ylabel='', markers=None, open_markers=None, figsize=(3.4,2.3), callout=None, overrides_applied=ovs, work_dir=None)`
- `mf = plot_box_swarm(tbl, group_col, val_col, out_svg, *, panel_id='b', figsize=(3.2,2.3), sig_pairs=None, overrides_applied=ovs, work_dir=None)`
- Custom: `setup_pub_style()`, `artist.set_gid(...)`, `save_chart_svg(fig, out_svg, ...)` + `append_plot_manifest(work_dir, mf)`.

## SVG Patch (`/app/work/patch.txt`)
- Selectors: `#id`, parent `<g id>`, `text:"exact"` (+ `match="matrix(...)"`), `path:/i/j`.
- Ops: `protect id1 id2` | `set <sel> old="..." new="..." [fit=shrink] [match="..."]` | `style <sel> fill=#HEX` | `style-rule .cls fill=#HEX` | `move <sel> dx=0 dy=-8 [reattach=true]` | `rebar <id> ticks="0:y0,100:y1" value=V` | `add-box` | `add-arrow` | `swap-marker` | `remove <sel>` `@<src>,W:/required_edits`.
- Compare SVGs: `python3 /skills/weekly-skill/fig.py compare v1.svg v2.svg`.

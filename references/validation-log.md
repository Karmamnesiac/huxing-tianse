# Validation log

Technical notes from the runs that established the current defaults. No customer data or workstation paths — reproduce with your own layered test plans.

## Baseline runs

- Two 300dpi multi-storey residential plans, 27 OCG layers each, both `passed` with `exceptions=0`.
- Output canvas 4963×3509; ~15–24 s per plan at 2 workers.
- OCR on the isolated text layer: 30 labels / 34 characters found, 29 / 33 mapped to domains (outlined text, no vector characters).
- Category counts (plan A): bedroom 6 / public 6 / core 8 / terrace 4 / keep_white 21. Plan B: core 6 / terrace 6 / keep_white 27.
- Result matched a manually approved baseline from the same drawings.

## Fixed defect worth knowing

The original `_draw_cubic()` / `_draw_item()` `c` branch still used the old signature `page_rect` while callers already passed `page`, so `render` died with `NameError: name 'page_rect' is not defined` on any PDF. Fix: use `_render_xy(item[i], scale, page)` (rotation-aware) inside `_draw_cubic(canvas, item, scale, page, thickness)` and drop the now-unused `_xy()`. If you fork this script, keep `render` exercised on a real layered PDF before trusting `batch`.

## Rotation behaviour

Synthetic `set_rotation` 90/180/270: no crash, dimensions correct, core/terrace counts stable, but sideways text loses labels (30 → 19/27). Not a business case — source PDFs are exported upright and carry no `/Rotate`. Kept only as a code-path note; do not tune coloring rules around it.

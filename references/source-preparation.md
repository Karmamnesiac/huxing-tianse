# Source Preparation Contract

Use this contract when drawings are prepared for repeated or multi-agent batch coloring. Existing room-name text is sufficient for the normal OCR fast path; do not require added classification layers.

## Presentation layers

- Keep `WALL`, `WINDOW`, furniture, room text, `STAIR`, `EVTR`, balcony/railing, and terrace geometry on independent OCG layers.
- Put in-unit stairs and landings on the exact layer `套内楼梯`. It assigns the containing closed floor domains to the living-room light gray stone, bypassing building-type inference and generic stair/core matching. Keep shared stairs on separate `STAIR`/`楼梯` layers. `套内楼梯` is visible presentation geometry, not a hidden `ZONE-*` marker; generic `楼梯`/`楼梯间` room labels respect its explicit unit ownership.
- Use `多功能厅`, `多功能房`, or `多功能室` for residential multifunction room labels; all use the living-room light gray stone. The observed OCR error `多功能斤` is also recognized.
- Put wall geometry on `WALL`. `CURTWALL` may help close exterior topology but does not participate in WALL gap repair.
- Keep every straight doorway division line complete. Door swing arcs may remain in `WINDOW`; the analysis omits curves and the final overlay restores them.
- Consolidate furniture when practical. The script accepts names containing `FURNITURE` or `家具`, including multiple matching layers.
- Keep equipment platforms distinct from terraces and错层悬挑平台. Equipment platforms remain white; balconies use residential public material; terraces and错层悬挑平台 use green.
- `酒窖` is a residential public room and uses the same light gray stone texture as other indoor residential public floors.
- Labels such as `下层露台` and `二层露台` remain terrace green but use a 30% opacity green tint so the underlying source linework and hatch stay visually lighter.
- The final JPG multiplies the complete presentation rendering over the fills. Do not expect the coloring workflow to alter source hatch density, lineweight, labels, or door graphics.

## Optional OCR frame

- Use the existing independent `参考线` layer when available; `FW` remains a compatible legacy alias. These layers define only the OCR page region and never participate in wall repair, connected-domain topology, room boundaries, or material assignment.
- The layer may contain the usual three mutually offset closed reference/dimension frames around each plan. The pipeline merges overlapping or nested frames for one plan into that plan's region, then OCRs disjoint plan regions separately; it does not merge four plan panels into one page-wide OCR crop.
- Keep the title block, schedules, page notes, and excess whitespace outside the frames; include the residential units, shared core, balconies, and terraces whose labels affect classification.
- The frame may use an extremely pale gray stroke. Its isolated lossless render uses a near-white threshold, while the complete source overlay preserves the user's original faint appearance in the final JPG.
- Keep the layer limited to the reference frames. If the layer is absent, existing PDFs retain the normal full-text-layer OCR and vector-text workflow.
- A `参考线` layer that exists in CAD but is not printed simply does not appear in the PDF. Do not send the user back to CAD for that: `auto_plane_regions()` splits the sheet along its own empty gutters and OCRs each plan panel separately, so a four-panel 联排展示板 with no frame layer still recognizes room labels at ~0.99 confidence (a page-wide pass shreds them into 衣幅间 / 彩音娱乐斤 / 家鑫厅, because RapidOCR downsizes the whole sheet and每个字只剩几像素).
- Check `render_manifest.json` → `ocr_roi.source`: `参考线`/`FW` = explicit frames (four merged frames per plan), `auto_plane_split` = per-panel fallback, `full_page` = neither worked — on a multi-plan sheet that means expect fragmented labels. A printed `参考线` is still preferable because it excludes title blocks, schedules and dimension text by construction, while the fallback only cuts on whitespace.

## Optional zone anchors

Use these only when a project needs deterministic corrections beyond its existing room labels. Add one small point, cross, or short text marker inside the affected closed domain:

| Layer | Assignment |
|---|---|
| `ZONE-卧室` or `ZONE-BEDROOM` | Bedrooms and dressing rooms |
| `ZONE-户内公区` or `ZONE-UNIT-PUBLIC` | All other residential floors, including balconies |
| `ZONE-楼栋公区` or `ZONE-CORE` | Shared indoor areas, stairs, elevators, and service shafts |
| `ZONE-露台` or `ZONE-TERRACE` | Terraces, including错层悬挑平台 |
| `ZONE-留白` or `ZONE-WHITE` | Equipment platforms and intentional non-floor domains |

- Place exactly one category marker inside each domain and keep it away from boundary lines.
- Never place anchors inside walls. A connected domain touched by multiple zone categories is a conflict and must be reviewed.
- Zone layers are analysis metadata. The renderer excludes them from the final presentation overlay.
- Keep category names consistent across a batch. Missing anchors are normal: the classifier uses vector text or OCR room labels, then furniture/core/terrace evidence.

## Batch-ready gate

A source is ready for the fast path when expected presentation layers and an isolated room-text layer exist, doorway division lines are complete, and WALL gaps are within the small DPI-scaled tolerance. A closed `参考线` frame is recommended for faster, higher-resolution OCR; `FW` is accepted as a legacy alias but neither is required. It passes automatically when recognized room labels map to valid domains, semantic conflicts are zero, and remaining floor evidence has no unresolved review domains. `ZONE-*` layers are not required.


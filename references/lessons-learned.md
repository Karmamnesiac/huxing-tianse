# Validated Run Notes

## Inputs and output

The validated run used a standard style PSD, a layered 135 sqm source PDF, and a final JPG. The source PDF exposed 27 OCG layers. The useful groups were WALL, BALCONY, CURTWALL, PUB-Roof, WINDOW, FURNITURE, A-furniture, A-text, and PUB_TITLE. Boundary extraction used wall/exterior groups. Window lines were added only to close openings for connected-component analysis. Final linework used the complete source rendering.

## Material mapping

- Prepared palette 0002: warm gray wood floor for bedrooms and dressing rooms.
- Prepared palette 0001: light gray stone for all other residential floors.
- Prepared palette 0003: solid RGB (172,172,172) for building-public indoor floors.
- Prepared palette 0004: solid RGB (219,234,203) for terraces and错层悬挑平台.
- Equipment platforms remain unfilled; the white background remains unchanged.

The current wood and stone assets are independent opaque 1000x1000 palette tiles rather than crops from a completed floor plan. Use each complete swatch without the legacy alpha-bound crop or highlight correction. The user accepted the minor visible repeat seam already present in the stone palette; do not add a separate seamless-texture repair step unless requested.

## Main failure modes

1. Using door arcs as topology boundaries creates small white or wrong-material wedges. Omit only curve items from the combined WINDOW/door layer and preserve all straight geometry, because endpoint-based leaf filtering can also delete valid doorway division lines. Restore complete door linework during final compositing.
2. Treating all blank pixels as valid floor leaves holes when a source texture PNG contains transparency outside its painted patch. Synthesize or tile an opaque texture first.
3. Mirroring the left half onto the right half is fast but unsafe. A plan can be broadly symmetric while still differing in side rooms, door geometry, exterior edges, and service areas. Future runs must segment and classify both sides independently.
4. Adding WINDOW to the semantic boundary set can split a room around exterior openings. Use it only for closing the outer perimeter during analysis.
5. A Photoshop COM script may succeed while returning undefined; verify actual output files and reopen the JPG/PSD. Validate dimensions and layer count.

6. Filling every unassigned connected component from the nearest material colors wall cavities. Only regions with positive floor evidence may receive a finish; unknown domains stay white.
7. Dense source terrace hatching may look dark over a green fill, but its geometry, lineweight, and darkness belong to the source PDF. Use the isolated layer for segmentation evidence, apply the standard terrace green underneath, and multiply the complete unchanged PDF rendering over the finished fills. Do not solve source-pattern appearance by deleting or fading the original hatch.
8. WALL cavities can leak into a floor component through tiny CAD or raster gaps. Filling every region enclosed by WALL is unsafe because fully closed shafts are real spaces. Render WALL separately, exclude CURTWALL from this repair, close only a few pixels of WALL discontinuity before connected-component analysis, and audit the added bridge pixels.
9. Sparse terrace-layer strokes can cross an outdoor coupling-beam void and falsely turn the whole closed void green. Room-name OCR or `ZONE-露台` remains decisive; layer-only terrace evidence is merely a fallback and must cover a meaningful fraction of the component. In the validated 135 sqm case, true terraces had about 22% layer coverage while the two beam voids had only about 1.8%, so a 4% fallback threshold removed the false fills without changing labeled terraces.
10. Layer aliases matter for topology. Some batches use `RAIL` and `阳台线` instead of a layer name containing `BALCONY` or `栏杆`; omitting those aliases leaves terraces and equipment platforms connected to the exterior background. Include those aliases, plus shear-wall geometry, in the analysis boundary while leaving the final PDF overlay unchanged.
11. Full-page OCR can miss small single-character shaft labels even when they are visually clear. Retry OCR only on small unresolved text components at enlarged scale; this recovered `电`, `风`, `水`, `风井`, and `水暖` in the validated batch without OCRing the full presentation image again. Treat the exact label `水` as a building-public water shaft, alongside `电` and `风`. Unknown components still default to white, consistent with the confirmed-floor-only rule.
12. Core interiors can contain an unlabeled connecting hall split from labeled elevator halls by preserved straight doorway lines. Do not fill it merely because it is central. First require an indoor enclosure: walls/curtain walls and straight door-window lines surround the domain, while isolated `BALCONY`, `RAIL`, railing, and balcony-line evidence does not touch its boundary. Then build component adjacency from confirmed core seeds and infer gray only for a floor-sized domain with meaningful interior width that touches at least two distinct core components; explicit outdoor or keep-white semantics veto the inference. This recovered the unnamed core connectors in the 175/200 sqm tests while leaving narrow wall cavities and outdoor domains white.

13. When one closed floor domain has bedroom evidence and residential-public evidence from `阳台` and/or `书房`, assign the entire connected domain to bedroom wood if at least one `阳台` label is present and no other category appears. This covers a bedroom, study, and balcony connected as one domain while keeping living-room, kitchen, core, terrace, and keep-white conflicts in review.

## Audit checklist

- Compare independently generated left/right category maps with a mirrored diagnostic, but do not use the diagnostic as the final mask.
- Inspect enlarged crops around entrances, walls beside the building core, balconies, terraces,错层悬挑平台, outdoor coupling-beam voids, equipment platforms, and public shafts.
- Confirm that wall cavities and unknown domains remain white. Investigate only white domains that have positive floor evidence.

## Scaling to seven or eight plans

The practical throughput plan is:

1. Prepare the standard PSD once and cache the material textures, exact colors, and naming map.
2. Inspect all source PDFs in one metadata pass and classify them as layered or flattened.
3. Render each source's full, boundary, window, and furniture groups once into a dedicated cache folder.
4. Run independent two-sided segmentation and raster compositing for all sources. Use a worker pool for CPU-heavy image work only when memory allows it.
5. Emit one JPG and one machine-readable audit record per source. Review only the full preview and a fixed set of door/core/furniture crops for each plan.
6. Send exceptional plans to Photoshop/manual repair; do not route every normal JPG through the slower COM layer.

The throughput bottleneck in the first run was not JPEG export. It was repeated visual diagnosis and rebuilding textures. Caching those steps and producing fixed audit crops is the highest-value optimization.

## OCR batch validation

The 125 sqm and 139 sqm layered test PDFs expose room text as outlined/raster content: PyMuPDF returns no extractable characters. RapidOCR on the isolated `render_text.png` recognized the semantic labels and their pixel boxes, which map directly to the existing connected-component image. Prefer this isolated-layer OCR fallback over full-plan visual reading.

Use long-phrase-first classification. In the validated drawings, `入户光厅` is building-public core space, `错层悬挑平台` is terrace green, and `设备平台` remains white. RapidOCR may confuse `悬挑` with `悬桃`; classify a label containing both `错层` and `平台` as terrace at medium confidence. The short vertical shaft labels `水`, `电`, and `风` may appear without `井`; accept those exact isolated labels as low-confidence core labels and keep them in the machine audit.


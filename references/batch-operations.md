# Batch Operations

## Fast path

For seven or eight ordinary JPG deliverables:

1. Validate the bundled material assets once.
2. Run `scripts/color_plan.py batch <input-dir> --workers 4` to inspect, render, segment, OCR-classify, and compose independent plans into `<input-dir>/填色`.
3. Room names are the default classification anchors. The classifier first checks extractable vector text and falls back to RapidOCR on `render_text.png`; it does not OCR the full presentation image.
4. Segment left and right units independently. If `ZONE-*` anchors exist, use them as authoritative correction evidence and route conflicts to review. Never share mutable masks between jobs.
5. Compose JPGs with the raster pipeline. Use Photoshop only for an exceptional source, a spot check, or an explicitly requested PSD.
6. The normal delivery contains only JPGs. Use `--keep-reports` only when debugging is explicitly requested; otherwise intermediate audits, reports, and the contact sheet are removed after composition for human visual review.

## Cache keys

Cache entries are keyed by the pipeline version, source file hash, page, render DPI, selected OCG layer set, and text-layer image hash. A changed source, layer selection, topology implementation, or OCR image invalidates the corresponding render, mask, or OCR cache.

## Human visual review

After the JPGs are written, inspect the delivered `填色` folder manually. Review room colors, dashed-boundary exclusions, furniture white space, texture appearance, and dense drawing details directly in the final JPGs. Use `--keep-reports` only when a machine-readable debugging trail is specifically requested.



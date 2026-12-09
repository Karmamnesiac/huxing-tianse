#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Layered architectural floor-plan coloring pipeline.

Topology and final linework are deliberately different:

* topology uses walls, curtain walls, balcony/railing lines, and only straight
  geometry from the combined window/door layer;
* door swing curves are omitted, while all straight doorway/window lines stay;
* final output restores the complete source linework.

Commands:
  python color_plan.py inspect <pdf>
  python color_plan.py render <pdf> <workdir> [--dpi 300]
  python color_plan.py segment <workdir> [--dilate 2]
  python color_plan.py auto-classify <workdir>
  python color_plan.py compose <workdir> <assign.json> <out.jpg>
  python color_plan.py batch <input-dir> [output-dir] [--workers 4]

``segment`` writes ``suggested_assign.json`` and an audit image. Only regions
with positive floor evidence may be colored. Unknown regions stay white.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw


ASSETS = Path(__file__).resolve().parent.parent / "assets"
PIPELINE_VERSION = "2026-10-30-rotated-topology4-per-frame-ocr"
RENDER_SIZE_TOLERANCE_PX = 1
INDOOR_STRUCTURE_KEYS = ["WALL", "CURTWALL", "剪力墙"]
OUTDOOR_BOUNDARY_KEYS = ["BALCONY", "RAIL", "栏杆", "阳台线"]
STRUCTURE_KEYS = INDOOR_STRUCTURE_KEYS + OUTDOOR_BOUNDARY_KEYS
WALL_LAYER_KEYS = ["WALL", "墙体"]
WINDOW_KEYS = ["WINDOW", "门窗"]
FURNITURE_KEYS = ["FURNITURE", "家具"]
TEXT_KEYS = ["文字", "TEXT"]
# Existing drawings may use the user's reference-line layer instead of adding
# a new FW layer. Prefer 参考线 when both are present; FW remains a compatible
# alias for files already prepared with the earlier contract.
OCR_FRAME_LAYER_KEYS = ["参考线", "REFERENCE_LINE", "REFERENCE", "FW"]
CORE_OBJECT_KEYS = ["STAIR", "EVTR", "楼梯", "电梯"]
UNIT_STAIR_LAYER = "套内楼梯"
TERRACE_KEYS = ["露台填充", "TERRACE"]
ZONE_LAYER_KEYS = {
    "bedroom": ["ZONE-卧室", "ZONE_BEDROOM", "ZONE-BEDROOM"],
    "public": ["ZONE-户内公区", "ZONE_UNIT_PUBLIC", "ZONE-UNIT-PUBLIC"],
    "core": ["ZONE-楼栋公区", "ZONE_CORE", "ZONE-CORE"],
    "terrace": ["ZONE-露台", "ZONE_TERRACE", "ZONE-TERRACE"],
    "keep_white": ["ZONE-留白", "ZONE_WHITE", "ZONE-WHITE"],
}
CORE_SOLID = np.array([172, 172, 172], np.uint8)
TERRACE_SOLID = np.array([219, 234, 203], np.uint8)
TERRACE_FADED_ALPHA = 0.30
TERRACE_FALLBACK_MIN_COVERAGE = 0.04
AUDIT_BEDROOM = np.array([203, 194, 182], np.uint8)
AUDIT_PUBLIC = np.array([226, 230, 232], np.uint8)
AUDIT_CORE = CORE_SOLID
AUDIT_TERRACE = np.array([219, 234, 203], np.uint8)
AUDIT_REVIEW = np.array([255, 225, 120], np.uint8)
AUDIT_KEEP_WHITE = np.array([250, 250, 250], np.uint8)

# Long, specific phrases must win over shorter words such as "入户" or "平台".
CATEGORY_KEYWORDS = {
    "keep_white": [
        "消防疏散出口", "首层花园", "采光天井", "设备平台", "空调机位",
        "空调板", "花园",
    ],
    "terrace": ["错层悬挑平台", "错层悬桃平台", "层露台", "露台"],
    "core": [
        "消防电梯前室", "合用前室", "入户光厅", "电梯前室", "水暖井",
        "电梯厅", "候梯厅", "楼梯间", "强电井", "弱电井", "排烟井",
        "水井", "电井", "风井", "烟道", "管井", "工具间", "强电", "弱电",
        "水暖", "楼梯", "电梯", "大堂",
    ],
    "bedroom": [
        "衣帽间", "更衣室", "老人房", "儿童房", "主卧", "次卧", "卧室",
        "客卧", "套房",
    ],
    "public": [
        "套内楼梯", "多功能厅", "多功能房", "多功能室", "客餐厅",
        "卫生间", "洗衣房", "储藏室", "入户玄关",
        "客厅", "餐厅", "玄关", "门厅", "过道", "走廊", "厨房", "主卫",
        "公卫", "次卫", "家政", "洗衣", "储藏", "酒窖", "书房", "阳台",
    ],
}
SHORT_CORE_LABELS = {"水", "电", "风"}
SHORT_PUBLIC_LABELS = {"卫"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_array(array: np.ndarray) -> str:
    return hashlib.sha256(array.tobytes()).hexdigest()


def matches(name: str, keys: list[str]) -> bool:
    upper = name.upper()
    return any(key.upper() in upper for key in keys)


def match_layers(names: list[str], keys: list[str]) -> set[str]:
    return {name for name in names if matches(name, keys)}


def match_exact_layer(names: list[str], layer_name: str) -> set[str]:
    expected = layer_name.strip().upper()
    return {name for name in names if name.strip().upper() == expected}


def match_ocr_frame_layers(names: list[str]) -> set[str]:
    """Prefer the existing 参考线 layer, with FW as a legacy alias."""
    reference = {
        name
        for name in names
        if name.strip().upper() in {"参考线", "REFERENCE_LINE", "REFERENCE"}
        or name.strip().upper().startswith("参考线-")
    }
    if reference:
        return reference
    return match_exact_layer(names, "FW")


def match_wall_layers(names: list[str]) -> set[str]:
    """Match wall layers without pulling in CURTWALL by substring."""
    return {
        name
        for name in names
        if matches(name, WALL_LAYER_KEYS) and "CURTWALL" not in name.upper()
    }


def set_vis(doc, want_on: set[str]) -> None:
    """Set OCG visibility deterministically for the current document."""
    for index, config in enumerate(doc.layer_ui_configs()):
        current = bool(config["on"])
        wanted = config["text"] in want_on
        if wanted:
            doc.set_layer_ui_config(index, 0)
        elif current:
            doc.set_layer_ui_config(index, 1)


def render_ocg(page, doc, layers: set[str], matrix, out_path: Path) -> None:
    # Empty optional groups are semantically white. Avoid invoking the PDF
    # rasterizer for them; this is common for the five optional ZONE groups.
    if not layers:
        # Use MuPDF's integer page bounds instead of Python round().  For page
        # dimensions that land on a half pixel, round() uses banker's rounding
        # while get_pixmap() uses the enclosing integer rectangle.
        bounds = (page.rect * matrix).irect
        width = max(1, bounds.width)
        height = max(1, bounds.height)
        Image.new("RGB", (width, height), "white").save(str(out_path))
        return
    set_vis(doc, layers)
    page.get_pixmap(matrix=matrix, alpha=False).save(str(out_path))


def normalize_render_size(
    path: Path,
    size: tuple[int, int],
    tolerance_px: int = RENDER_SIZE_TOLERANCE_PX,
) -> None:
    """Normalize OCG raster sizes to the presentation render canvas.

    PyMuPDF can round the same PDF page to adjacent pixel sizes when the
    visible OCG set changes. Keep the top-left pixel alignment and pad/crop
    only a one-pixel rasterization discrepancy. A larger difference indicates
    a real page-box or render mismatch and must not be hidden by normalization.
    """
    if tolerance_px < 0:
        raise ValueError("render size tolerance must be non-negative")
    with Image.open(path) as source:
        if source.size == size:
            return
        delta_width = source.width - size[0]
        delta_height = source.height - size[1]
        if max(abs(delta_width), abs(delta_height)) > tolerance_px:
            raise ValueError(
                f"unexpected OCG render size for {path.name}: "
                f"got {source.size}, expected {size}, "
                f"tolerance={tolerance_px}px"
            )
        image = source.convert("RGB")
    canvas = Image.new("RGB", size, "white")
    canvas.paste(
        image.crop((0, 0, min(image.width, size[0]), min(image.height, size[1]))),
        (0, 0),
    )
    canvas.save(path)


def auto_plane_regions(workdir: Path, size: tuple[int, int], dpi: int) -> dict | None:
    """Split a page into separate plan panels when no reference frame exists.

    Drawings that put four plans on one A3 sheet shrink each room label to a
    handful of pixels in a page-wide OCR pass, and RapidOCR then returns
    fragments such as 衣幅间/彩音娱乐斤. Splitting the sheet along its empty
    gutters keeps every label at readable size without requiring the user to
    add a 参考线 layer.
    """
    width, height = size
    ink = np.zeros((height, width), np.uint8)
    used = 0
    for name in ("render_wall.png", "render_furniture.png", "render_text.png"):
        path = workdir / name
        if not path.exists():
            continue
        image = np.array(Image.open(path).convert("L"))
        if image.shape != (height, width):
            continue
        ink |= (image < 200).astype(np.uint8)
        used += 1
    if not used or not ink.any():
        return None

    def runs(profile: np.ndarray, minimum: int) -> list[tuple[int, int]]:
        spans, start = [], None
        for index, value in enumerate(profile):
            if value and start is None:
                start = index
            elif not value and start is not None:
                spans.append((start, index - 1))
                start = None
        if start is not None:
            spans.append((start, len(profile) - 1))
        return [(a, b) for a, b in spans if b - a > minimum]

    columns = runs(ink.sum(axis=0), int(width * 0.04))
    rows = runs(ink.sum(axis=1), int(height * 0.04))

    def merge(spans: list[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
        """Join bands separated by gutters too narrow to be a real gap."""
        merged: list[tuple[int, int]] = []
        for start, end in spans:
            if merged and start - merged[-1][1] <= gap:
                merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
        return merged

    columns = merge(columns, max(20, int(width * 0.012)))
    rows = merge(rows, max(20, int(height * 0.012)))
    if 2 <= len(columns) <= 8:
        bands = [(a, b, None) for a, b in columns]
    elif 2 <= len(rows) <= 8:
        bands = [(None, None, (a, b)) for a, b in rows]
    else:
        bands = [(None, None, None)]

    pad = max(6, int(round(4 * dpi / 300)))
    regions = []
    for x0, x1, row_span in bands:
        if row_span is not None:
            y0, y1 = row_span
            slice_ = ink[y0:y1 + 1, :]
            occupied = np.where(slice_.any(axis=0))[0]
            if not occupied.size:
                continue
            x0, x1 = int(occupied.min()), int(occupied.max())
        else:
            y0, y1 = 0, height - 1
            if x0 is None or x1 is None:
                x0, x1 = 0, width - 1
            slice_ = ink[:, x0:x1 + 1]
            occupied = np.where(slice_.any(axis=1))[0]
            if not occupied.size:
                continue
            y0, y1 = int(occupied.min()), int(occupied.max())
        box = [max(0, x0 - pad), max(0, y0 - pad), min(width, x1 + pad), min(height, y1 + pad)]
        if box[2] - box[0] < width * 0.10 or box[3] - box[1] < height * 0.08:
            continue
        regions.append({"bbox": box, "closed_frames": 0})
    if len(regions) < 2:
        return None
    regions.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))
    return {
        "source": "auto_plane_split",
        "bbox": [
            min(item["bbox"][0] for item in regions),
            min(item["bbox"][1] for item in regions),
            max(item["bbox"][2] for item in regions),
            max(item["bbox"][3] for item in regions),
        ],
        "closed_frames": 0,
        "regions": regions,
    }


def detect_ocr_roi(
    frame_path: Path,
    size: tuple[int, int],
    dpi: int,
    source_name: str | None = None,
) -> dict:
    """Return separate OCR regions for groups of overlapping reference frames."""
    width, height = size
    full_page = {
        "source": "full_page",
        "bbox": [0, 0, width, height],
        "regions": [],
    }
    frame = np.array(Image.open(frame_path).convert("RGB"))
    # FW may intentionally be drawn in extremely pale gray. PNG rendering is
    # lossless, so a near-white threshold can still isolate it safely because
    # every other OCG is hidden in this render.
    boundary = (frame.min(axis=2) < 254).astype(np.uint8)
    if not np.any(boundary):
        # No 参考线/FW layer printed into the source. Fall back to splitting
        # the sheet along its own empty gutters so each plan panel is OCRed at
        # a readable scale instead of the whole page at once.
        return auto_plane_regions(frame_path.parent, size, dpi) or full_page

    tolerance = max(1, int(round(2 * dpi / 300)))
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (tolerance * 2 + 1, tolerance * 2 + 1)
    )
    boundary = cv2.morphologyEx(boundary, cv2.MORPH_CLOSE, kernel)
    boundary = cv2.dilate(boundary, np.ones((3, 3), np.uint8), iterations=1)
    page_area = width * height
    contours, _ = cv2.findContours(boundary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        area = float(cv2.contourArea(contour))
        x, y, component_width, component_height = cv2.boundingRect(contour)
        touches_page = (
            x <= 1
            or y <= 1
            or x + component_width >= width - 1
            or y + component_height >= height - 1
        )
        rectangularity = area / max(1.0, float(component_width * component_height))
        if (
            touches_page
            or area < page_area * 0.02
            or component_width < width * 0.15
            or component_height < height * 0.08
            or rectangularity < 0.45
        ):
            continue
        candidates.append((area, x, y, component_width, component_height))
    if not candidates:
        return auto_plane_regions(frame_path.parent, size, dpi) or full_page

    # A plan commonly has several nearly coincident offset frames. Merge only
    # those overlapping/nested frames, then OCR each disjoint plan region on
    # its own. This keeps four plan panels from shrinking one another in one
    # page-wide OCR crop while avoiding duplicate OCR from nested frames.
    rectangles = [
        (item[1], item[2], item[1] + item[3], item[2] + item[4])
        for item in candidates
    ]
    parents = list(range(len(rectangles)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parents[right_root] = left_root

    def overlap_ratio(left: tuple[int, int, int, int], right: tuple[int, int, int, int]) -> float:
        ix0 = max(left[0], right[0])
        iy0 = max(left[1], right[1])
        ix1 = min(left[2], right[2])
        iy1 = min(left[3], right[3])
        intersection = max(0, ix1 - ix0) * max(0, iy1 - iy0)
        left_area = max(1, (left[2] - left[0]) * (left[3] - left[1]))
        right_area = max(1, (right[2] - right[0]) * (right[3] - right[1]))
        return intersection / min(left_area, right_area)

    for left in range(len(rectangles)):
        for right in range(left + 1, len(rectangles)):
            if overlap_ratio(rectangles[left], rectangles[right]) >= 0.15:
                union(left, right)

    grouped: dict[int, list[int]] = {}
    for index in range(len(rectangles)):
        grouped.setdefault(find(index), []).append(index)
    regions = []
    for members in grouped.values():
        x0 = min(rectangles[index][0] for index in members)
        y0 = min(rectangles[index][1] for index in members)
        x1 = max(rectangles[index][2] for index in members)
        y1 = max(rectangles[index][3] for index in members)
        regions.append(
            {
                "bbox": [x0, y0, x1, y1],
                "closed_frames": len(members),
            }
        )
    regions.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))

    x0 = min(item["bbox"][0] for item in regions)
    y0 = min(item["bbox"][1] for item in regions)
    x1 = max(item["bbox"][2] for item in regions)
    y1 = max(item["bbox"][3] for item in regions)
    return {
        "source": source_name or "reference_line",
        "bbox": [x0, y0, x1, y1],
        "closed_frames": len(candidates),
        "regions": regions,
    }


def _render_xy(point, scale: float, page) -> tuple[int, int]:
    """Map unrotated PDF coordinates into the rendered page pixel space."""
    rotated = point * page.rotation_matrix
    rect = page.rect
    return (
        int(round((rotated.x - rect.x0) * scale)),
        int(round((rotated.y - rect.y0) * scale)),
    )


def _draw_cubic(canvas, item, scale: float, page, thickness: int) -> None:
    points = np.array(
        [_render_xy(item[index], scale, page) for index in range(1, 5)],
        dtype=np.float64,
    )
    t = np.linspace(0.0, 1.0, 25)[:, None]
    curve = (
        ((1 - t) ** 3) * points[0]
        + 3 * ((1 - t) ** 2) * t * points[1]
        + 3 * (1 - t) * (t**2) * points[2]
        + (t**3) * points[3]
    )
    cv2.polylines(canvas, [np.rint(curve).astype(np.int32)], False, 0, thickness, cv2.LINE_AA)


def _draw_item(canvas, item, scale: float, page, thickness: int) -> None:
    kind = item[0]
    if kind == "l":
        cv2.line(
            canvas,
            _render_xy(item[1], scale, page),
            _render_xy(item[2], scale, page),
            0,
            thickness,
            cv2.LINE_AA,
        )
    elif kind == "c":
        _draw_cubic(canvas, item, scale, page, thickness)
    elif kind == "re":
        rect = item[1]
        points = np.array(
            [
                _render_xy(rect.top_left, scale, page),
                _render_xy(rect.top_right, scale, page),
                _render_xy(rect.bottom_right, scale, page),
                _render_xy(rect.bottom_left, scale, page),
            ],
            dtype=np.int32,
        )
        cv2.polylines(canvas, [points], True, 0, thickness, cv2.LINE_AA)
    elif kind == "qu":
        quad = item[1]
        points = np.array(
            [_render_xy(point, scale, page) for point in [quad.ul, quad.ur, quad.lr, quad.ll]],
            dtype=np.int32,
        )
        cv2.polylines(canvas, [points], True, 0, thickness, cv2.LINE_AA)


def render_topology_boundary(
    page,
    size: tuple[int, int],
    scale: float,
    out_path: Path,
    outdoor_out_path: Path,
) -> dict:
    """Render structural vectors while excluding door swing curves."""
    width, height = size
    canvas = np.full((height, width), 255, np.uint8)
    outdoor_canvas = np.full((height, width), 255, np.uint8)
    drawings = page.get_drawings()
    counts = {
        "structure_items": 0,
        "window_straight_items": 0,
        "door_curves_omitted": 0,
    }

    for path in drawings:
        layer = path.get("layer") or ""
        structural = matches(layer, STRUCTURE_KEYS)
        outdoor = matches(layer, OUTDOOR_BOUNDARY_KEYS)
        window = matches(layer, WINDOW_KEYS)
        if not structural and not window:
            continue
        raw_width = float(path.get("width") or 0.5)
        thickness = max(1, int(round(raw_width * scale)))
        for item in path.get("items", []):
            if window and item[0] == "c":
                counts["door_curves_omitted"] += 1
                continue
            _draw_item(canvas, item, scale, page, thickness)
            if outdoor:
                _draw_item(outdoor_canvas, item, scale, page, thickness)
            key = "structure_items" if structural else "window_straight_items"
            counts[key] += 1
    Image.fromarray(canvas, "L").save(out_path)
    Image.fromarray(outdoor_canvas, "L").save(outdoor_out_path)
    return counts


def render_groups(pdf: Path, workdir: Path, dpi: int = 300) -> dict:
    import pymupdf as fitz

    doc = fitz.open(pdf)
    page = doc[0]
    matrix = fitz.Matrix(dpi / 72, dpi / 72)
    names = [config["text"] for config in doc.layer_ui_configs()]
    furniture_layers = match_layers(names, FURNITURE_KEYS)
    # Tianzheng can export nested entities from converted CAD blocks into the
    # exact OCG layer "0", even when the block is furniture. Keep this layer
    # separate so it can extend the white furniture cover without becoming
    # room-classification evidence.
    furniture_aux_layers = match_exact_layer(names, "0")
    terrace_layers = match_layers(names, TERRACE_KEYS)
    ocr_frame_layers = match_ocr_frame_layers(names)
    zone_groups = {
        f"zone_{category}": match_layers(names, keys)
        for category, keys in ZONE_LAYER_KEYS.items()
    }
    zone_layers = set().union(*zone_groups.values())
    unit_stair_layers = match_exact_layer(names, UNIT_STAIR_LAYER)
    # Use the explicit ownership layer as a public anchor, but keep its
    # presentation geometry visible in the full-source overlay.
    zone_groups["zone_public"] |= unit_stair_layers
    groups = {
        "wall": match_wall_layers(names),
        "furniture": furniture_layers,
        "furniture_aux": furniture_aux_layers,
        "text": match_layers(names, TEXT_KEYS),
        "ocr_frame": ocr_frame_layers,
        "core_objects": match_layers(names, CORE_OBJECT_KEYS) - unit_stair_layers,
        "terrace": terrace_layers,
        **zone_groups,
        # The final overlay is the complete source PDF, unchanged. Isolated
        # ZONE metadata is analysis-only and must not appear in the JPG.
        "full": set(names) - zone_layers,
    }
    for tag, layers in groups.items():
        render_ocg(page, doc, layers, matrix, workdir / f"render_{tag}.png")

    full = Image.open(workdir / "render_full.png")
    # Normalize every isolated OCG render before any NumPy/OpenCV operation.
    # Empty optional groups and non-empty OCG renders may differ by one pixel.
    for isolated in workdir.glob("render_*.png"):
        # This is an intentional OCR crop, not a full-canvas OCG render.
        # Keep its cropped dimensions for OCR and validate its own ROI later.
        if isolated.name == "render_text_ocr_roi.png":
            continue
        normalize_render_size(isolated, full.size)
    ocr_roi = detect_ocr_roi(
        workdir / "render_ocr_frame.png",
        full.size,
        dpi,
        next(iter(ocr_frame_layers), None),
    )
    vector_counts = render_topology_boundary(
        page,
        full.size,
        dpi / 72,
        workdir / "render_boundary.png",
        workdir / "render_outdoor_boundary.png",
    )
    set_vis(doc, set(names))
    manifest = {
        "pipeline_version": PIPELINE_VERSION,
        "source": str(pdf.resolve()),
        "source_sha256": sha256_file(pdf),
        "dpi": dpi,
        "size": list(full.size),
        "layers": names,
        "groups": {tag: sorted(layers) for tag, layers in groups.items()},
        "ocr_roi": ocr_roi,
        "topology": vector_counts,
    }
    (workdir / "render_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def layer_ink(path: Path, threshold: int = 245) -> np.ndarray:
    image = np.array(Image.open(path).convert("RGB"))
    return image.min(axis=2) < threshold


def evidence_counts(
    labels: np.ndarray, path: Path, exclude: np.ndarray | None = None
) -> np.ndarray:
    ink = layer_ink(path)
    if exclude is not None:
        ink &= ~exclude
    return np.bincount(labels[ink], minlength=int(labels.max()) + 1)


def close_small_wall_gaps(path: Path, dpi: int) -> tuple[np.ndarray, np.ndarray, int]:
    """Close only small raster gaps in WALL linework before segmentation."""
    wall = layer_ink(path).astype(np.uint8)
    tolerance = max(1, int(round(3 * dpi / 300)))
    size = tolerance * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    repaired = cv2.morphologyEx(wall, cv2.MORPH_CLOSE, kernel).astype(bool)
    return wall.astype(bool), repaired, tolerance


def close_small_outdoor_gaps(mask: np.ndarray, dpi: int) -> np.ndarray:
    """Close tiny gaps between vectorized dashed railing segments for topology."""
    tolerance = max(2, int(round(5 * dpi / 300)))
    size = tolerance * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    return cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, kernel).astype(bool)


def choose_background(labels: np.ndarray, stats: np.ndarray) -> int:
    corners = [labels[0, 0], labels[0, -1], labels[-1, 0], labels[-1, -1]]
    nonzero = [int(value) for value in corners if value]
    if nonzero:
        return max(set(nonzero), key=nonzero.count)
    return int(np.argmax(stats[1:, cv2.CC_STAT_AREA]) + 1)


def component_ranks(stats: np.ndarray) -> tuple[dict[int, int], dict[int, int]]:
    component_ids = np.arange(1, len(stats))
    order = component_ids[np.argsort(-stats[1:, cv2.CC_STAT_AREA])]
    rank_of = {int(component): rank for rank, component in enumerate(order)}
    component_of_rank = {rank: int(component) for rank, component in enumerate(order)}
    return rank_of, component_of_rank


def ranks_for(components: set[int], rank_of: dict[int, int]) -> list[int]:
    return sorted(rank_of[component] for component in components if component in rank_of)


def write_audit(
    workdir: Path,
    labels: np.ndarray,
    centroids: np.ndarray,
    rank_of: dict[int, int],
    bedroom: set[int],
    public: set[int],
    core: set[int],
    terrace: set[int],
    review: set[int],
) -> None:
    height, width = labels.shape
    audit = np.full((height, width, 3), 255, np.uint8)
    for components, color in [
        (bedroom, AUDIT_BEDROOM),
        (public, AUDIT_PUBLIC),
        (core, AUDIT_CORE),
        (terrace, AUDIT_TERRACE),
        (review, AUDIT_REVIEW),
    ]:
        if components:
            audit[np.isin(labels, list(components))] = color

    boundary = np.array(Image.open(workdir / "render_boundary.png").convert("L")) < 245
    text = layer_ink(workdir / "render_text.png")
    audit[boundary] = 0
    audit[text] = 30
    image = Image.fromarray(audit, "RGB")
    draw = ImageDraw.Draw(image)
    for component in sorted(bedroom | public | core | terrace | review):
        cx, cy = centroids[component]
        rank = rank_of[component]
        draw.rectangle([cx - 12, cy - 9, cx + 13, cy + 10], fill="white", outline="black")
        draw.text((cx - 8, cy - 7), str(rank), fill="black")
    image.save(workdir / "audit_topology.png")
    image.resize((1400, int(height * 1400 / width))).save(workdir / "audit_preview.png")


def cmd_inspect(pdf: Path) -> None:
    import pymupdf as fitz

    doc = fitz.open(pdf)
    print("pages:", len(doc))
    for page in doc:
        print("page", page.number, "rect:", page.rect, "rotation:", page.rotation)
    names = [config["text"] for config in doc.layer_ui_configs()]
    print("layers:", json.dumps(names, ensure_ascii=False))
    by_layer: dict[str, dict[str, int]] = {}
    for path in doc[0].get_drawings():
        layer = path.get("layer") or "<none>"
        counts = by_layer.setdefault(layer, {})
        for item in path.get("items", []):
            counts[item[0]] = counts.get(item[0], 0) + 1
    print("vector item types:", json.dumps(by_layer, ensure_ascii=False, indent=2))


def cmd_render(pdf: Path, workdir: Path, dpi: int, quiet: bool = False) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    manifest = render_groups(pdf, workdir, dpi)
    if not quiet:
        print(json.dumps(manifest["topology"], ensure_ascii=False))
    return manifest


def cmd_segment(workdir: Path, dilate: int = 2, quiet: bool = False) -> dict:
    manifest = json.loads((workdir / "render_manifest.json").read_text(encoding="utf-8"))
    boundary = np.array(Image.open(workdir / "render_boundary.png").convert("L")) < 200
    wall, repaired_wall, wall_gap_tolerance = close_small_wall_gaps(
        workdir / "render_wall.png", int(manifest["dpi"])
    )
    boundary |= repaired_wall
    # Dashed rail segments are linework only, but their raster gaps must not
    # leak an exterior domain into the adjacent indoor component.
    outdoor_boundary = layer_ink(workdir / "render_outdoor_boundary.png")
    boundary |= close_small_outdoor_gaps(outdoor_boundary, int(manifest["dpi"]))
    wall_audit = np.full((*wall.shape, 3), 255, np.uint8)
    wall_audit[wall] = (0, 0, 0)
    wall_audit[repaired_wall & ~wall] = (220, 40, 40)
    Image.fromarray(wall_audit, "RGB").save(workdir / "audit_wall_gap_close.png")
    ink = cv2.dilate(boundary.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=dilate).astype(bool)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats((~ink).astype(np.uint8), 8)
    np.save(workdir / "seg_ink.npy", ink)
    np.save(workdir / "seg_lab.npy", labels)
    np.save(workdir / "seg_stats.npy", stats)
    rank_of, _ = component_ranks(stats)
    background = choose_background(labels, stats)

    # Railing/BALCONY strokes are topology only. They must never provide floor
    # evidence by themselves, especially when drawn as dashed lines.
    evidence = {
        "furniture": evidence_counts(labels, workdir / "render_furniture.png"),
        "text": evidence_counts(labels, workdir / "render_text.png"),
        "core": evidence_counts(labels, workdir / "render_core_objects.png"),
        "terrace": evidence_counts(
            labels, workdir / "render_terrace.png", exclude=outdoor_boundary
        ),
        **{
            f"zone_{category}": evidence_counts(
                labels, workdir / f"render_zone_{category}.png"
            )
            for category in ZONE_LAYER_KEYS
        },
    }
    minimum_area = max(200, int(labels.size * 0.00004))
    significant = {
        component
        for component in range(1, count)
        if component != background and stats[component, cv2.CC_STAT_AREA] >= minimum_area
    }

    def touched(kind: str, minimum_pixels: int = 8) -> set[int]:
        return {
            component
            for component in significant
            if evidence[kind][component] >= minimum_pixels
        }

    def touched_by_coverage(
        kind: str,
        minimum_coverage: float,
        minimum_pixels: int = 8,
    ) -> set[int]:
        """Accept layer-only evidence only when it materially covers the domain."""
        return {
            component
            for component in significant
            if evidence[kind][component]
            >= max(
                minimum_pixels,
                int(np.ceil(stats[component, cv2.CC_STAT_AREA] * minimum_coverage)),
            )
        }

    zone = {
        category: touched(f"zone_{category}", minimum_pixels=2)
        for category in ZONE_LAYER_KEYS
    }
    membership_count: dict[int, int] = {}
    for components in zone.values():
        for component in components:
            membership_count[component] = membership_count.get(component, 0) + 1
    zone_conflicts = {
        component for component, memberships in membership_count.items() if memberships > 1
    }
    anchored = set().union(*zone.values())
    for components in zone.values():
        components -= zone_conflicts
    unanchored = significant - anchored

    bedroom = zone["bedroom"]
    # Terrace hatches or boundary strokes can cross small outdoor beam voids.
    # A few pixels are therefore not enough to prove that a closed domain is
    # terrace floor. Room labels can still override this conservative fallback
    # during auto-classification.
    terrace = zone["terrace"] | (
        touched_by_coverage("terrace", TERRACE_FALLBACK_MIN_COVERAGE) & unanchored
    )
    core = zone["core"] | ((touched("core") & unanchored) - terrace)
    outdoor_near = cv2.dilate(
        outdoor_boundary.astype(np.uint8),
        np.ones((31, 31), np.uint8),
        iterations=1,
    ).astype(bool)
    outdoor_components = set(np.unique(labels[outdoor_near]).tolist())
    # Furniture strokes can leak into the apron outside a dashed railing.
    # Keep those unlabeled outdoor components white; semantic room labels can
    # still override this conservative fallback during auto-classification.
    public = zone["public"] | (
        (touched("furniture") & unanchored) - core - terrace - outdoor_components
    )
    review = (
        (touched("text") & unanchored) - public - core - terrace
    ) | zone_conflicts
    keep_white = zone["keep_white"] | (
        significant - bedroom - public - core - terrace - review
    )

    segmentation_hash = sha256_array(ink)
    suggested = {
        "_meta": {
            "source_sha256": manifest["source_sha256"],
            "segmentation_sha256": segmentation_hash,
            "reviewed": False,
            "rule": "color confirmed floors only; unknown regions stay white",
        },
        "bedroom": ranks_for(bedroom, rank_of),
        "public": ranks_for(public, rank_of),
        "core": ranks_for(core, rank_of),
        "terrace": ranks_for(terrace, rank_of),
        "keep_white": ranks_for(keep_white, rank_of),
        "review": ranks_for(review, rank_of),
    }
    (workdir / "suggested_assign.json").write_text(
        json.dumps(suggested, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    rows = [
        "rank\tcomponent\tarea\tcx\tcy\tfurniture\ttext\tcore\tterrace"
        "\tzone_bedroom\tzone_public\tzone_core\tzone_terrace\tzone_keep_white\tstatus"
    ]
    for component in significant:
        if component in bedroom:
            status = "bedroom"
        elif component in terrace:
            status = "terrace"
        elif component in core:
            status = "core"
        elif component in public:
            status = "public"
        elif component in review:
            status = "review"
        else:
            status = "keep_white"
        cx, cy = centroids[component]
        rows.append(
            "\t".join(
                map(
                    str,
                    [
                        rank_of[component],
                        component,
                        int(stats[component, cv2.CC_STAT_AREA]),
                        int(cx),
                        int(cy),
                        int(evidence["furniture"][component]),
                        int(evidence["text"][component]),
                        int(evidence["core"][component]),
                        int(evidence["terrace"][component]),
                        int(evidence["zone_bedroom"][component]),
                        int(evidence["zone_public"][component]),
                        int(evidence["zone_core"][component]),
                        int(evidence["zone_terrace"][component]),
                        int(evidence["zone_keep_white"][component]),
                        status,
                    ],
                )
            )
        )
    (workdir / "component_audit.tsv").write_text("\n".join(rows), encoding="utf-8")
    write_audit(
        workdir, labels, centroids, rank_of, bedroom, public, core, terrace, review
    )
    report = {
        "pipeline_version": PIPELINE_VERSION,
        "dilate": dilate,
        "components": count - 1,
        "significant": len(significant),
        "bedroom_auto": len(bedroom),
        "public_auto": len(public),
        "core_auto": len(core),
        "terrace_auto": len(terrace),
        "terrace_fallback_min_coverage": TERRACE_FALLBACK_MIN_COVERAGE,
        "review_text_only": len(review),
        "kept_white": len(keep_white),
        "door_curves_omitted": manifest["topology"]["door_curves_omitted"],
        "wall_gap_tolerance_px": wall_gap_tolerance,
        "wall_gap_pixels_added": int(np.count_nonzero(repaired_wall & ~wall)),
        "zone_anchor_components": {
            category: len(components) for category, components in zone.items()
        },
        "zone_anchor_conflicts": len(zone_conflicts),
        "segmentation_sha256": segmentation_hash,
    }
    (workdir / "segment_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not quiet:
        print(json.dumps(report, ensure_ascii=False))
    return report


def normalize_label(text: str) -> str:
    text = text.replace("m²", "m2").replace("㎡", "m2")
    return re.sub(r"[\s\u3000,，。:：;；()（）\[\]【】<>《》·•]+", "", text)


def classify_label(
    text: str, unit_public: bool = False
) -> tuple[str | None, str, str | None]:
    normalized = normalize_label(text)
    if normalized in SHORT_CORE_LABELS:
        return "core", "low", normalized
    if normalized in SHORT_PUBLIC_LABELS:
        return "public", "low", normalized
    if normalized == "多功能斤":
        return "public", "medium", "多功能厅"
    candidates = sorted(
        (
            (keyword, category)
            for category, keywords in CATEGORY_KEYWORDS.items()
            for keyword in keywords
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for keyword, category in candidates:
        if keyword in normalized:
            # A generic stair label does not contradict explicit unit ownership.
            if unit_public and normalized in {"楼梯", "楼梯间"}:
                category = "public"
            confidence = "high" if len(keyword) >= 2 else "low"
            return category, confidence, keyword
    if "错层" in normalized and "平台" in normalized:
        return "terrace", "medium", "错层+平台"
    return None, "none", None


def is_faded_terrace_label(text: str) -> bool:
    """Layer-qualified terraces use a 30% opacity green tint."""
    normalized = normalize_label(text)
    return "层露台" in normalized or "下层露台" in normalized


def resolve_category_conflict(categories: set[str], evidence: list[dict]) -> str | None:
    """Resolve only a bedroom plus its connected balcony in one closed domain."""
    if not categories.issubset({"bedroom", "public"}) or "bedroom" not in categories:
        return None
    bedroom_evidence = [item for item in evidence if item.get("category") == "bedroom"]
    public_evidence = [item for item in evidence if item.get("category") == "public"]
    if (
        bedroom_evidence
        and public_evidence
        and all(item.get("matched_keyword") in {"阳台", "书房"} for item in public_evidence)
        and any(item.get("matched_keyword") == "阳台" for item in public_evidence)
    ):
        return "bedroom"
    return None


def extract_vector_labels(manifest: dict) -> list[dict]:
    import pymupdf as fitz

    doc = fitz.open(manifest["source"])
    page = doc[0]
    scale = float(manifest["dpi"]) / 72.0
    roi = manifest.get("ocr_roi", {})
    roi_bbox = roi.get("bbox", [0, 0, *manifest["size"]])
    roi_x0, roi_y0, roi_x1, roi_y1 = map(float, roi_bbox)
    roi_regions = [
        tuple(map(float, region["bbox"]))
        for region in roi.get("regions", [])
        if region.get("bbox")
    ]
    labels = []
    text_dict = page.get_text("dict")
    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [span for span in line.get("spans", []) if span.get("text", "").strip()]
            if not spans:
                continue
            text = "".join(span["text"] for span in spans)
            x0 = min(float(span["bbox"][0]) for span in spans) * scale
            y0 = min(float(span["bbox"][1]) for span in spans) * scale
            x1 = max(float(span["bbox"][2]) for span in spans) * scale
            y1 = max(float(span["bbox"][3]) for span in spans) * scale
            center_x = (x0 + x1) / 2
            center_y = (y0 + y1) / 2
            in_region = any(
                region_x0 <= center_x < region_x1
                and region_y0 <= center_y < region_y1
                for region_x0, region_y0, region_x1, region_y1 in roi_regions
            )
            if roi_regions:
                if not in_region:
                    continue
            elif not (roi_x0 <= center_x < roi_x1 and roi_y0 <= center_y < roi_y1):
                continue
            labels.append(
                {
                    "text": text,
                    "score": 1.0,
                    "box": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                    "source": "vector",
                }
            )
    return labels


def extract_ocr_labels(workdir: Path) -> tuple[list[dict], bool]:
    image_path = workdir / "render_text.png"
    image_hash = sha256_file(image_path)
    manifest = json.loads((workdir / "render_manifest.json").read_text(encoding="utf-8"))
    roi = manifest.get(
        "ocr_roi",
        {"source": "full_page", "bbox": [0, 0, *manifest["size"]], "regions": []},
    )
    regions = roi.get("regions") or [{"bbox": roi.get("bbox", [0, 0, *manifest["size"]])}]
    cache_path = workdir / "ocr_cache.json"
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        if (
            cache.get("pipeline_version") == PIPELINE_VERSION
            and cache.get("image_sha256") == image_hash
            and cache.get("ocr_roi") == roi
        ):
            return cache.get("labels", []), True
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise RuntimeError(
            "Chinese OCR requires rapidocr_onnxruntime; install scripts/requirements.txt"
        ) from exc

    text_image = Image.open(image_path).convert("RGB")
    roi_dir = workdir / "ocr_rois"
    roi_dir.mkdir(parents=True, exist_ok=True)
    engine = RapidOCR()
    labels = []
    for region_index, region in enumerate(regions):
        x0, y0, x1, y1 = map(int, region["bbox"])
        ocr_image = text_image.crop((x0, y0, x1, y1))
        roi_path = roi_dir / f"render_text_ocr_roi_{region_index:03d}.png"
        ocr_image.save(roi_path)
        result, _ = engine(str(roi_path))
        labels.extend(
            {
                "text": item[1],
                "score": float(item[2]),
                "box": [[x0 + float(x), y0 + float(y)] for x, y in item[0]],
                "source": "rapidocr",
            }
            for item in (result or [])
        )
    cache_path.write_text(
        json.dumps(
            {
                "pipeline_version": PIPELINE_VERSION,
                "image_sha256": image_hash,
                "ocr_roi": roi,
                "labels": labels,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return labels, False


def extract_component_ocr_labels(
    workdir: Path,
    labels: np.ndarray,
    stats: np.ndarray,
    component_of_rank: dict[int, int],
    candidate_ranks: set[int],
    segmentation_hash: str,
    dpi: int,
) -> tuple[list[dict], bool]:
    """Retry OCR on small text-only domains so one-character shaft labels survive."""
    image_path = workdir / "render_text.png"
    image_hash = sha256_file(image_path)
    cache_path = workdir / "component_ocr_cache.json"
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        if (
            cache.get("pipeline_version") == PIPELINE_VERSION
            and cache.get("image_sha256") == image_hash
            and cache.get("segmentation_sha256") == segmentation_hash
        ):
            return cache.get("labels", []), True

    text_image = np.array(Image.open(image_path).convert("RGB"))
    text_ink = text_image.min(axis=2) < 245
    text_counts = np.bincount(labels[text_ink], minlength=int(labels.max()) + 1)
    maximum_side = max(160, int(round(360 * dpi / 300)))
    padding = max(10, int(round(20 * dpi / 300)))
    search_radius = max(6, int(round(8 * dpi / 300)))
    scale = 4.0
    candidates = []
    for rank in sorted(candidate_ranks):
        component = component_of_rank.get(rank)
        if component is None or text_counts[component] < 8:
            continue
        x, y, width, height = map(int, stats[component, :4])
        if width > maximum_side or height > maximum_side:
            continue
        candidates.append((rank, component, x, y, width, height))

    output = []
    if candidates:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise RuntimeError(
                "Chinese OCR requires rapidocr_onnxruntime; install scripts/requirements.txt"
            ) from exc
        engine = RapidOCR()
        image_height, image_width = text_image.shape[:2]
        for rank, component, x, y, width, height in candidates:
            x0 = max(0, x - padding)
            y0 = max(0, y - padding)
            x1 = min(image_width, x + width + padding)
            y1 = min(image_height, y + height + padding)
            crop = text_image[y0:y1, x0:x1]
            enlarged = cv2.resize(
                crop,
                None,
                fx=scale,
                fy=scale,
                interpolation=cv2.INTER_CUBIC,
            )
            result, _ = engine(enlarged)
            for item in result or []:
                box = [
                    [x0 + float(px) / scale, y0 + float(py) / scale]
                    for px, py in item[0]
                ]
                mapped = component_for_box(box, labels, {component}, search_radius)
                if mapped != component:
                    continue
                output.append(
                    {
                        "text": item[1],
                        "score": float(item[2]),
                        "box": box,
                        "source": "rapidocr-component",
                        "component_rank": rank,
                    }
                )

    cache_path.write_text(
        json.dumps(
            {
                "pipeline_version": PIPELINE_VERSION,
                "image_sha256": image_hash,
                "segmentation_sha256": segmentation_hash,
                "labels": output,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return output, False


def extract_room_labels(workdir: Path, manifest: dict) -> tuple[list[dict], str, bool]:
    vector = extract_vector_labels(manifest)
    recognized = [item for item in vector if classify_label(item["text"])[0]]
    if len(recognized) >= 3:
        return vector, "vector", False
    ocr, cache_hit = extract_ocr_labels(workdir)
    return ocr, "rapidocr", cache_hit


def component_for_box(
    box: list[list[float]],
    labels: np.ndarray,
    valid_components: set[int],
    search_radius: int,
) -> int | None:
    height, width = labels.shape
    cx = int(round(sum(point[0] for point in box) / len(box)))
    cy = int(round(sum(point[1] for point in box) / len(box)))
    cx = min(width - 1, max(0, cx))
    cy = min(height - 1, max(0, cy))
    center_component = int(labels[cy, cx])
    if center_component in valid_components:
        return center_component

    x0 = max(0, int(np.floor(min(point[0] for point in box))) - search_radius)
    y0 = max(0, int(np.floor(min(point[1] for point in box))) - search_radius)
    x1 = min(width, int(np.ceil(max(point[0] for point in box))) + search_radius + 1)
    y1 = min(height, int(np.ceil(max(point[1] for point in box))) + search_radius + 1)
    values, counts = np.unique(labels[y0:y1, x0:x1], return_counts=True)
    candidates = [
        (int(count), int(component))
        for component, count in zip(values, counts)
        if int(component) in valid_components
    ]
    return max(candidates)[1] if candidates else None


def anchored_categories(workdir: Path) -> dict[int, set[str]]:
    result: dict[int, set[str]] = {}
    audit_path = workdir / "component_audit.tsv"
    if not audit_path.exists():
        return result
    with audit_path.open("r", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            rank = int(row["rank"])
            categories = {
                category
                for category in ZONE_LAYER_KEYS
                if int(row.get(f"zone_{category}", "0") or 0) > 0
            }
            if categories:
                result[rank] = categories
    return result


def infer_core_connector_ranks(
    labels: np.ndarray,
    stats: np.ndarray,
    outdoor_boundary: np.ndarray,
    component_of_rank: dict[int, int],
    core_ranks: set[int],
    candidate_ranks: set[int],
    excluded_ranks: set[int],
    dpi: int,
) -> set[int]:
    """Find unlabeled, floor-sized domains enclosed by multiple confirmed core spaces."""
    rank_of = {component: rank for rank, component in component_of_rank.items()}
    core_components = {
        component_of_rank[rank]
        for rank in core_ranks
        if rank in component_of_rank
    }
    if len(core_components) < 2:
        return set()

    adjacency_radius = max(4, int(round(8 * dpi / 300)))
    minimum_contact = max(10, int(round(20 * dpi / 300)))
    minimum_floor_radius = max(8, int(round(15 * dpi / 300)))
    minimum_area = max(2000, int(labels.size * 0.001))
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (adjacency_radius * 2 + 1, adjacency_radius * 2 + 1),
    )
    inferred = set()

    for rank in sorted(candidate_ranks - excluded_ranks):
        component = component_of_rank.get(rank)
        if component is None or stats[component, cv2.CC_STAT_AREA] < minimum_area:
            continue
        x, y, width, height = map(int, stats[component, :4])
        padding = adjacency_radius + 1
        x0 = max(0, x - padding)
        y0 = max(0, y - padding)
        x1 = min(labels.shape[1], x + width + padding)
        y1 = min(labels.shape[0], y + height + padding)
        local_labels = labels[y0:y1, x0:x1]
        local_outdoor_boundary = outdoor_boundary[y0:y1, x0:x1]
        component_mask = (local_labels == component).astype(np.uint8)
        interior_radius = cv2.distanceTransform(
            component_mask, cv2.DIST_L2, 5
        ).max()
        if interior_radius < minimum_floor_radius:
            continue

        expanded = cv2.dilate(component_mask, kernel)
        boundary_ring = (expanded > 0) & (component_mask == 0)
        if np.count_nonzero(boundary_ring & local_outdoor_boundary) >= 8:
            continue
        neighbor_values, neighbor_counts = np.unique(
            local_labels[
                (expanded > 0)
                & (local_labels != component)
                & (local_labels != 0)
            ],
            return_counts=True,
        )
        adjacent_core_ranks = {
            rank_of[int(neighbor)]
            for neighbor, contact in zip(neighbor_values, neighbor_counts)
            if int(neighbor) in core_components and int(contact) >= minimum_contact
        }
        if len(adjacent_core_ranks) >= 2:
            inferred.add(rank)
    return inferred


def write_ocr_audit(workdir: Path, labels_audit: list[dict], exceptions: list[dict]) -> None:
    image = Image.open(workdir / "render_full.png").convert("RGB")
    draw = ImageDraw.Draw(image)
    exception_ids = {item.get("label_index") for item in exceptions}
    for index, item in enumerate(labels_audit):
        if not item.get("category"):
            continue
        box = item["bbox"]
        xs = [point[0] for point in box]
        ys = [point[1] for point in box]
        color = "red" if index in exception_ids else "#0a7f3f"
        draw.rectangle([min(xs), min(ys), max(xs), max(ys)], outline=color, width=4)
        tag = f"{item['category']}:{item.get('component_rank', '?')}"
        draw.rectangle([min(xs), max(0, min(ys) - 20), min(xs) + 110, min(ys)], fill="white")
        draw.text((min(xs) + 2, max(0, min(ys) - 18)), tag, fill=color)
    image.save(workdir / "audit_ocr.png")
    preview_width = 1400
    image.resize((preview_width, int(image.height * preview_width / image.width))).save(
        workdir / "audit_ocr_preview.png"
    )


def write_exception_crops(workdir: Path, labels_audit: list[dict], exceptions: list[dict]) -> None:
    if not exceptions:
        return
    source = Image.open(workdir / "render_full.png").convert("RGB")
    crop_dir = workdir / "exceptions"
    crop_dir.mkdir(parents=True, exist_ok=True)
    for index, exception in enumerate(exceptions, 1):
        label_index = exception.get("label_index")
        if label_index is not None and label_index < len(labels_audit):
            box = labels_audit[label_index]["bbox"]
            cx = sum(point[0] for point in box) / len(box)
            cy = sum(point[1] for point in box) / len(box)
        elif exception.get("center"):
            cx, cy = exception["center"]
        else:
            cx, cy = source.width / 2, source.height / 2
        radius = 260
        crop = source.crop(
            (
                max(0, int(cx - radius)),
                max(0, int(cy - radius)),
                min(source.width, int(cx + radius)),
                min(source.height, int(cy + radius)),
            )
        )
        crop.save(crop_dir / f"{index:02d}_{exception['type']}.png")


def cmd_auto_classify(workdir: Path, out_path: Path | None = None, quiet: bool = False) -> dict:
    started = time.perf_counter()
    manifest = json.loads((workdir / "render_manifest.json").read_text(encoding="utf-8"))
    suggested = json.loads((workdir / "suggested_assign.json").read_text(encoding="utf-8"))
    labels = np.load(workdir / "seg_lab.npy", mmap_mode="r")
    stats = np.load(workdir / "seg_stats.npy")
    rank_of, component_of_rank = component_ranks(stats)
    category_names = ["bedroom", "public", "core", "terrace", "keep_white"]
    assignments = {name: set(suggested.get(name, [])) for name in category_names}
    unresolved = set(suggested.get("review", []))
    all_ranks = set().union(*assignments.values(), unresolved)
    valid_components = {
        component_of_rank[rank] for rank in all_ranks if rank in component_of_rank
    }
    anchors = anchored_categories(workdir)
    raw_labels, backend, cache_hit = extract_room_labels(workdir, manifest)
    labels_audit = []
    exceptions = []
    resolved_conflicts = []
    ignored_labels = []
    category_by_rank: dict[int, set[str]] = {}
    exception_ranks: set[int] = set()
    terrace_faded: set[int] = set()

    def center_of_rank(rank: int) -> list[int]:
        component = component_of_rank[rank]
        x, y, width, height = stats[component, :4]
        return [int(x + width / 2), int(y + height / 2)]

    search_radius = max(6, int(round(8 * int(manifest["dpi"]) / 300)))
    for raw in raw_labels:
        component = component_for_box(raw["box"], labels, valid_components, search_radius)
        rank = rank_of.get(component) if component is not None else None
        category, keyword_confidence, keyword = classify_label(
            raw["text"], unit_public=anchors.get(rank) == {"public"}
        )
        item = {
            "text": raw["text"],
            "normalized": normalize_label(raw["text"]),
            "bbox": raw["box"],
            "component_rank": rank,
            "category": category,
            "confidence": keyword_confidence,
            "ocr_score": round(float(raw["score"]), 4),
            "matched_keyword": keyword,
            "source": raw["source"],
        }
        label_index = len(labels_audit)
        labels_audit.append(item)
        if category is None:
            continue
        if rank is None:
            if (
                category == "keep_white"
                or "出入口" in item["normalized"]
                or item["normalized"].endswith("出口")
            ):
                item["ignored_without_component"] = True
                ignored_labels.append(label_index)
                continue
            exceptions.append(
                {"type": "label_without_component", "label_index": label_index, "text": raw["text"]}
            )
            continue
        category_by_rank.setdefault(rank, set()).add(category)
        if category == "terrace" and is_faded_terrace_label(raw["text"]):
            terrace_faded.add(rank)

    component_labels, component_cache_hit = extract_component_ocr_labels(
        workdir,
        labels,
        stats,
        component_of_rank,
        unresolved - set(category_by_rank),
        suggested["_meta"]["segmentation_sha256"],
        int(manifest["dpi"]),
    )
    for raw in component_labels:
        rank = int(raw["component_rank"])
        category, keyword_confidence, keyword = classify_label(
            raw["text"], unit_public=anchors.get(rank) == {"public"}
        )
        labels_audit.append(
            {
                "text": raw["text"],
                "normalized": normalize_label(raw["text"]),
                "bbox": raw["box"],
                "component_rank": rank,
                "category": category,
                "confidence": keyword_confidence,
                "ocr_score": round(float(raw["score"]), 4),
                "matched_keyword": keyword,
                "source": raw["source"],
            }
        )
        if category is not None:
            category_by_rank.setdefault(rank, set()).add(category)
            if category == "terrace" and is_faded_terrace_label(raw["text"]):
                terrace_faded.add(rank)

    for rank, categories in sorted(category_by_rank.items()):
        if len(categories) > 1:
            evidence = [
                item for item in labels_audit if item.get("component_rank") == rank
            ]
            resolved_category = resolve_category_conflict(categories, evidence)
            anchor_categories = anchors.get(rank, set())
            if resolved_category is not None and (
                not anchor_categories or anchor_categories == {resolved_category}
            ):
                for name in category_names:
                    assignments[name].discard(rank)
                assignments[resolved_category].add(rank)
                unresolved.discard(rank)
                resolved_conflicts.append(
                    {
                        "type": "bedroom_connected_balcony",
                        "component_rank": rank,
                        "categories": sorted(categories),
                        "resolved_as": resolved_category,
                        "center": center_of_rank(rank),
                    }
                )
                continue
            exceptions.append(
                {
                    "type": "cross_category_conflict",
                    "component_rank": rank,
                    "categories": sorted(categories),
                    "center": center_of_rank(rank),
                }
            )
            unresolved.add(rank)
            exception_ranks.add(rank)
            continue
        category = next(iter(categories))
        anchor_categories = anchors.get(rank, set())
        if anchor_categories and category not in anchor_categories:
            exceptions.append(
                {
                    "type": "zone_anchor_conflict",
                    "component_rank": rank,
                    "ocr_category": category,
                    "zone_categories": sorted(anchor_categories),
                    "center": center_of_rank(rank),
                }
            )
            unresolved.add(rank)
            exception_ranks.add(rank)
            continue
        for name in category_names:
            assignments[name].discard(rank)
        assignments[category].add(rank)
        unresolved.discard(rank)

    defaulted_keep_white = []
    for rank in sorted(unresolved):
        if rank in exception_ranks:
            continue
        assignments["keep_white"].add(rank)
        defaulted_keep_white.append(rank)
    unresolved -= set(defaulted_keep_white)

    explicit_keep_white = {
        rank
        for rank, categories in category_by_rank.items()
        if "keep_white" in categories
    } | {
        rank
        for rank, categories in anchors.items()
        if "keep_white" in categories
    }
    inferred_core = infer_core_connector_ranks(
        labels,
        stats,
        layer_ink(workdir / "render_outdoor_boundary.png"),
        component_of_rank,
        assignments["core"],
        assignments["keep_white"],
        explicit_keep_white,
        int(manifest["dpi"]),
    )
    assignments["keep_white"] -= inferred_core
    assignments["core"] |= inferred_core
    defaulted_keep_white = [
        rank for rank in defaulted_keep_white if rank not in inferred_core
    ]
    terrace_faded &= assignments["terrace"]

    reviewed = not exceptions
    output = {
        "_meta": {
            "pipeline_version": PIPELINE_VERSION,
            "source_sha256": manifest["source_sha256"],
            "segmentation_sha256": suggested["_meta"]["segmentation_sha256"],
            "reviewed": reviewed,
            "classification_backend": backend,
            "ocr_cache_hit": cache_hit,
            "component_ocr_cache_hit": component_cache_hit,
            "terrace_faded_alpha": TERRACE_FADED_ALPHA,
            "rule": "room labels classify closed domains; bedroom-connected balconies use bedroom finish; single-label water shafts are building-public core; unknown regions stay white",
        },
        **{name: sorted(values) for name, values in assignments.items()},
        "terrace_faded": sorted(terrace_faded),
        "review": sorted(unresolved),
        "inferred_core_connectors": sorted(inferred_core),
        "defaulted_keep_white": defaulted_keep_white,
        "ignored_labels": ignored_labels,
        "labels": labels_audit,
        "exceptions": exceptions,
        "resolved_conflicts": resolved_conflicts,
    }
    destination = out_path or (workdir / "auto_assign.json")
    destination.write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = {
        "pipeline_version": PIPELINE_VERSION,
        "status": "passed" if reviewed else "needs_review",
        "backend": backend,
        "ocr_cache_hit": cache_hit,
        "component_ocr_cache_hit": component_cache_hit,
        "labels_total": len(labels_audit),
        "labels_classified": sum(bool(item["category"]) for item in labels_audit),
        "assignments": {name: len(output[name]) for name in category_names},
        "terrace_faded": len(output["terrace_faded"]),
        "exceptions": len(exceptions),
        "resolved_conflicts": len(resolved_conflicts),
        "inferred_core_connectors": len(inferred_core),
        "defaulted_keep_white": len(defaulted_keep_white),
        "ignored_labels": len(ignored_labels),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "output": str(destination.resolve()),
    }
    (workdir / "auto_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_ocr_audit(workdir, labels_audit, exceptions)
    write_exception_crops(workdir, labels_audit, exceptions)
    if not quiet:
        print(json.dumps(report, ensure_ascii=False))
    return output


def make_texture(filename: str, size: tuple[int, int]) -> np.ndarray:
    source = np.array(Image.open(ASSETS / filename).convert("RGBA"))
    opaque = source[..., 3] > 200
    if np.all(opaque):
        # Prepared palette tiles are already complete artwork. Preserve the
        # whole swatch exactly instead of applying the legacy floor-plan crop.
        patch = source[..., :3].copy()
    else:
        ys, xs = np.where(opaque)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        margin_y = int((y1 - y0) * 0.08)
        margin_x = int((x1 - x0) * 0.08)
        patch = source[
            y0 + margin_y : y1 - margin_y,
            x0 + margin_x : x1 - margin_x,
            :3,
        ].copy()
        lightness = patch.mean(axis=2)
        patch[lightness > 240] = np.uint8(np.median(lightness) + 12)
    height, width = size
    patch_height, patch_width = patch.shape[:2]
    return np.tile(
        patch,
        (height // patch_height + 2, width // patch_width + 2, 1),
    )[:height, :width]


def furniture_fill_mask(paths: list[Path], material: np.ndarray) -> np.ndarray:
    ink = np.zeros(material.shape, np.uint8)
    for path in paths:
        ink |= layer_ink(path).astype(np.uint8)
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    ink = cv2.dilate(ink, np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(ink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    mask = np.zeros_like(ink)
    max_box_area = int(mask.size * 0.03)
    for contour in contours:
        _, _, width, height = cv2.boundingRect(contour)
        box_area = width * height
        if 30 <= box_area <= max_box_area:
            cv2.drawContours(mask, [contour], -1, 1, cv2.FILLED)
    return mask.astype(bool) & material


def cmd_compose(
    workdir: Path,
    assign_path: Path,
    out_path: Path,
    allow_unreviewed: bool,
    quiet: bool = False,
) -> None:
    assign = json.loads(assign_path.read_text(encoding="utf-8"))
    meta = assign.get("_meta", {})
    if not meta.get("reviewed") and not allow_unreviewed:
        raise ValueError("assignment is not reviewed; set _meta.reviewed=true after topology review")

    ink = np.load(workdir / "seg_ink.npy")
    labels = np.load(workdir / "seg_lab.npy")
    stats = np.load(workdir / "seg_stats.npy")
    segmentation_hash = sha256_array(ink)
    expected_hash = meta.get("segmentation_sha256")
    if expected_hash and expected_hash != segmentation_hash:
        raise ValueError("assignment belongs to a different segmentation; rerun review")

    _, component_of_rank = component_ranks(stats)

    def mask_of(ranks: list[int]) -> np.ndarray:
        components = [component_of_rank[rank] for rank in ranks]
        return np.isin(labels, components)

    rank_sets = {
        name: set(assign.get(name, []))
        for name in ["bedroom", "public", "core", "terrace", "keep_white"]
    }
    terrace_faded_ranks = set(assign.get("terrace_faded", []))
    if not terrace_faded_ranks.issubset(rank_sets["terrace"]):
        raise ValueError("terrace_faded ranks must be a subset of terrace ranks")
    material_names = ["bedroom", "public", "core", "terrace"]
    for index, left in enumerate(material_names):
        for right in material_names[index + 1 :]:
            overlap = rank_sets[left] & rank_sets[right]
            if overlap:
                raise ValueError(f"ranks assigned to both {left} and {right}: {sorted(overlap)}")

    bedroom = mask_of(assign.get("bedroom", []))
    public = mask_of(assign.get("public", []))
    core = mask_of(assign.get("core", []))
    terrace = mask_of(assign.get("terrace", []))
    terrace_faded = mask_of(sorted(terrace_faded_ranks)) if terrace_faded_ranks else np.zeros_like(terrace)
    height, width = labels.shape
    wood_texture = make_texture("wood_warm_gray.png", (height, width))
    public_texture = make_texture("public_stone_light_gray.png", (height, width))

    canvas = np.full((height, width, 3), 255, np.uint8)
    canvas[public] = public_texture[public]
    canvas[bedroom] = wood_texture[bedroom]
    canvas[core] = CORE_SOLID
    canvas[terrace] = TERRACE_SOLID
    if terrace_faded_ranks:
        faded_green = np.round(
            TERRACE_SOLID.astype(np.float32) * TERRACE_FADED_ALPHA
            + 255.0 * (1.0 - TERRACE_FADED_ALPHA)
        ).astype(np.uint8)
        canvas[terrace_faded] = faded_green
    material = bedroom | public
    furniture = furniture_fill_mask(
        [
            workdir / "render_furniture.png",
            workdir / "render_furniture_aux.png",
        ],
        material,
    )
    canvas[furniture] = 255

    linework = np.array(Image.open(workdir / "render_full.png").convert("RGB"), dtype=np.float32) / 255.0
    output = (canvas.astype(np.float32) * linework).clip(0, 255).astype(np.uint8)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(output, "RGB").save(out_path, quality=96)
    Image.fromarray((furniture.astype(np.uint8) * 255), "L").save(workdir / "furniture_mask.png")
    if not quiet:
        print("saved", out_path)


def render_cache_current(pdf: Path, workdir: Path, dpi: int) -> bool:
    manifest_path = workdir / "render_manifest.json"
    if not manifest_path.exists():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    required = [
        "render_full.png", "render_boundary.png", "render_wall.png",
        "render_outdoor_boundary.png",
        "render_furniture.png", "render_furniture_aux.png",
        "render_text.png", "render_core_objects.png",
        "render_terrace.png", "render_ocr_frame.png",
    ]
    return (
        manifest.get("pipeline_version") == PIPELINE_VERSION
        and manifest.get("source_sha256") == sha256_file(pdf)
        and int(manifest.get("dpi", 0)) == dpi
        and all((workdir / name).exists() for name in required)
    )


def segment_cache_current(workdir: Path, dilate: int) -> bool:
    report_path = workdir / "segment_report.json"
    if not report_path.exists():
        return False
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    required = ["seg_ink.npy", "seg_lab.npy", "seg_stats.npy", "suggested_assign.json"]
    return (
        report.get("pipeline_version") == PIPELINE_VERSION
        and int(report.get("dilate", -1)) == dilate
        and all((workdir / name).exists() for name in required)
    )


def validate_output_image(path: Path, expected_size: list[int]) -> None:
    with Image.open(path) as image:
        image.load()
        if list(image.size) != expected_size:
            raise ValueError(
                f"output size {list(image.size)} does not match render size {expected_size}"
            )


def batch_one(
    pdf: Path,
    output_dir: Path,
    dpi: int,
    dilate: int,
    overwrite: bool,
) -> dict:
    started = time.perf_counter()
    workdir = output_dir / pdf.stem
    output_path = output_dir / f"{pdf.stem}_填色.jpg"
    result = {
        "source": str(pdf.resolve()),
        "workdir": str(workdir.resolve()),
        "output": str(output_path.resolve()),
    }
    try:
        # A collision-safe rerun does not need to reopen, rasterize, segment,
        # or OCR an already delivered JPG. Use --overwrite when regeneration
        # is intended.
        if output_path.exists() and not overwrite:
            exceptions = 0
            report_path = workdir / "auto_report.json"
            if report_path.exists():
                try:
                    exceptions = int(json.loads(report_path.read_text(encoding="utf-8")).get("exceptions", 0))
                except (OSError, ValueError, json.JSONDecodeError):
                    exceptions = 0
            result.update(
                {
                    "status": "output_exists",
                    "exceptions": exceptions,
                    "render_cache_hit": None,
                    "segment_cache_hit": None,
                }
            )
            result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
            return result
        workdir.mkdir(parents=True, exist_ok=True)
        render_hit = render_cache_current(pdf, workdir, dpi)
        if not render_hit:
            cmd_render(pdf, workdir, dpi, quiet=True)
        segment_hit = segment_cache_current(workdir, dilate)
        if not segment_hit:
            cmd_segment(workdir, dilate, quiet=True)
        auto = cmd_auto_classify(workdir, quiet=True)
        exceptions = auto.get("exceptions", [])
        if exceptions:
            status = "needs_review"
        elif output_path.exists() and not overwrite:
            status = "output_exists"
        else:
            cmd_compose(
                workdir,
                workdir / "auto_assign.json",
                output_path,
                allow_unreviewed=False,
                quiet=True,
            )
            manifest = json.loads(
                (workdir / "render_manifest.json").read_text(encoding="utf-8")
            )
            validate_output_image(output_path, manifest["size"])
            status = "passed"
        result.update(
            {
                "status": status,
                "exceptions": len(exceptions),
                "resolved_conflicts": len(auto.get("resolved_conflicts", [])),
                "render_cache_hit": render_hit,
                "segment_cache_hit": segment_hit,
            }
        )
    except Exception as exc:
        result.update({"status": "failed", "exceptions": 1, "error": str(exc)})
    result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    return result


def write_contact_sheet(output_dir: Path, results: list[dict]) -> Path | None:
    entries = []
    for result in results:
        output_path = Path(result["output"])
        workdir = Path(result["workdir"])
        preview = output_path if output_path.exists() else workdir / "audit_ocr_preview.png"
        if preview.exists():
            entries.append((result, preview))
    if not entries:
        return None
    cell_width, cell_height, label_height = 700, 420, 34
    columns = 2
    rows = (len(entries) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * cell_width, rows * (cell_height + label_height)), "white")
    draw = ImageDraw.Draw(sheet)
    for index, (result, path) in enumerate(entries):
        image = Image.open(path).convert("RGB")
        image.thumbnail((cell_width, cell_height))
        x = (index % columns) * cell_width + (cell_width - image.width) // 2
        y = (index // columns) * (cell_height + label_height)
        sheet.paste(image, (x, y))
        draw.text(
            ((index % columns) * cell_width + 8, y + cell_height + 8),
            f"{index + 1}. {result['status']}  exceptions={result['exceptions']}",
            fill="black",
        )
    destination = output_dir / "contact_sheet.jpg"
    sheet.save(destination, quality=92)
    return destination


def clean_delivery_intermediates(output_dir: Path, results: list[dict]) -> None:
    """Leave only delivered JPGs in the user-facing output directory."""
    for result in results:
        workdir = Path(result["workdir"])
        if workdir.exists() and workdir.is_dir():
            shutil.rmtree(workdir, ignore_errors=True)
    for name in ("batch_report.json", "contact_sheet.jpg"):
        path = output_dir / name
        if path.exists() and path.is_file():
            path.unlink()


def cmd_batch(
    input_dir: Path,
    output_dir: Path,
    dpi: int,
    dilate: int,
    workers: int,
    overwrite: bool,
    keep_reports: bool = False,
) -> dict:
    pdfs = sorted(input_dir.glob("*.pdf"))
    if not pdfs:
        raise ValueError(f"no PDF files found in {input_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    results = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(batch_one, pdf, output_dir, dpi, dilate, overwrite): pdf
            for pdf in pdfs
        }
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            print(
                f"{Path(result['source']).name}\t{result['status']}\t"
                f"exceptions={result['exceptions']}\t{result['elapsed_seconds']}s\t"
                f"{result['output']}"
            )
    results.sort(key=lambda item: item["source"])
    contact_sheet = write_contact_sheet(output_dir, results) if keep_reports else None
    report = {
        "pipeline_version": PIPELINE_VERSION,
        "input_dir": str(input_dir.resolve()),
        "output_dir": str(output_dir.resolve()),
        "files": len(results),
        "passed": sum(item["status"] == "passed" for item in results),
        "needs_review": sum(item["status"] == "needs_review" for item in results),
        "failed": sum(item["status"] == "failed" for item in results),
        "resolved_conflicts": sum(
            item.get("resolved_conflicts", 0) for item in results
        ),
        "output_exists": sum(item["status"] == "output_exists" for item in results),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "contact_sheet": str(contact_sheet.resolve()) if contact_sheet else None,
        "results": results,
    }
    if keep_reports:
        report_path = output_dir / "batch_report.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    else:
        clean_delivery_intermediates(output_dir, results)
    print(json.dumps({key: report[key] for key in ["files", "passed", "needs_review", "failed", "elapsed_seconds"]}, ensure_ascii=False))
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("inspect")
    command.add_argument("pdf", type=Path)
    command = commands.add_parser("render")
    command.add_argument("pdf", type=Path)
    command.add_argument("workdir", type=Path)
    command.add_argument("--dpi", type=int, default=300)
    command = commands.add_parser("segment")
    command.add_argument("workdir", type=Path)
    command.add_argument("--dilate", type=int, default=2)
    command = commands.add_parser("auto-classify")
    command.add_argument("workdir", type=Path)
    command.add_argument("--out", type=Path)
    command = commands.add_parser("compose")
    command.add_argument("workdir", type=Path)
    command.add_argument("assign", type=Path)
    command.add_argument("out", type=Path)
    command.add_argument("--allow-unreviewed", action="store_true")
    command = commands.add_parser("batch")
    command.add_argument("input_dir", type=Path)
    command.add_argument(
        "output_dir", type=Path, nargs="?",
        help="Delivery folder; defaults to INPUT_DIR/填色",
    )
    command.add_argument("--dpi", type=int, default=300)
    command.add_argument("--dilate", type=int, default=2)
    command.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    command.add_argument("--overwrite", action="store_true")
    command.add_argument(
        "--keep-reports", action="store_true",
        help="Keep JSON audits and contact_sheet.jpg for debugging",
    )
    args = parser.parse_args()

    if args.command == "inspect":
        cmd_inspect(args.pdf)
    elif args.command == "render":
        cmd_render(args.pdf, args.workdir, args.dpi)
    elif args.command == "segment":
        cmd_segment(args.workdir, args.dilate)
    elif args.command == "auto-classify":
        cmd_auto_classify(args.workdir, args.out)
    elif args.command == "compose":
        cmd_compose(args.workdir, args.assign, args.out, args.allow_unreviewed)
    elif args.command == "batch":
        output_dir = args.output_dir or (args.input_dir / "填色")
        cmd_batch(
            args.input_dir,
            output_dir,
            args.dpi,
            args.dilate,
            args.workers,
            args.overwrite,
            args.keep_reports,
        )


if __name__ == "__main__":
    main()



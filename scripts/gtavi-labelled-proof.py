#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "Pillow",
# ]
# ///
"""Create a labelled GTA VI map preview and an A4 tiling proof image."""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
PREVIEW_DIR = ROOT / "outputs" / "preview"
BASE_IMAGE = PREVIEW_DIR / "day-full-map.png"

DATA_ROOT = "https://jeanropke.github.io/GTAVIMap/data/gtavi/"
DATA_URLS = {
    "regions": DATA_ROOT + "regions.json",
    "gas_stations": DATA_ROOT + "native-gas-stations.json",
    "transport": DATA_ROOT + "native-transport-garages.json",
    "establishments": DATA_ROOT + "native-establishments.json",
}

FULL_WIDTH = 2048
FULL_HEIGHT = 2048
CROP_BOX = (410, 246, 1782, 1864)
UPSCALE = 2
PREVIEW_SIZE = (
    (CROP_BOX[2] - CROP_BOX[0]) * UPSCALE,
    (CROP_BOX[3] - CROP_BOX[1]) * UPSCALE,
)

MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_CATEGORIES = 256
MAX_MARKERS_PER_CATEGORY = 50_000
MAX_MARKERS_PER_FILE = 100_000
MAX_NATIVE_COORD_ABS = 1_000_000
MAX_TEXT_LENGTH = 512

MAJOR_REGION_LIMIT = 7
REGIONAL_LIMIT = 27

PAGE_WIDTH_MM = 200
PAGE_HEIGHT_MM = 287
OVERLAP_MM = 10
PAGE_STEP_X_MM = PAGE_WIDTH_MM - OVERLAP_MM
PAGE_STEP_Y_MM = PAGE_HEIGHT_MM - OVERLAP_MM
PROOF_SCALE = 2
PROOF_MAP_SIZE = (
    (3 * PAGE_STEP_X_MM + PAGE_WIDTH_MM) * PROOF_SCALE,
    (3 * PAGE_STEP_Y_MM + PAGE_HEIGHT_MM) * PROOF_SCALE,
)
PROOF_CANVAS_SIZE = (1680, 2600)

POI_STYLE = {
    "gas": {"label": "Gas stations", "color": (239, 132, 35), "shape": "circle"},
    "train": {"label": "Train stations", "color": (28, 65, 111), "shape": "square"},
    "ferry": {"label": "Ferry terminals", "color": (30, 181, 203), "shape": "triangle"},
    "gun": {"label": "Gun stores", "color": (206, 53, 65), "shape": "diamond"},
}
POI_ORDER = ("gas", "train", "ferry", "gun")


class DataError(ValueError):
    """Raised when downloaded map data does not match the expected schema."""


@dataclass(frozen=True)
class MapPoint:
    category: str
    category_key: str
    name: str | None
    native_x: float
    native_y: float
    map_x: float
    map_y: float
    importance: str | None = None


@dataclass(frozen=True)
class LabelPlacement:
    point: MapPoint
    xy: tuple[int, int]
    text_bounds: tuple[int, int, int, int]
    padded_bounds: tuple[int, int, int, int]
    font: ImageFont.ImageFont
    stroke_width: int
    center: tuple[float, float]


def fetch_categories(url: str) -> list[dict[str, Any]]:
    request = Request(
        url,
        headers={
            "User-Agent": "gtavi-labelled-proof/1.0",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    with urlopen(request, timeout=30) as response:
        content_length = response.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_JSON_BYTES:
                    raise DataError(f"JSON response exceeds {MAX_JSON_BYTES} bytes: {url}")
            except ValueError as exc:
                if isinstance(exc, DataError):
                    raise
        payload = response.read(MAX_JSON_BYTES + 1)

    if len(payload) > MAX_JSON_BYTES:
        raise DataError(f"JSON response exceeds {MAX_JSON_BYTES} bytes: {url}")
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataError(f"Could not parse JSON from {url}: {exc}") from exc

    if not isinstance(data, list):
        raise DataError(f"Expected a top-level category list from {url}")
    if len(data) > MAX_CATEGORIES:
        raise DataError(f"Too many categories in {url}: {len(data)}")

    total_markers = 0
    for category_index, category in enumerate(data):
        if not isinstance(category, dict):
            raise DataError(f"Category {category_index} in {url} is not an object")
        key = category.get("key")
        markers = category.get("markers")
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise DataError(f"Category {category_index} in {url} has an invalid key")
        if not isinstance(markers, list):
            raise DataError(f"Category {key!r} in {url} has no marker list")
        if len(markers) > MAX_MARKERS_PER_CATEGORY:
            raise DataError(f"Category {key!r} in {url} has too many markers")
        total_markers += len(markers)
        if total_markers > MAX_MARKERS_PER_FILE:
            raise DataError(f"Too many markers in {url}")
        for marker_index, marker in enumerate(markers):
            if not isinstance(marker, dict):
                raise DataError(
                    f"Marker {marker_index} in category {key!r} from {url} is not an object"
                )
    return data


def matching_categories(
    categories: list[dict[str, Any]], predicate: Any
) -> list[dict[str, Any]]:
    return [category for category in categories if predicate(category["key"].casefold())]


def require_categories(
    categories: list[dict[str, Any]], description: str, predicate: Any
) -> list[dict[str, Any]]:
    selected = matching_categories(categories, predicate)
    if not selected:
        keys = [category["key"] for category in categories]
        raise DataError(f"No {description} category found. Available keys: {keys}")
    return selected


def normalized_text(value: Any, description: str, *, required: bool = True) -> str | None:
    if not isinstance(value, str):
        if required:
            raise DataError(f"{description} is not text")
        return None
    text = " ".join(value.split())
    if not text:
        if required:
            raise DataError(f"{description} is empty")
        return None
    if len(text) > MAX_TEXT_LENGTH:
        raise DataError(f"{description} exceeds {MAX_TEXT_LENGTH} characters")
    return text


def finite_coordinate(value: Any, description: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataError(f"{description} is not a number")
    result = float(value)
    if not math.isfinite(result):
        raise DataError(f"{description} is not finite")
    if abs(result) > MAX_NATIVE_COORD_ABS:
        raise DataError(f"{description} is outside the accepted coordinate bound")
    return result


def marker_native_coordinates(
    marker: dict[str, Any], category_key: str, marker_index: int
) -> tuple[float, float]:
    anchor = marker.get("mapAnchor")
    if isinstance(anchor, dict) and "x" in anchor and "y" in anchor:
        raw_x, raw_y = anchor["x"], anchor["y"]
        source = "mapAnchor"
    else:
        raw_x, raw_y = marker.get("x"), marker.get("y")
        source = "marker"
    prefix = f"{category_key} marker {marker_index} {source}"
    return (
        finite_coordinate(raw_x, prefix + " x"),
        finite_coordinate(raw_y, prefix + " y"),
    )


def native_to_full_map(native_x: float, native_y: float) -> tuple[float, float]:
    map_x = (native_x + 15872) / 12
    map_y = (13312 - native_y) / 12
    if not math.isfinite(map_x) or not math.isfinite(map_y):
        raise DataError("Converted map coordinates are not finite")
    return map_x, map_y


def assert_native_transform() -> None:
    top_left = native_to_full_map(-15872, 13312)
    bottom_right = native_to_full_map(8704, -11264)
    assert top_left == (0.0, 0.0), f"Unexpected top-left transform: {top_left}"
    assert bottom_right == (2048.0, 2048.0), f"Unexpected bottom-right transform: {bottom_right}"


def marker_name(marker: dict[str, Any], *, region: bool, category_key: str, index: int) -> str | None:
    if region:
        return normalized_text(marker.get("title"), f"{category_key} marker {index} title")
    for field in ("title", "name", "label"):
        value = marker.get(field)
        if isinstance(value, str) and value.strip():
            return normalized_text(value, f"{category_key} marker {index} {field}", required=False)
    return None


def make_map_point(
    category: str,
    category_key: str,
    marker: dict[str, Any],
    marker_index: int,
    *,
    region: bool = False,
    importance: str | None = None,
) -> MapPoint:
    native_x, native_y = marker_native_coordinates(marker, category_key, marker_index)
    map_x, map_y = native_to_full_map(native_x, native_y)
    return MapPoint(
        category=category,
        category_key=category_key,
        name=marker_name(marker, region=region, category_key=category_key, index=marker_index),
        native_x=native_x,
        native_y=native_y,
        map_x=map_x,
        map_y=map_y,
        importance=importance,
    )


def point_is_in_full_extent(point: MapPoint) -> bool:
    return 0 <= point.map_x < FULL_WIDTH and 0 <= point.map_y < FULL_HEIGHT


def point_is_in_crop(point: MapPoint) -> bool:
    left, top, right, bottom = CROP_BOX
    return left <= point.map_x < right and top <= point.map_y < bottom


def point_report(point: MapPoint) -> dict[str, Any]:
    return {
        "category": point.category,
        "category_key": point.category_key,
        "name": point.name,
        "native_xy": [point.native_x, point.native_y],
        "full_map_xy": [point.map_x, point.map_y],
    }


def preview_position(point: MapPoint) -> tuple[float, float]:
    return (
        (point.map_x - CROP_BOX[0]) * UPSCALE,
        (point.map_y - CROP_BOX[1]) * UPSCALE,
    )


def font_for_size(size: int, *, bold: bool = False) -> ImageFont.ImageFont:
    if bold:
        candidates = (
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/Supplemental/Helvetica Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        )
    else:
        candidates = (
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except (OSError, ValueError):
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def draw_geometric_symbol(
    draw: ImageDraw.ImageDraw,
    category: str,
    center: tuple[float, float],
    radius: int,
    *,
    rgba: bool = False,
) -> None:
    style = POI_STYLE[category]
    cx, cy = center
    cx_i, cy_i = int(round(cx)), int(round(cy))
    color = style["color"]
    white = (255, 255, 255, 255) if rgba else (255, 255, 255)
    fill = (*color, 255) if rgba else color
    shape = style["shape"]

    def draw_shape(shape_radius: int, shape_fill: Any, outline: Any = None, width: int = 1) -> None:
        if shape == "circle":
            bounds = (
                cx_i - shape_radius,
                cy_i - shape_radius,
                cx_i + shape_radius,
                cy_i + shape_radius,
            )
            draw.ellipse(bounds, fill=shape_fill, outline=outline, width=width)
        elif shape == "square":
            bounds = (
                cx_i - shape_radius,
                cy_i - shape_radius,
                cx_i + shape_radius,
                cy_i + shape_radius,
            )
            draw.rectangle(bounds, fill=shape_fill, outline=outline, width=width)
        elif shape == "triangle":
            points = (
                (cx_i, cy_i - shape_radius - 1),
                (cx_i - shape_radius - 1, cy_i + shape_radius),
                (cx_i + shape_radius + 1, cy_i + shape_radius),
            )
            draw.polygon(points, fill=shape_fill)
            if outline is not None:
                draw.line((*points, points[0]), fill=outline, width=width, joint="curve")
        else:
            points = (
                (cx_i, cy_i - shape_radius - 1),
                (cx_i + shape_radius + 1, cy_i),
                (cx_i, cy_i + shape_radius + 1),
                (cx_i - shape_radius - 1, cy_i),
            )
            draw.polygon(points, fill=shape_fill)
            if outline is not None:
                draw.line((*points, points[0]), fill=outline, width=width, joint="curve")

    draw_shape(radius + 5, white)
    draw_shape(radius, fill, outline=white, width=max(2, radius // 4))


def rectangles_overlap(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def marker_obstacle(point: MapPoint, radius: int = 29) -> tuple[float, float, float, float]:
    cx, cy = preview_position(point)
    return (cx - radius, cy - radius, cx + radius, cy + radius)


def choose_day_legend_rect(
    image_size: tuple[int, int], poi_points: list[MapPoint], region_points: list[MapPoint]
) -> tuple[int, int, int, int]:
    width, height = image_size
    panel_width, panel_height, margin = 780, 170, 26
    positions = (
        (margin, margin),
        (width - margin - panel_width, margin),
        (margin, height - margin - panel_height),
        (width - margin - panel_width, height - margin - panel_height),
    )
    candidates = []
    for order, (x, y) in enumerate(positions):
        rect = (x, y, x + panel_width, y + panel_height)
        poi_hits = sum(rectangles_overlap(marker_obstacle(point, 24), rect) for point in poi_points)
        region_hits = 0
        for point in region_points:
            px, py = preview_position(point)
            if rect[0] <= px < rect[2] and rect[1] <= py < rect[3]:
                region_hits += 1
        candidates.append((poi_hits * 10 + region_hits * 3, poi_hits, region_hits, order, rect))
    return min(candidates)[-1]


def label_geometry(
    draw: ImageDraw.ImageDraw,
    name: str,
    font: ImageFont.ImageFont,
    stroke_width: int,
    center: tuple[float, float],
    padding: int,
) -> tuple[tuple[int, int], tuple[int, int, int, int], tuple[int, int, int, int]]:
    raw = draw.textbbox((0, 0), name, font=font, stroke_width=stroke_width)
    tx = int(round(center[0] - (raw[0] + raw[2]) / 2))
    ty = int(round(center[1] - (raw[1] + raw[3]) / 2))
    text_bounds = (tx + raw[0], ty + raw[1], tx + raw[2], ty + raw[3])
    padded_bounds = (
        text_bounds[0] - padding,
        text_bounds[1] - padding,
        text_bounds[2] + padding,
        text_bounds[3] + padding,
    )
    return (tx, ty), text_bounds, padded_bounds


def label_candidate_centers(
    anchor: tuple[float, float], text_width: int, text_height: int
) -> list[tuple[float, float]]:
    centers = [anchor]
    first_radius = max(42, int(max(text_width, text_height) / 2) + 32)
    for ring in range(8):
        radius = first_radius + ring * 42
        for direction in range(16):
            angle = 2 * math.pi * direction / 16
            centers.append(
                (anchor[0] + math.cos(angle) * radius, anchor[1] + math.sin(angle) * radius)
            )
    return centers


def layout_region_labels(
    image_size: tuple[int, int],
    major_points: list[MapPoint],
    regional_points: list[MapPoint],
    poi_points: list[MapPoint],
    legend_rect: tuple[int, int, int, int],
) -> tuple[list[LabelPlacement], list[str]]:
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    occupied: list[tuple[float, float, float, float]] = [legend_rect]
    occupied.extend(marker_obstacle(point) for point in poi_points)
    placements: list[LabelPlacement] = []
    omitted_regional: list[str] = []
    width, height = image_size

    ordered_points = [(point, True) for point in major_points]
    ordered_points.extend((point, False) for point in regional_points)
    for point, is_major in ordered_points:
        name = point.name
        if not name:
            raise DataError("A selected region has no source title")
        font = font_for_size(40 if is_major else 27, bold=is_major)
        stroke_width = 5 if is_major else 4
        raw = measure.textbbox((0, 0), name, font=font, stroke_width=stroke_width)
        text_width, text_height = raw[2] - raw[0], raw[3] - raw[1]
        anchor = preview_position(point)
        placed = None
        for center in label_candidate_centers(anchor, text_width, text_height):
            xy, text_bounds, padded = label_geometry(
                measure, name, font, stroke_width, center, padding=5 if is_major else 4
            )
            if padded[0] < 8 or padded[1] < 8 or padded[2] > width - 8 or padded[3] > height - 8:
                continue
            if any(rectangles_overlap(padded, existing) for existing in occupied):
                continue
            placed = LabelPlacement(
                point=point,
                xy=xy,
                text_bounds=text_bounds,
                padded_bounds=padded,
                font=font,
                stroke_width=stroke_width,
                center=center,
            )
            break

        if placed is None:
            if is_major:
                raise DataError(f"Could not place required major region label: {name}")
            omitted_regional.append(name)
            continue
        placements.append(placed)
        occupied.append(placed.padded_bounds)

    rendered_major = sum(placement.point.importance == "major" for placement in placements)
    if rendered_major != len(major_points):
        raise DataError(
            f"Only {rendered_major} of {len(major_points)} major region labels were rendered"
        )
    return placements, omitted_regional


def nearest_point_on_box(
    point: tuple[float, float], box: tuple[int, int, int, int]
) -> tuple[int, int]:
    x = min(max(point[0], box[0]), box[2])
    y = min(max(point[1], box[1]), box[3])
    return int(round(x)), int(round(y))


def draw_map_markers(image: Image.Image, points: list[MapPoint]) -> None:
    draw = ImageDraw.Draw(image)
    for point in points:
        draw_geometric_symbol(draw, point.category, preview_position(point), 17)


def draw_region_labels(image: Image.Image, placements: list[LabelPlacement]) -> None:
    draw = ImageDraw.Draw(image)
    for placement in placements:
        anchor = preview_position(placement.point)
        moved = math.hypot(placement.center[0] - anchor[0], placement.center[1] - anchor[1]) > 8
        if moved:
            end = nearest_point_on_box(anchor, placement.text_bounds)
            draw.line((anchor, end), fill=(255, 255, 255), width=8)
            draw.line((anchor, end), fill=(24, 39, 56), width=2)
    for placement in placements:
        major = placement.point.importance == "major"
        draw.text(
            placement.xy,
            placement.point.name or "",
            font=placement.font,
            fill=(18, 34, 51),
            stroke_width=placement.stroke_width,
            stroke_fill=(255, 255, 255),
        )


def draw_day_legend(
    image: Image.Image,
    rect: tuple[int, int, int, int],
    drawn_counts: dict[str, int],
    major_count: int,
    regional_count: int,
) -> None:
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    x0, y0, x1, y1 = rect
    draw.rounded_rectangle(
        rect,
        radius=18,
        fill=(255, 255, 255, 224),
        outline=(28, 47, 67, 220),
        width=3,
    )
    title_font = font_for_size(21, bold=True)
    item_font = font_for_size(23)
    note_font = font_for_size(19)
    draw.text((x0 + 20, y0 + 10), "POI symbols (shown within crop)", font=title_font, fill=(18, 35, 52, 255))

    entries = (
        ("gas", x0 + 24, y0 + 60),
        ("train", x0 + 404, y0 + 60),
        ("ferry", x0 + 24, y0 + 98),
        ("gun", x0 + 404, y0 + 98),
    )
    for category, icon_x, y in entries:
        draw_geometric_symbol(draw, category, (icon_x + 12, y + 12), 10, rgba=True)
        label = POI_STYLE[category]["label"]
        draw.text(
            (icon_x + 34, y),
            f"{label}: {drawn_counts[category]}",
            font=item_font,
            fill=(18, 35, 52, 255),
        )
    draw.text(
        (x0 + 20, y1 - 31),
        f"District names: {major_count} major, {regional_count} regional",
        font=note_font,
        fill=(18, 35, 52, 255),
    )
    image.paste(overlay, (0, 0), overlay)


def draw_proof_legend(
    draw: ImageDraw.ImageDraw,
    counts: dict[str, int],
    major_count: int,
    regional_count: int,
) -> None:
    font = font_for_size(21)
    starts = (80, 450, 870, 1230)
    for category, x in zip(POI_ORDER, starts):
        draw_geometric_symbol(draw, category, (x + 12, 158), 11)
        draw.text(
            (x + 35, 144),
            f"{POI_STYLE[category]['label']}: {counts[category]}",
            font=font,
            fill=(20, 37, 54),
            stroke_width=1,
            stroke_fill=(255, 255, 255),
        )
    note_font = font_for_size(20)
    draw.text(
        (80, 190),
        f"District names are direct source titles: {major_count} major, {regional_count} regional.",
        font=note_font,
        fill=(20, 37, 54),
        stroke_width=1,
        stroke_fill=(255, 255, 255),
    )


def add_page_guides(map_panel: Image.Image) -> Image.Image:
    assert map_panel.size == PROOF_MAP_SIZE, f"Unexpected proof map panel: {map_panel.size}"
    overlay = Image.new("RGBA", map_panel.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    page_w = PAGE_WIDTH_MM * PROOF_SCALE
    page_h = PAGE_HEIGHT_MM * PROOF_SCALE
    step_x = PAGE_STEP_X_MM * PROOF_SCALE
    step_y = PAGE_STEP_Y_MM * PROOF_SCALE
    assert (3 * step_x + page_w, 3 * step_y + page_h) == PROOF_MAP_SIZE
    page_font = font_for_size(18, bold=True)

    for row in range(4):
        for column in range(4):
            x = column * step_x
            y = row * step_y
            page_rect = (x, y, x + page_w - 1, y + page_h - 1)
            draw.rectangle(page_rect, outline=(23, 58, 79, 88), width=4)
            draw.rectangle(page_rect, outline=(255, 255, 255, 145), width=1)
            page_id = f"{chr(ord('A') + row)}{column + 1}"
            pill = (x + 8, y + 8, x + 58, y + 36)
            draw.rounded_rectangle(
                pill,
                radius=5,
                fill=(255, 255, 255, 185),
                outline=(25, 51, 72, 120),
                width=1,
            )
            draw.text((x + 16, y + 10), page_id, font=page_font, fill=(18, 39, 56, 255))

    map_panel.paste(overlay, (0, 0), overlay)
    return map_panel


def build_proof_image(
    labelled_map: Image.Image,
    ocean_color: tuple[int, int, int],
    drawn_counts: dict[str, int],
    major_count: int,
    regional_count: int,
) -> Image.Image:
    canvas = Image.new("RGB", PROOF_CANVAS_SIZE, ocean_color)
    draw = ImageDraw.Draw(canvas)
    title_font = font_for_size(43, bold=True)
    spec_font = font_for_size(25)
    draw.text(
        (80, 32),
        "Larger map with points of interest",
        font=title_font,
        fill=(20, 37, 54),
        stroke_width=1,
        stroke_fill=(255, 255, 255),
    )
    draw.text(
        (80, 94),
        "16 portrait A4 sheets | 4 columns x 4 rows | 77 x 111.8 cm | 10 mm overlap",
        font=spec_font,
        fill=(20, 37, 54),
        stroke_width=1,
        stroke_fill=(255, 255, 255),
    )
    draw_proof_legend(draw, drawn_counts, major_count, regional_count)

    map_width, map_height = PROOF_MAP_SIZE
    resized_height = int(round(labelled_map.height * map_width / labelled_map.width))
    resized = labelled_map.resize(
        (map_width, resized_height),
        resample=Image.Resampling.LANCZOS,
    )
    assert resized.size == (1540, 1816), f"Unexpected fitted crop dimensions: {resized.size}"
    map_panel = Image.new("RGB", PROOF_MAP_SIZE, ocean_color)
    inner_y = (map_height - resized_height) // 2
    map_panel.paste(resized, (0, inner_y))
    map_panel = add_page_guides(map_panel)

    map_x = (PROOF_CANVAS_SIZE[0] - map_width) // 2
    map_y = 240
    canvas.paste(map_panel, (map_x, map_y))
    draw.rectangle(
        (map_x, map_y, map_x + map_width - 1, map_y + map_height - 1),
        outline=(22, 54, 75),
        width=2,
    )

    footer_font = font_for_size(19)
    draw.text(
        (80, 2500),
        "Layout preview only. Final PDF needs higher-resolution tiles.",
        font=footer_font,
        fill=(20, 37, 54),
        stroke_width=1,
        stroke_fill=(255, 255, 255),
    )
    draw.text(
        (80, 2540),
        "Source: jeanropke.github.io/GTAVIMap (Jean Ropke) | © Rockstar Games",
        font=footer_font,
        fill=(20, 37, 54),
        stroke_width=1,
        stroke_fill=(255, 255, 255),
    )
    return canvas


def category_summary(categories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"key": category["key"], "marker_count": len(category["markers"])}
        for category in categories
    ]


def make_poi_points(
    categories: list[dict[str, Any]], category: str
) -> list[MapPoint]:
    points = []
    for selected_category in categories:
        key = selected_category["key"]
        for marker_index, marker in enumerate(selected_category["markers"]):
            points.append(make_map_point(category, key, marker, marker_index))
    return points


def main() -> None:
    assert_native_transform()

    with Image.open(BASE_IMAGE) as opened:
        assert opened.size == (FULL_WIDTH, FULL_HEIGHT), (
            f"Expected a 2048x2048 full archive image, got {opened.size}"
        )
        full_image = opened.convert("RGB")
    assert full_image.width == full_image.height == 2048
    crop = full_image.crop(CROP_BOX)
    assert crop.size == (1372, 1618), f"Unexpected crop dimensions: {crop.size}"
    assert PREVIEW_SIZE == (2744, 3236)
    labelled_map = crop.resize(
        PREVIEW_SIZE,
        resample=Image.Resampling.LANCZOS,
    )

    data = {name: fetch_categories(url) for name, url in DATA_URLS.items()}

    district_categories = require_categories(
        data["regions"], "districts", lambda key: key.strip() == "districts"
    )
    district_markers = [
        (category["key"], marker_index, marker)
        for category in district_categories
        for marker_index, marker in enumerate(category["markers"])
    ]
    major_sources = [
        item for item in district_markers
        if isinstance(item[2].get("importance"), str)
        and item[2]["importance"].strip().casefold() == "major"
    ]
    regional_sources = [
        item for item in district_markers
        if isinstance(item[2].get("importance"), str)
        and item[2]["importance"].strip().casefold() == "regional"
    ]
    if len(major_sources) < MAJOR_REGION_LIMIT:
        raise DataError(
            f"Expected {MAJOR_REGION_LIMIT} major districts, found {len(major_sources)}"
        )
    selected_major_sources = major_sources[:MAJOR_REGION_LIMIT]
    selected_regional_sources = regional_sources[:REGIONAL_LIMIT]

    major_points = [
        make_map_point(
            "regions",
            key,
            marker,
            index,
            region=True,
            importance="major",
        )
        for key, index, marker in selected_major_sources
    ]
    regional_points = [
        make_map_point(
            "regions",
            key,
            marker,
            index,
            region=True,
            importance="regional",
        )
        for key, index, marker in selected_regional_sources
    ]

    gas_categories = require_categories(
        data["gas_stations"], "gas station", lambda key: "gas" in key.casefold()
    )
    train_categories = require_categories(
        data["transport"], "train station", lambda key: "train_stations" in key.casefold()
    )
    ferry_categories = require_categories(
        data["transport"], "ferry terminal", lambda key: "ferry_terminals" in key.casefold()
    )
    gun_categories = require_categories(
        data["establishments"], "gun store", lambda key: "gun_stores" in key.casefold()
    )

    poi_points = (
        make_poi_points(gas_categories, "gas")
        + make_poi_points(train_categories, "train")
        + make_poi_points(ferry_categories, "ferry")
        + make_poi_points(gun_categories, "gun")
    )
    selected_points = major_points + regional_points + poi_points

    inside_crop: list[MapPoint] = []
    outside_extent: list[MapPoint] = []
    outside_crop: list[MapPoint] = []
    for point in selected_points:
        if not point_is_in_full_extent(point):
            outside_extent.append(point)
        elif not point_is_in_crop(point):
            outside_crop.append(point)
        else:
            inside_crop.append(point)

    major_outside = [point for point in major_points if not point_is_in_crop(point)]
    if major_outside:
        names = [point.name for point in major_outside]
        raise DataError(f"Required major region labels are outside the proposed crop: {names}")

    visible_poi_points = [point for point in poi_points if point_is_in_crop(point)]
    visible_region_points = [
        point for point in major_points + regional_points if point_is_in_crop(point)
    ]
    legend_rect = choose_day_legend_rect(PREVIEW_SIZE, visible_poi_points, visible_region_points)
    placements, collision_omissions = layout_region_labels(
        PREVIEW_SIZE,
        major_points,
        [point for point in regional_points if point_is_in_crop(point)],
        visible_poi_points,
        legend_rect,
    )

    rendered_major = sum(placement.point.importance == "major" for placement in placements)
    rendered_regional = sum(placement.point.importance == "regional" for placement in placements)
    if rendered_major != MAJOR_REGION_LIMIT:
        raise DataError(
            f"Hard failure: rendered {rendered_major} of {MAJOR_REGION_LIMIT} major labels"
        )

    draw_map_markers(labelled_map, visible_poi_points)
    draw_region_labels(labelled_map, placements)

    drawn_counts = {
        category: sum(point.category == category for point in visible_poi_points)
        for category in POI_ORDER
    }
    day_preview = labelled_map.copy()
    draw_day_legend(day_preview, legend_rect, drawn_counts, rendered_major, rendered_regional)

    ocean_color = full_image.getpixel((0, 0))
    proof = build_proof_image(
        labelled_map,
        ocean_color,
        drawn_counts,
        rendered_major,
        rendered_regional,
    )

    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    preview_path = PREVIEW_DIR / "day-labelled-map-preview.png"
    proof_path = PREVIEW_DIR / "day-labelled-16-a4-proof.jpg"
    day_preview.save(preview_path, format="PNG", optimize=True)
    proof.save(proof_path, format="JPEG", quality=94, optimize=True, subsampling=0)

    with Image.open(preview_path) as reopened_preview:
        reopened_preview.load()
        assert reopened_preview.format == "PNG"
        assert reopened_preview.size == (2744, 3236), reopened_preview.size
    with Image.open(proof_path) as reopened_proof:
        reopened_proof.load()
        assert reopened_proof.format == "JPEG"
        assert reopened_proof.size == PROOF_CANVAS_SIZE, reopened_proof.size

    regional_omissions = [
        {"name": point.name, "reason": "outside_full_extent"}
        for point in regional_points
        if not point_is_in_full_extent(point)
    ]
    regional_omissions.extend(
        {"name": point.name, "reason": "outside_crop"}
        for point in regional_points
        if point_is_in_full_extent(point) and not point_is_in_crop(point)
    )
    regional_omissions.extend(
        {"name": name, "reason": "label_collision"} for name in collision_omissions
    )

    selected_counts = {
        category: sum(point.category == category for point in poi_points)
        for category in POI_ORDER
    }
    transport_categories = train_categories + ferry_categories
    metadata = {
        "input": {
            "base_image": str(BASE_IMAGE),
            "full_image_dimensions": [FULL_WIDTH, FULL_HEIGHT],
            "crop_box": list(CROP_BOX),
            "crop_dimensions": list(crop.size),
            "preview_upscale": UPSCALE,
            "preview_dimensions": list(PREVIEW_SIZE),
            "preview_detail_note": "Upscaling improves label overlay clarity, not tile detail.",
        },
        "datasets": {
            "regions": {
                "url": DATA_URLS["regions"],
                "selected_categories": category_summary(district_categories),
                "available_major_count": len(major_sources),
                "available_regional_count": len(regional_sources),
                "selected_major_count": len(major_points),
                "selected_regional_count": len(regional_points),
            },
            "gas_stations": {
                "url": DATA_URLS["gas_stations"],
                "selected_categories": category_summary(gas_categories),
                "selected_category_keys": [category["key"] for category in gas_categories],
                "selected_marker_count": len(make_poi_points(gas_categories, "gas")),
                "expected_marker_count": None,
            },
            "transport": {
                "url": DATA_URLS["transport"],
                "selected_categories": category_summary(transport_categories),
                "train_station_expected_count": 25,
                "ferry_terminal_expected_count": 2,
            },
            "establishments": {
                "url": DATA_URLS["establishments"],
                "selected_categories": category_summary(gun_categories),
                "gun_store_expected_count": 26,
            },
            "generic_markers_used": False,
            "invented_landmarks_added": 0,
        },
        "selected_marker_counts": selected_counts,
        "drawn_point_count": len(visible_poi_points),
        "drawn_point_counts": drawn_counts,
        "skipped": {
            "outside_full_extent": [point_report(point) for point in outside_extent],
            "outside_crop": [point_report(point) for point in outside_crop],
        },
        "labels": {
            "major": {
                "selected": len(major_points),
                "rendered": rendered_major,
                "names": [point.name for point in major_points],
            },
            "regional": {
                "requested": REGIONAL_LIMIT,
                "selected": len(regional_points),
                "rendered": rendered_regional,
                "omitted": regional_omissions,
            },
        },
        "output": {
            "map_preview_png": {"path": str(preview_path), "dimensions": [2744, 3236]},
            "a4_proof_jpg": {
                "path": str(proof_path),
                "dimensions": list(PROOF_CANVAS_SIZE),
                "map_panel_dimensions": list(PROOF_MAP_SIZE),
                "page_size_mm": [PAGE_WIDTH_MM, PAGE_HEIGHT_MM],
                "page_step_mm": [PAGE_STEP_X_MM, PAGE_STEP_Y_MM],
                "page_count": 16,
            },
        },
    }
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None

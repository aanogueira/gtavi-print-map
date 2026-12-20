#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow", "pmtiles"]
# ///
import json
import math
import re
import time
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont
from pmtiles.reader import Reader


ARCHIVE_URL = "https://map-tiles.b-cdn.net/assets/gtavi/day_v4.pmtiles"
ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "outputs" / "preview"
ZOOM = 11
BOUNDS = (-1.40625, 0.0, 0.0, 1.4061088354351563)
ATTRIBUTION = "Source: jeanropke.github.io/GTAVIMap/ | Map imagery: Rockstar Games"


def tile_range(z):
    assert z >= 8
    middle = 1 << (z - 1)
    radius = 1 << (z - 8)
    return middle - radius, middle - 1


def lat_to_tile_y(lat, z):
    mercator_y = math.asinh(math.tan(math.radians(lat)))
    return ((1 - mercator_y / math.pi) / 2) * (1 << z)


def layout_extent(cols, rows):
    return (
        cols * 200 - (cols - 1) * 10,
        rows * 287 - (rows - 1) * 10,
    )


def font(size, bold=False):
    name = "Arial Bold.ttf" if bold else "Arial.ttf"
    try:
        return ImageFont.truetype(f"/System/Library/Fonts/Supplemental/{name}", size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def make_contact_sheet(map_image):
    width, height = 1680, 1740
    margin = 92
    sheet = Image.new("RGB", (width, height), (250, 250, 248))
    draw = ImageDraw.Draw(sheet)
    draw.text((margin, 48), "Day map: full archive extent", fill=(28, 38, 43), font=font(46, True))
    draw.text((margin, 112), ATTRIBUTION, fill=(74, 85, 90), font=font(23))

    thumbnail = map_image.copy()
    thumbnail.thumbnail((1320, 1320), Image.Resampling.LANCZOS)
    x = (width - thumbnail.width) // 2
    y = 184 + (1320 - thumbnail.height) // 2
    sheet.paste(thumbnail, (x, y))
    draw.rectangle((x - 2, y - 2, x + thumbnail.width + 1, y + thumbnail.height + 1), outline=(164, 170, 169), width=2)
    draw.text(
        (margin, 1555),
        f"Native assembly: {map_image.width} x {map_image.height} px | Zoom {ZOOM} | 64 tiles",
        fill=(74, 85, 90),
        font=font(22),
    )
    draw.text(
        (margin, 1620),
        "Preview only. Page layout and crop not selected.",
        fill=(28, 38, 43),
        font=font(27, True),
    )
    return sheet


def make_layout_sheet(map_image):
    width, height = 1800, 1340
    scale = 0.76
    sheet = Image.new("RGB", (width, height), (250, 250, 248))
    draw = ImageDraw.Draw(sheet)
    draw.text((90, 42), "A4 layout options", fill=(28, 38, 43), font=font(44, True))
    draw.text(
        (90, 100),
        "Full square map letterboxed on each printable grid. Previews only, not a final crop.",
        fill=(58, 69, 74),
        font=font(23),
    )
    draw.text(
        (90, 140),
        "Page guides: 200 x 287 mm printable area, 10 mm overlap. " + ATTRIBUTION,
        fill=(74, 85, 90),
        font=font(18),
    )

    candidates = (
        ("Square assembly candidate", 4, 3),
        ("Vertical assembly candidate", 3, 4),
    )
    panel_lefts = (90, 940)
    panel_width = 770
    for (label, cols, rows), panel_left in zip(candidates, panel_lefts):
        outer_width_mm, outer_height_mm = layout_extent(cols, rows)
        assert outer_width_mm > 0 and outer_height_mm > 0
        draw.text((panel_left, 202), label, fill=(28, 38, 43), font=font(27, True))
        draw.text(
            (panel_left, 240),
            f"{cols} columns x {rows} rows | {outer_width_mm} x {outer_height_mm} mm",
            fill=(74, 85, 90),
            font=font(21),
        )

        outer_width = round(outer_width_mm * scale)
        outer_height = round(outer_height_mm * scale)
        layout = Image.new("RGB", (outer_width, outer_height), (239, 236, 226))
        map_side = round(min(outer_width_mm, outer_height_mm) * scale)
        thumbnail = map_image.resize((map_side, map_side), Image.Resampling.LANCZOS)
        layout.paste(thumbnail, ((outer_width - map_side) // 2, (outer_height - map_side) // 2))

        guides = ImageDraw.Draw(layout)
        step_x = 200 - 10
        step_y = 287 - 10
        for row in range(rows):
            for col in range(cols):
                left = round(col * step_x * scale)
                top = round(row * step_y * scale)
                right = min(outer_width - 1, round((col * step_x + 200) * scale))
                bottom = min(outer_height - 1, round((row * step_y + 287) * scale))
                guides.rectangle((left, top, right, bottom), outline=(22, 79, 106), width=2)
        guides.rectangle((0, 0, outer_width - 1, outer_height - 1), outline=(45, 53, 55), width=2)

        x = panel_left + (panel_width - outer_width) // 2
        y = 284
        sheet.paste(layout, (x, y))

    draw.text(
        (90, 1165),
        "Grid guides show printable page edges. Blank space is visible assembly area, not a selected land crop.",
        fill=(58, 69, 74),
        font=font(21),
    )
    return sheet


def main():
    stats = {"fetched_bytes": 0, "archive_size": None}

    @lru_cache(maxsize=512)
    def get_bytes(offset, length):
        if offset < 0 or length <= 0:
            raise ValueError(f"Invalid byte range: offset={offset}, length={length}")
        end = offset + length - 1
        request = Request(
            ARCHIVE_URL,
            headers={
                "Range": f"bytes={offset}-{end}",
                "Accept-Encoding": "identity",
                "User-Agent": "gtavi-print-preview/1.0",
            },
        )
        for attempt in range(3):
            try:
                with urlopen(request, timeout=20) as response:
                    if response.status != 206:
                        raise RuntimeError(f"Expected HTTP 206 for bytes {offset}-{end}, got {response.status}")
                    content_range = response.headers.get("Content-Range", "")
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                    if not match:
                        raise RuntimeError(f"Invalid Content-Range for bytes {offset}-{end}: {content_range!r}")
                    actual_start, actual_end, archive_size = map(int, match.groups())
                    if actual_start != offset or actual_end != end or archive_size <= actual_end:
                        raise RuntimeError(f"Unexpected Content-Range for bytes {offset}-{end}: {content_range}")
                    if stats["archive_size"] not in (None, archive_size):
                        raise RuntimeError("Archive size changed between range requests")
                    data = response.read(length + 1)
                    if len(data) != length:
                        raise RuntimeError(f"Expected {length} bytes for bytes {offset}-{end}, received {len(data)}")
                    stats["archive_size"] = archive_size
                    stats["fetched_bytes"] += len(data)
                    return data
            except (HTTPError, URLError, TimeoutError, OSError) as error:
                if isinstance(error, HTTPError):
                    error.close()
                    if error.code not in (429, 500, 502, 503, 504):
                        raise RuntimeError(f"HTTP {error.code} for bytes {offset}-{end}") from error
                if attempt == 2:
                    raise RuntimeError(f"Range request failed for bytes {offset}-{end}") from error
                time.sleep(0.25 * (2**attempt))

    west, south, east, north = BOUNDS
    x_min, x_max = tile_range(ZOOM)
    y_min, y_max = tile_range(ZOOM)
    assert tile_range(8) == (127, 127)
    assert (x_min, x_max, y_min, y_max) == (1016, 1023, 1016, 1023)
    assert abs(((west + 180) / 360) * (1 << ZOOM) - x_min) < 1e-9
    assert abs(((east + 180) / 360) * (1 << ZOOM) - (x_max + 1)) < 1e-9
    assert abs(lat_to_tile_y(north, ZOOM) - y_min) < 1e-6
    assert abs(lat_to_tile_y(south, ZOOM) - (y_max + 1)) < 1e-9

    reader = Reader(get_bytes)
    header = reader.header()
    assert header["version"] == 3, f"Expected PMTiles v3, got {header.get('version')}"
    assert header["max_zoom"] >= ZOOM, f"Archive max zoom {header['max_zoom']} is below {ZOOM}"
    header_bounds = tuple(
        header[key] / 10_000_000
        for key in ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7")
    )
    assert all(abs(actual - expected) <= 1e-7 for actual, expected in zip(header_bounds, BOUNDS)), (
        f"Archive bounds {header_bounds} do not match expected bounds {BOUNDS}"
    )

    coordinates = [(x, y) for y in range(y_min, y_max + 1) for x in range(x_min, x_max + 1)]
    assert len(coordinates) == 64
    assert coordinates[0] == (1016, 1016) and coordinates[7] == (1023, 1016)
    tile_images = {}
    tile_size = None
    for x, y in coordinates:
        tile_data = reader.get(ZOOM, x, y)
        if tile_data is None:
            raise RuntimeError(f"Missing tile z{ZOOM}/{x}/{y}")
        try:
            with Image.open(BytesIO(tile_data)) as tile:
                tile.load()
                if tile.format != "JPEG":
                    raise ValueError(f"Expected JPEG, got {tile.format}")
                if tile_size is None:
                    tile_size = tile.size
                    if tile_size[0] != tile_size[1]:
                        raise ValueError(f"Expected square tiles, got {tile_size}")
                elif tile.size != tile_size:
                    raise ValueError(f"Tile size {tile.size} differs from first tile {tile_size}")
                tile_images[(x, y)] = tile.convert("RGB")
        except Exception as error:
            raise RuntimeError(f"Cannot decode tile z{ZOOM}/{x}/{y}") from error

    assert len(tile_images) == 64 and tile_size is not None
    map_width = (x_max - x_min + 1) * tile_size[0]
    map_height = (y_max - y_min + 1) * tile_size[1]
    map_image = Image.new("RGB", (map_width, map_height))
    for (x, y), tile in tile_images.items():
        map_image.paste(tile, ((x - x_min) * tile_size[0], (y - y_min) * tile_size[1]))

    assert layout_extent(4, 3) == (770, 841)
    assert layout_extent(3, 4) == (580, 1118)
    assert map_image.width == map_image.height
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    full_path = OUTPUT_DIR / "day-full-map.png"
    contact_path = OUTPUT_DIR / "day-contact-sheet.jpg"
    layout_path = OUTPUT_DIR / "day-a4-layout-options.jpg"
    map_image.save(full_path, format="PNG", optimize=True)
    make_contact_sheet(map_image).save(contact_path, format="JPEG", quality=94, optimize=True)
    make_layout_sheet(map_image).save(layout_path, format="JPEG", quality=94, optimize=True)

    metadata = {
        "dimensions_px": {
            full_path.name: [map_width, map_height],
            contact_path.name: [1680, 1740],
            layout_path.name: [1800, 1340],
        },
        "archive_header": header,
        "fetched_bytes": stats["fetched_bytes"],
        "tile_count": len(tile_images),
        "filenames": {path.name: str(path) for path in (full_path, contact_path, layout_path)},
    }
    print(json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str))


if __name__ == "__main__":
    main()

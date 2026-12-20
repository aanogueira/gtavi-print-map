#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow", "pmtiles"]
# ///
import json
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
Z11, Z14 = 11, 14
SCALE = 1 << (Z14 - Z11)
TILE_SIZE = 256
SOURCE_TILE_MIN, SOURCE_TILE_MAX = 1016, 1023
SOURCE_BOUNDS = (-1.40625, 0.0, 0.0, 1.4061088354351563)
CITY_BOX = (1200, 1088, 1328, 1216)
CITY_CENTER = (1266, 1142)
ATTRIBUTION = "Source: jeanropke.github.io/GTAVIMap/ | Map imagery: Rockstar Games"


def font(size, bold=False):
    name = "Arial Bold.ttf" if bold else "Arial.ttf"
    try:
        return ImageFont.truetype(f"/System/Library/Fonts/Supplemental/{name}", size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def main():
    stats = {"fetched_bytes": 0, "requests": 0, "archive_size": None}

    @lru_cache(maxsize=1024)
    def get_bytes(offset, length):
        if offset < 0 or length <= 0:
            raise ValueError(f"Invalid byte range: offset={offset}, length={length}")
        end = offset + length - 1
        request = Request(ARCHIVE_URL, headers={
            "Range": f"bytes={offset}-{end}",
            "Accept-Encoding": "identity",
            "User-Agent": "gtavi-resolution-check/1.0",
        })
        for attempt in range(3):
            stats["requests"] += 1
            try:
                with urlopen(request, timeout=30) as response:
                    if response.status != 206:
                        raise RuntimeError(f"Expected HTTP 206, got {response.status}")
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not match:
                        raise RuntimeError("Invalid Content-Range response")
                    start, finish, total = map(int, match.groups())
                    if (start, finish) != (offset, end) or total <= finish:
                        raise RuntimeError(f"Unexpected Content-Range: {response.headers['Content-Range']}")
                    if stats["archive_size"] not in (None, total):
                        raise RuntimeError("Archive size changed between range requests")
                    data = response.read(length + 1)
                    if len(data) != length:
                        raise RuntimeError(f"Expected {length} bytes, received {len(data)}")
                    stats["archive_size"] = total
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

    crop_x0, crop_y0, crop_x1, crop_y1 = CITY_BOX
    assert SCALE == 8 and (crop_x1 - crop_x0, crop_y1 - crop_y0) == (128, 128)
    assert crop_x0 <= CITY_CENTER[0] < crop_x1 and crop_y0 <= CITY_CENTER[1] < crop_y1
    with Image.open(OUTPUT_DIR / "day-full-map.png") as source:
        assert source.size == (2048, 2048), f"Expected 2048x2048 z11 image, got {source.size}"
        preview = source.convert("RGB").crop(CITY_BOX)
    assert preview.size == (128, 128)

    z11_x0 = SOURCE_TILE_MIN * TILE_SIZE + crop_x0
    z11_y0 = SOURCE_TILE_MIN * TILE_SIZE + crop_y0
    x0, y0 = z11_x0 * SCALE, z11_y0 * SCALE
    x1, y1 = x0 + 1024, y0 + 1024
    source_min = SOURCE_TILE_MIN * TILE_SIZE * SCALE
    source_max = (SOURCE_TILE_MAX + 1) * TILE_SIZE * SCALE
    assert source_min <= x0 < x1 <= source_max and source_min <= y0 < y1 <= source_max

    reader = Reader(get_bytes)
    header = reader.header()
    assert header["version"] == 3, f"Expected PMTiles v3, got {header.get('version')}"
    assert header["max_zoom"] >= Z14, f"Archive max zoom {header['max_zoom']} is below {Z14}"
    header_bounds = tuple(header[key] / 10_000_000 for key in
                          ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7"))
    assert all(abs(actual - expected) <= 1e-7 for actual, expected in zip(header_bounds, SOURCE_BOUNDS)), (
        f"Archive bounds {header_bounds} do not match expected source bounds {SOURCE_BOUNDS}"
    )

    tx0, tx1 = x0 // TILE_SIZE, (x1 - 1) // TILE_SIZE
    ty0, ty1 = y0 // TILE_SIZE, (y1 - 1) // TILE_SIZE
    assert (tx0, tx1, ty0, ty1) == (8165, 8169, 8162, 8165)
    assert 8 * SOURCE_TILE_MIN <= tx0 <= tx1 < 8 * (SOURCE_TILE_MAX + 1)
    assert 8 * SOURCE_TILE_MIN <= ty0 <= ty1 < 8 * (SOURCE_TILE_MAX + 1)
    native = Image.new("RGB", (1024, 1024))
    coordinates = [(x, y) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)]
    for tx, ty in coordinates:
        tile_data = reader.get(Z14, tx, ty)
        if tile_data is None:
            raise RuntimeError(f"Missing tile z{Z14}/{tx}/{ty}")
        with Image.open(BytesIO(tile_data)) as tile:
            tile.load()
            assert tile.format == "JPEG", f"Expected JPEG at z{Z14}/{tx}/{ty}, got {tile.format}"
            assert tile.size == (TILE_SIZE, TILE_SIZE), f"Unexpected tile size at z{Z14}/{tx}/{ty}: {tile.size}"
            tile = tile.convert("RGB")
            left, top = max(x0, tx * TILE_SIZE), max(y0, ty * TILE_SIZE)
            right, bottom = min(x1, (tx + 1) * TILE_SIZE), min(y1, (ty + 1) * TILE_SIZE)
            native.paste(tile.crop((left - tx * TILE_SIZE, top - ty * TILE_SIZE,
                                    right - tx * TILE_SIZE, bottom - ty * TILE_SIZE)),
                         (left - x0, top - y0))
    assert len(coordinates) == 20

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    native_path = OUTPUT_DIR / "day-city-native-z14.png"
    comparison_path = OUTPUT_DIR / "day-resolution-comparison.jpg"
    native.save(native_path, format="PNG")
    panel_size, margin, gap, image_y = 1024, 36, 40, 135
    sheet = Image.new("RGB", (2 * margin + 2 * panel_size + gap, image_y + panel_size + 52), (250, 250, 248))
    draw = ImageDraw.Draw(sheet)
    left_x, right_x = margin, margin + panel_size + gap
    draw.text((margin, 24), "Same city area, higher-resolution source tiles", fill=(20, 24, 27), font=font(30, True))
    draw.text((left_x, 91), "Preview source: zoom 11, 128 x 128 pixels enlarged", fill=(20, 24, 27), font=font(23, True))
    draw.text((right_x, 91), "Native source: zoom 14, 1024 x 1024 pixels", fill=(20, 24, 27), font=font(23, True))
    sheet.paste(preview.resize((panel_size, panel_size), Image.Resampling.NEAREST), (left_x, image_y))
    sheet.paste(native, (right_x, image_y))
    draw.text((margin, image_y + panel_size + 17), ATTRIBUTION, fill=(45, 51, 54), font=font(20))
    sheet.save(comparison_path, format="JPEG", quality=95, subsampling=0)

    with Image.open(native_path) as saved_native, Image.open(comparison_path) as saved_comparison:
        assert saved_native.size == (1024, 1024)
        assert saved_comparison.size == sheet.size
    prior_crop = (1372, 1618)
    assert tuple(dimension * SCALE for dimension in prior_crop) == (10976, 12944)
    native_dpi = 10976 / (770 / 25.4)
    preview_dpi = 1372 / (770 / 25.4)
    print(json.dumps({
        "output_paths": {"native_z14": str(native_path), "comparison": str(comparison_path)},
        "output_sizes_px": {"native_z14": [1024, 1024], "comparison": list(sheet.size)},
        "output_file_bytes": {"native_z14": native_path.stat().st_size,
                              "comparison": comparison_path.stat().st_size},
        "zoom_levels": {"preview_source": Z11, "native_source": Z14},
        "city_center_z11_pixel": list(CITY_CENTER),
        "patch_coords": {"z11_image_pixel_box": list(CITY_BOX),
                         "z14_world_pixel_box": [x0, y0, x1, y1],
                         "z14_tile_range_inclusive": {"x": [tx0, tx1], "y": [ty0, ty1]},
                         "tiles_fetched": len(coordinates)},
        "range_bytes_fetched": stats["fetched_bytes"],
        "range_http_requests": stats["requests"],
        "archive_size_bytes": stats["archive_size"],
        "range_cache_entries": get_bytes.cache_info().currsize,
        "prior_crop_pixel_math": {"z11_crop_px": list(prior_crop),
                                   "z14_equivalent_px": [10976, 12944],
                                   "print_width_mm": 770,
                                   "approx_z14_dpi": round(native_dpi),
                                   "approx_z11_dpi": round(preview_dpi),
                                   "caveat": "Pixel math only, not a guarantee of actual imagery detail."},
    }, indent=2))


if __name__ == "__main__":
    main()

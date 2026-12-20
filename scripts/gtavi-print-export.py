#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow", "pmtiles", "reportlab", "pypdf", "pymupdf"]
# ///
"""Task-specific, local exporter for the GTAVI map print set."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import json
import math
import os
from pathlib import Path
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

import fitz
from PIL import Image, ImageChops
from pmtiles.reader import Reader
from pmtiles.tile import TileType
from pypdf import PdfReader
from reportlab.lib.colors import Color, HexColor, white
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "outputs" / "print"
PREVIEW_DIR = ROOT / "outputs" / "preview"
PREVIEW_MAP = PREVIEW_DIR / "day-full-map.png"
CITY_REFERENCE = PREVIEW_DIR / "day-city-native-z14.png"

MAP_ROOT = "https://jeanropke.github.io/GTAVIMap"
ARCHIVE_URL = "https://map-tiles.b-cdn.net/assets/gtavi/day_v4.pmtiles"

BASE = (410, 246, 1782, 1864)
Z11_ORIGIN = 1016 * 256
Z14_SCALE = 8
Z14 = 14
TILE_SIZE = 256
CITY_BOX_Z11 = (1200, 1088, 1328, 1216)
Z14_WORLD_BOX = (2084048, 2082736, 2095024, 2095680)
TILE_RANGE = (8140, 8183, 8135, 8186)
NATIVE_SIZE = (10976, 12944)

A4_W, A4_H = 210.0, 297.0
MARGIN = 5.0
PRINT_W, PRINT_H = 200.0, 287.0
OVERLAP = 10.0
PITCH_X, PITCH_Y = 190.0, 277.0
COLS = ROWS = 6
BOARD_W, BOARD_H = 1150.0, 1672.0
MAP_W = BOARD_W
MAP_H = MAP_W * NATIVE_SIZE[1] / NATIVE_SIZE[0]
MAP_TOP = (BOARD_H - MAP_H) / 2
PT_PER_MM = 72.0 / 25.4
PAGE_SIZE = (A4_W * PT_PER_MM, A4_H * PT_PER_MM)
MM_PER_Z11_PIXEL = MAP_W / (BASE[2] - BASE[0])
MM_PER_NATIVE_PIXEL = MAP_W / NATIVE_SIZE[0]
DPI = NATIVE_SIZE[0] / (MAP_W / 25.4)

EXPECTED_ARCHIVE_BYTES = 186_912_602
MAX_JSON_BYTES = 20 * 1024 * 1024
RETRY_HTTP = {408, 425, 429, 500, 502, 503, 504}
VEHICLE = "Vehicle spawns"
VEHICLE_COLOR = "#899ba1"
ATTRIBUTION = "Source: jeanropke.github.io/GTAVIMap/ | Map imagery: Rockstar Games"
PALETTE = (
    "#ff595e", "#ff924c", "#ffca3a", "#8ac926", "#52b788", "#00b4d8",
    "#1982c4", "#4361ee", "#6a4c93", "#b5179e", "#f72585", "#e76f51",
    "#2a9d8f", "#90be6d", "#577590", "#f15bb5", "#9b5de5", "#00bbf9",
    "#f8961e", "#277da1",
)
SHAPES = ("circle", "square", "triangle", "diamond")
Image.MAX_IMAGE_PIXELS = 200_000_000


@dataclass(frozen=True)
class Point:
    record_id: int
    category: str
    marker_key: str
    visual_group: str
    x: float
    y: float
    board_x: float
    board_y: float


@dataclass(frozen=True)
class RegionRecord:
    record_id: int
    title: str
    x: float
    y: float
    rank: int


@dataclass(frozen=True)
class RegionLabel:
    record_id: int
    title: str
    board_x: float
    board_y: float
    rank: int
    font: str
    size: float
    width_mm: float
    height_mm: float
    stroke_pt: float
    shifted_mm: float


def mm(value):
    return value * PT_PER_MM


def number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def pixel(x, y):
    return (x + 15872) / 12, (13312 - y) / 12


def visual_group(group):
    return VEHICLE if group.startswith("native_vehicle_") else group


def same_origin(path):
    url = urllib.parse.urljoin(MAP_ROOT + "/", path)
    parsed = urllib.parse.urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname != "jeanropke.github.io"
            or parsed.port not in (None, 443) or parsed.username or parsed.password):
        raise ValueError(f"Dataset URL is not same-origin HTTPS: {url}")
    return url


def get_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "GTAVI-print-export/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                same_origin(response.geturl())
                length = response.headers.get("Content-Length")
                if length and int(length) > MAX_JSON_BYTES:
                    raise ValueError(f"JSON response exceeds 20 MB: {url}")
                data = response.read(MAX_JSON_BYTES + 1)
                if len(data) > MAX_JSON_BYTES:
                    raise ValueError(f"JSON response exceeds 20 MB: {url}")
                return json.loads(data)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_HTTP or attempt == 2:
                raise
            exc.close()
        except (urllib.error.URLError, TimeoutError, ConnectionError, socket.gaierror):
            if attempt == 2:
                raise
        time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"Could not fetch {url}")


def reader_for_handle(handle, size):
    @lru_cache(maxsize=128)
    def get_bytes(offset, length):
        if offset < 0 or length <= 0 or offset + length > size:
            raise ValueError(f"Invalid PMTiles byte range: {offset}+{length} of {size}")
        handle.seek(offset)
        data = handle.read(length)
        if len(data) != length:
            raise RuntimeError(f"Short local PMTiles read at {offset}: wanted {length}, got {len(data)}")
        return data

    return Reader(get_bytes), get_bytes


def validate_header(header, size=None):
    if int(header.get("version", -1)) != 3:
        raise ValueError(f"Expected PMTiles v3, got {header.get('version')}")
    tile_type = header.get("tile_type")
    if tile_type is not TileType.JPEG and tile_type not in (3, "JPEG", "jpeg"):
        raise ValueError(f"Expected JPEG tiles, got {getattr(tile_type, 'name', tile_type)}")
    if int(header.get("max_zoom", -1)) < Z14 or int(header.get("min_zoom", 99)) > Z14:
        raise ValueError(f"PMTiles zoom range does not include z{Z14}")
    bounds = tuple(int(header[key]) / 10_000_000 for key in
                   ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7"))
    expected = (-1.40625, 0.0, 0.0, 1.4061088354351563)
    if any(abs(actual - target) > 1e-7 for actual, target in zip(bounds, expected)):
        raise ValueError(f"Unexpected PMTiles bounds {bounds}, expected {expected}")
    if size is not None:
        sections = ("root", "metadata", "leaf_directory", "tile_data")
        ends = []
        for section in sections:
            offset = int(header[f"{section}_offset"])
            length = int(header[f"{section}_length"])
            if offset < 0 or length < 0 or offset + length > size:
                raise ValueError(f"PMTiles archive is incomplete at {section}: {offset}+{length} of {size}")
            ends.append(offset + length)
        if int(header["tile_data_length"]) == 0 or max(ends) > size:
            raise ValueError("PMTiles archive has an empty or incomplete tile-data section")
    return bounds


def read_archive_header(path):
    size = path.stat().st_size
    if size < 127:
        raise ValueError(f"PMTiles archive is too short: {size} bytes")
    with path.open("rb") as handle:
        magic = handle.read(8)
        if magic != b"PMTiles\x03":
            raise ValueError(f"Invalid PMTiles v3 magic in {path.name}: {magic!r}")
        reader, _ = reader_for_handle(handle, size)
        header = reader.header()
    bounds = validate_header(header, size)
    return size, header, bounds


def download_archive(path):
    part = path.with_suffix(path.suffix + ".part")
    if part.exists():
        try:
            size, header, bounds = read_archive_header(part)
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"Existing partial PMTiles file could not be validated; remove {part} to refetch it"
            ) from exc
        if size == EXPECTED_ARCHIVE_BYTES:
            print(f"  promoting completed validated download ({size:,} bytes)", flush=True)
            os.replace(part, path)
            return size, header, bounds
        raise ValueError(
            f"Existing partial PMTiles file has an unexpected size ({size:,} bytes); "
            f"remove {part} to refetch it"
        )
    request = urllib.request.Request(ARCHIVE_URL, headers={
        "Accept-Encoding": "identity",
        "User-Agent": "GTAVI-print-export/1.0",
    })
    for attempt in range(3):
        part.unlink(missing_ok=True)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                final = urllib.parse.urlparse(response.geturl())
                source = urllib.parse.urlparse(ARCHIVE_URL)
                if final.scheme != "https" or final.hostname != source.hostname:
                    raise ValueError(f"Archive redirected off source host: {response.geturl()}")
                length_header = response.headers.get("Content-Length")
                if not length_header or not length_header.isdigit():
                    raise ValueError("Archive response must include a valid Content-Length")
                content_length = int(length_header)
                if content_length < 127:
                    raise ValueError(f"Invalid archive Content-Length: {content_length}")
                written, next_notice = 0, 32 * 1024 * 1024
                with part.open("wb") as output:
                    while True:
                        chunk = response.read(4 * 1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > content_length:
                            raise ValueError("Archive body exceeded Content-Length")
                        output.write(chunk)
                        if written >= next_notice:
                            print(f"  downloaded {written / 1048576:.1f} / {content_length / 1048576:.1f} MiB",
                                  flush=True)
                            next_notice += 32 * 1024 * 1024
                if written != content_length:
                    raise urllib.error.URLError(f"Truncated archive: {written} of {content_length} bytes")
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in RETRY_HTTP or attempt == 2:
                part.unlink(missing_ok=True)
                raise
            time.sleep(0.5 * (attempt + 1))
            continue
        except (urllib.error.URLError, TimeoutError, ConnectionError, socket.gaierror) as exc:
            if attempt == 2:
                part.unlink(missing_ok=True)
                raise RuntimeError("PMTiles archive download failed after three attempts") from exc
            time.sleep(0.5 * (attempt + 1))
            continue

        try:
            size, header, bounds = read_archive_header(part)
            if size != content_length:
                raise ValueError(f"Downloaded {size} bytes, Content-Length was {content_length}")
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"Downloaded PMTiles file could not be validated; kept at {part}. "
                "Remove it manually to refetch it"
            ) from exc
        if size != EXPECTED_ARCHIVE_BYTES:
            print(f"  archive size differs from observed {EXPECTED_ARCHIVE_BYTES:,} bytes; PMTiles header validated",
                  flush=True)
        os.replace(part, path)
        return size, header, bounds
    raise RuntimeError("PMTiles archive download failed")


def load_preview_ocean():
    with Image.open(PREVIEW_MAP) as image:
        if image.size != (2048, 2048):
            raise ValueError(f"Expected 2048x2048 preview map at {PREVIEW_MAP}, got {image.size}")
        source = image.convert("RGB")
        corners = [source.getpixel(p) for p in ((0, 0), (2047, 0), (0, 2047), (2047, 2047))]
    return tuple(round(sum(color[i] for color in corners) / len(corners)) for i in range(3))


def extract_native(reader):
    x0, y0, x1, y1 = Z14_WORLD_BOX
    assert (x1 - x0, y1 - y0) == NATIVE_SIZE
    assert (TILE_RANGE[0], TILE_RANGE[1], TILE_RANGE[2], TILE_RANGE[3]) == (8140, 8183, 8135, 8186)
    assert (TILE_RANGE[1] - TILE_RANGE[0] + 1) * (TILE_RANGE[3] - TILE_RANGE[2] + 1) == 2288
    assert x0 // TILE_SIZE == TILE_RANGE[0] and (x1 - 1) // TILE_SIZE == TILE_RANGE[1]
    assert y0 // TILE_SIZE == TILE_RANGE[2] and (y1 - 1) // TILE_SIZE == TILE_RANGE[3]
    native = Image.new("RGB", NATIVE_SIZE)
    tile_total = (TILE_RANGE[1] - TILE_RANGE[0] + 1) * (TILE_RANGE[3] - TILE_RANGE[2] + 1)
    done = 0
    for ty in range(TILE_RANGE[2], TILE_RANGE[3] + 1):
        for tx in range(TILE_RANGE[0], TILE_RANGE[1] + 1):
            tile_data = reader.get(Z14, tx, ty)
            if tile_data is None:
                raise RuntimeError(f"Missing archive tile z{Z14}/{tx}/{ty}")
            with Image.open(BytesIO(tile_data)) as tile:
                tile.load()
                if tile.format != "JPEG" or tile.size != (TILE_SIZE, TILE_SIZE):
                    raise ValueError(f"Expected JPEG 256x256 tile z{Z14}/{tx}/{ty}, got {tile.format} {tile.size}")
                rgb = tile.convert("RGB")
                left, top = max(x0, tx * TILE_SIZE), max(y0, ty * TILE_SIZE)
                right, bottom = min(x1, (tx + 1) * TILE_SIZE), min(y1, (ty + 1) * TILE_SIZE)
                native.paste(rgb.crop((left - tx * TILE_SIZE, top - ty * TILE_SIZE,
                                       right - tx * TILE_SIZE, bottom - ty * TILE_SIZE)),
                             (left - x0, top - y0))
            done += 1
            if done % 256 == 0:
                print(f"  extracted {done:,} / {tile_total:,} native z14 tiles", flush=True)
    assert done == 2288
    return native


def check_city_patch(native):
    x0, y0, x1, y1 = CITY_BOX_Z11
    crop = ((x0 - BASE[0]) * Z14_SCALE, (y0 - BASE[1]) * Z14_SCALE,
            (x1 - BASE[0]) * Z14_SCALE, (y1 - BASE[1]) * Z14_SCALE)
    extracted = native.crop(crop)
    if extracted.size != (1024, 1024):
        raise AssertionError(f"City validation crop has unexpected size {extracted.size}")
    with Image.open(CITY_REFERENCE) as reference:
        expected = reference.convert("RGB")
        if expected.size != extracted.size:
            raise ValueError(f"Expected native city reference {extracted.size}, got {expected.size}")
        if extracted.tobytes() != expected.tobytes():
            difference = ImageChops.difference(extracted, expected).getbbox()
            raise ValueError(f"Native z14 extract differs from reference city patch at {difference}")


def point_to_board(x, y):
    scale = MM_PER_Z11_PIXEL
    return (x - BASE[0]) * scale, MAP_TOP + (y - BASE[1]) * scale


def validate_layout_math():
    assert pixel(-15872, 13312) == (0.0, 0.0)
    assert pixel(8704, -11264) == (2048.0, 2048.0)
    assert PRINT_W - PITCH_X == OVERLAP and PRINT_H - PITCH_Y == OVERLAP
    assert (COLS - 1) * PITCH_X + PRINT_W == BOARD_W
    assert (ROWS - 1) * PITCH_Y + PRINT_H == BOARD_H
    assert math.isclose(MAP_H, MAP_W * (BASE[3] - BASE[1]) / (BASE[2] - BASE[0]))
    assert math.isclose(MAP_TOP, (BOARD_H - MAP_H) / 2)
    assert NATIVE_SIZE == ((BASE[2] - BASE[0]) * Z14_SCALE,
                           (BASE[3] - BASE[1]) * Z14_SCALE)
    for col in range(COLS - 1):
        assert math.isclose((col * PITCH_X + PRINT_W) - (col + 1) * PITCH_X, OVERLAP)
    for row in range(ROWS - 1):
        assert math.isclose((row * PITCH_Y + PRINT_H) - (row + 1) * PITCH_Y, OVERLAP)
    city_world = (1266 * 12 - 15872, 13312 - 1142 * 12)
    city_xy = pixel(*city_world)
    assert all(math.isclose(actual, expected, abs_tol=1e-10)
               for actual, expected in zip(city_xy, (1266.0, 1142.0)))
    native_x = (city_xy[0] - BASE[0]) * Z14_SCALE
    board_x_from_native = native_x * MM_PER_NATIVE_PIXEL
    board_x_direct = (city_xy[0] - BASE[0]) * MM_PER_Z11_PIXEL
    assert math.isclose(board_x_from_native, board_x_direct, abs_tol=1e-10)


def fetch_datasets():
    manifest = get_json(MAP_ROOT + "/data/datasets.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("datasets"), list):
        raise ValueError("datasets.json must contain a datasets array")
    datasets = manifest["datasets"]
    if not datasets or any(not isinstance(item, dict)
                           or not isinstance(item.get("id"), str)
                           or not isinstance(item.get("path"), str) for item in datasets):
        raise ValueError("Every dataset needs a string id and path")
    urls = [same_origin(item["path"]) for item in datasets]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(get_json, url) for url in urls]
        regions_future = pool.submit(get_json, MAP_ROOT + "/data/gtavi/regions.json")
        locale_future = pool.submit(get_json, MAP_ROOT + "/locales/en.json")
        files = [future.result() for future in futures]
        regions, locale = regions_future.result(), locale_future.result()
    if not isinstance(locale, dict):
        raise ValueError("English locale must be a flat key/value object")

    points, category_counts, category_entries_by_key = [], Counter(), Counter()
    marker_key_counts, default_hidden_keys = Counter(), set()
    category_entries = hidden_count = default_hidden_entries = 0
    for data in files:
        if not isinstance(data, list):
            raise ValueError("Each dataset must be a category array")
        for category in data:
            if not isinstance(category, dict):
                raise ValueError("Category entries must be objects")
            key, group, markers = category.get("key"), category.get("group"), category.get("markers")
            if not isinstance(key, str) or not key or not isinstance(group, str) or not group or not isinstance(markers, list):
                raise ValueError("Category needs non-empty key/group strings and a markers array")
            category_entries += 1
            category_entries_by_key[key] += 1
            category_counts[key] += len(markers)
            default_hidden = category.get("defaultHidden", False)
            if not isinstance(default_hidden, bool):
                raise ValueError(f"{key}.defaultHidden must be boolean")
            if default_hidden:
                default_hidden_entries += 1
                default_hidden_keys.add(key)
            for marker in markers:
                if not isinstance(marker, dict) or not isinstance(marker.get("key"), str) or not marker["key"]:
                    raise ValueError(f"{key} contains a marker without a key")
                marker_key = marker["key"]
                x = number(marker.get("x"), f"{key}/{marker_key}.x")
                y = number(marker.get("y"), f"{key}/{marker_key}.y")
                anchor = marker.get("mapAnchor")
                if anchor is not None:
                    if not isinstance(anchor, dict):
                        raise ValueError(f"{key}/{marker_key}.mapAnchor must be an object")
                    x = number(anchor.get("x"), f"{key}/{marker_key}.mapAnchor.x")
                    y = number(anchor.get("y"), f"{key}/{marker_key}.mapAnchor.y")
                x, y = pixel(x, y)
                if not (0 <= x < 2048 and 0 <= y < 2048):
                    raise ValueError(f"Point outside full map extent: {key}/{marker_key} at {x},{y}")
                if not (BASE[0] <= x < BASE[2] and BASE[1] <= y < BASE[3]):
                    raise ValueError(f"Point outside validated print crop: {key}/{marker_key} at {x},{y}; stopping")
                hidden = marker.get("hidden", False)
                if not isinstance(hidden, bool):
                    raise ValueError(f"{key}/{marker_key}.hidden must be boolean")
                hidden_count += hidden
                marker_key_counts[marker_key] += 1
                bx, by = point_to_board(x, y)
                points.append(Point(len(points), key, marker_key, visual_group(group), x, y, bx, by))

    if len(points) < 10_000:
        raise ValueError(f"Unexpectedly few POI records: {len(points)}")
    if not isinstance(regions, list):
        raise ValueError("regions.json must be an array")
    region_records = []
    for group in regions:
        if not isinstance(group, dict) or not isinstance(group.get("key"), str) or not isinstance(group.get("markers"), list):
            raise ValueError("Region group needs a key and markers array")
        for item in group["markers"]:
            if not isinstance(item, dict) or not isinstance(item.get("title"), str) or not item["title"].strip():
                raise ValueError("Region labels need a non-empty title")
            x, y = pixel(number(item.get("x"), "region.x"), number(item.get("y"), "region.y"))
            if not (0 <= x < 2048 and 0 <= y < 2048):
                raise ValueError(f"Region label outside full map extent: {item['title']}")
            if not (BASE[0] <= x < BASE[2] and BASE[1] <= y < BASE[3]):
                raise ValueError(f"Region label outside validated print crop: {item['title']} at {x},{y}; stopping")
            number(item.get("minZoom", 0), "region.minZoom")
            importance = item.get("importance")
            rank = 0 if importance == "major" else 1 if importance == "regional" else 2
            region_records.append(RegionRecord(len(region_records), item["title"], x, y, rank))
    if len(region_records) != 96:
        raise ValueError(f"Expected all 96 region labels, received {len(region_records)}")
    return {
        "points": points,
        "regions": region_records,
        "locale": locale,
        "category_counts": category_counts,
        "category_entries_by_key": category_entries_by_key,
        "category_entries": category_entries,
        "hidden_count": hidden_count,
        "default_hidden_entries": default_hidden_entries,
        "default_hidden_keys": default_hidden_keys,
        "marker_key_counts": marker_key_counts,
        "dataset_count": len(datasets),
    }


def label_name(key, locale):
    value = locale.get(f"base.{key}.name")
    return value if isinstance(value, str) and value.strip() else key.replace("_", " ").replace("-", " ").title()


def register_fonts():
    regular = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
    bold = Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")
    if regular.exists() and bold.exists():
        try:
            pdfmetrics.registerFont(TTFont("GTAVIArial", str(regular)))
            pdfmetrics.registerFont(TTFont("GTAVIArialBold", str(bold)))
            return "GTAVIArial", "GTAVIArialBold", True
        except (OSError, ValueError):
            pass
    return "Helvetica", "Helvetica-Bold", False


def ensure_font_text(text, unicode_font):
    if not unicode_font:
        try:
            text.encode("cp1252")
        except UnicodeEncodeError as exc:
            raise ValueError(f"Install Arial to render source label {text!r} with the fallback PDF font") from exc


def layout_region_labels(records, fonts):
    regular, bold, unicode_font = fonts
    result = []
    sizes = (10.0, 8.0, 6.5)
    for record in records:
        size = sizes[record.rank]
        font = bold if record.rank == 0 else regular
        ensure_font_text(record.title, unicode_font)
        width_pt = pdfmetrics.stringWidth(record.title, font, size)
        ascent, descent = pdfmetrics.getAscentDescent(font, size)
        stroke_pt = max(0.75, size * 0.12)
        width_mm = (width_pt + stroke_pt) / PT_PER_MM
        height_mm = (ascent - descent + stroke_pt) / PT_PER_MM
        if width_mm >= BOARD_W or height_mm >= BOARD_H:
            raise ValueError(f"Region label cannot fit on board: {record.title}")
        x, y = point_to_board(record.x, record.y)
        original_x, original_y = x, y
        x = min(max(x, width_mm / 2 + 0.25), BOARD_W - width_mm / 2 - 0.25)
        y = min(max(y, height_mm / 2 + 0.25), BOARD_H - height_mm / 2 - 0.25)
        shift = math.hypot(x - original_x, y - original_y)
        result.append(RegionLabel(record.record_id, record.title, x, y, record.rank,
                                  font, size, width_mm, height_mm, stroke_pt, shift))
    return result


def group_styles(points):
    counts = Counter(point.visual_group for point in points)
    others = sorted(group for group in counts if group != VEHICLE)
    if len(counts) != 21 or len(others) != 20:
        raise ValueError(f"Expected 21 visual groups including 20 non-vehicle groups, found {len(counts)}")
    colors = {group: HexColor(PALETTE[i % len(PALETTE)]) for i, group in enumerate(others)}
    shapes = {group: SHAPES[i % len(SHAPES)] for i, group in enumerate(others)}
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold()))
    return counts, colors, shapes, ordered


def draw_trim_marks(c):
    c.saveState()
    c.setStrokeColor(Color(0.58, 0.62, 0.64))
    c.setLineWidth(0.22)
    centers = ((A4_W / 2, 2.5), (A4_W / 2, A4_H - 2.5),
               (2.5, A4_H / 2), (A4_W - 2.5, A4_H / 2))
    arm = 0.55
    for x, y in centers:
        c.line(mm(x - arm), mm(y), mm(x + arm), mm(y))
        c.line(mm(x), mm(y - arm), mm(x), mm(y + arm))
    c.restoreState()


def clip_printable(c):
    path = c.beginPath()
    path.rect(mm(MARGIN), mm(MARGIN), mm(PRINT_W), mm(PRINT_H))
    c.clipPath(path, stroke=0, fill=0)


def page_window(row, col):
    x, y = col * PITCH_X, row * PITCH_Y
    return x, y, x + PRINT_W, y + PRINT_H


def draw_page_raster(c, native, row, col):
    page_x, page_y, page_right, page_bottom = page_window(row, col)
    ix0, iy0 = max(0.0, page_x), max(MAP_TOP, page_y)
    ix1, iy1 = min(BOARD_W, page_right), min(MAP_TOP + MAP_H, page_bottom)
    if ix0 >= ix1 or iy0 >= iy1:
        return
    px0 = max(0, math.floor((ix0 / MM_PER_NATIVE_PIXEL)))
    py0 = max(0, math.floor((iy0 - MAP_TOP) / MM_PER_NATIVE_PIXEL))
    px1 = min(NATIVE_SIZE[0], math.ceil(ix1 / MM_PER_NATIVE_PIXEL))
    py1 = min(NATIVE_SIZE[1], math.ceil((iy1 - MAP_TOP) / MM_PER_NATIVE_PIXEL))
    if px0 >= px1 or py0 >= py1:
        return
    crop = native.crop((px0, py0, px1, py1))
    data = BytesIO()
    crop.save(data, format="JPEG", quality=95, subsampling=0)
    data.seek(0)
    bx0, by0 = px0 * MM_PER_NATIVE_PIXEL, MAP_TOP + py0 * MM_PER_NATIVE_PIXEL
    bx1, by1 = px1 * MM_PER_NATIVE_PIXEL, MAP_TOP + py1 * MM_PER_NATIVE_PIXEL
    pdf_x = mm(MARGIN + bx0 - page_x)
    pdf_y = PAGE_SIZE[1] - mm(MARGIN + by1 - page_y)
    c.drawImage(ImageReader(data), pdf_x, pdf_y, width=mm(bx1 - bx0), height=mm(by1 - by0),
                preserveAspectRatio=False, mask=None)


def draw_marker(c, point, colors, shapes, page_x, page_y):
    vehicle = point.visual_group == VEHICLE
    radius = mm(0.25 if vehicle else 0.45)
    x = mm(MARGIN + point.board_x - page_x)
    y = PAGE_SIZE[1] - mm(MARGIN + point.board_y - page_y)
    color = HexColor(VEHICLE_COLOR) if vehicle else colors[point.visual_group]
    shape = "circle" if vehicle else shapes[point.visual_group]
    outline = 0.0 if vehicle else mm(0.12)
    c.setFillColor(color)
    c.setStrokeColor(color if vehicle else white)
    c.setLineWidth(outline)
    stroke = 0 if vehicle else 1
    if shape == "circle":
        c.circle(x, y, radius, stroke=stroke, fill=1)
    else:
        path = c.beginPath()
        if shape == "square":
            path.rect(x - radius, y - radius, 2 * radius, 2 * radius)
        elif shape == "triangle":
            path.moveTo(x, y + radius)
            path.lineTo(x + radius, y - radius)
            path.lineTo(x - radius, y - radius)
        else:
            path.moveTo(x, y + radius)
            path.lineTo(x + radius, y)
            path.lineTo(x, y - radius)
            path.lineTo(x - radius, y)
        path.close()
        c.drawPath(path, stroke=stroke, fill=1)


def draw_region_label(c, label, page_x, page_y):
    c.saveState()
    x = mm(MARGIN + label.board_x - page_x)
    center_y = PAGE_SIZE[1] - mm(MARGIN + label.board_y - page_y)
    ascent, descent = pdfmetrics.getAscentDescent(label.font, label.size)
    baseline = center_y - (ascent + descent) / 2
    c.setLineWidth(label.stroke_pt)
    text = c.beginText()
    text.setTextOrigin(x - pdfmetrics.stringWidth(label.title, label.font, label.size) / 2, baseline)
    text.setFont(label.font, label.size)
    text.setFillColor(HexColor("#17313b"))
    text.setStrokeColor(white)
    text.setTextRenderMode(2)
    text.textOut(label.title)
    c.drawText(text)
    c.restoreState()


def draw_map_page_headers(c, page_id):
    c.saveState()
    c.setFillColor(HexColor("#28434c"))
    c.setFont("Helvetica", 5.0)
    top_y = mm(A4_H - 2.7)
    c.drawString(mm(MARGIN), top_y, f"{page_id} | A4 portrait, print at 100% / Actual Size")
    c.drawRightString(mm(A4_W - MARGIN), top_y, ATTRIBUTION)
    c.drawString(mm(MARGIN), mm(2.0), "200 x 287 mm printable | 10 mm overlap | small marks stay in the 5 mm margin")
    c.restoreState()
    draw_trim_marks(c)


def create_main_pdf(path, native, ocean, points, labels, styles, fonts):
    counts, colors, shapes, _ = styles
    vehicle_points = [point for point in points if point.visual_group == VEHICLE]
    other_points = [point for point in points if point.visual_group != VEHICLE]
    point_hits, region_hits = set(), set()
    page_point_draws, page_region_draws = [], []
    doc = canvas.Canvas(str(path), pagesize=PAGE_SIZE, pageCompression=1)
    doc.setTitle("GTAVI all available points, 36 portrait A4 sheets")
    for row in range(ROWS):
        for col in range(COLS):
            page_id = f"{chr(65 + row)}{col + 1}"
            page_x, page_y, right, bottom = page_window(row, col)
            doc.saveState()
            doc.setFillColor(Color(*(channel / 255 for channel in ocean)))
            doc.rect(mm(MARGIN), mm(MARGIN), mm(PRINT_W), mm(PRINT_H), stroke=0, fill=1)
            doc.saveState()
            clip_printable(doc)
            draw_page_raster(doc, native, row, col)
            point_draws = 0
            for point in vehicle_points + other_points:
                extent = 0.25 if point.visual_group == VEHICLE else 0.51
                if (point.board_x + extent < page_x or point.board_x - extent > right
                        or point.board_y + extent < page_y or point.board_y - extent > bottom):
                    continue
                point_hits.add(point.record_id)
                draw_marker(doc, point, colors, shapes, page_x, page_y)
                point_draws += 1
            region_draws = 0
            for label in sorted(labels, key=lambda item: item.rank, reverse=True):
                if (label.board_x + label.width_mm / 2 < page_x
                        or label.board_x - label.width_mm / 2 > right
                        or label.board_y + label.height_mm / 2 < page_y
                        or label.board_y - label.height_mm / 2 > bottom):
                    continue
                region_hits.add(label.record_id)
                draw_region_label(doc, label, page_x, page_y)
                region_draws += 1
            doc.restoreState()
            doc.restoreState()
            draw_map_page_headers(doc, page_id)
            doc.showPage()
            page_point_draws.append(point_draws)
            page_region_draws.append(region_draws)
            if len(page_point_draws) % 6 == 0:
                print(f"  composed {len(page_point_draws):02d} / 36 map sheets", flush=True)
    doc.save()
    assert len(point_hits) == len(points), f"Only {len(point_hits)} of {len(points)} point records hit a page"
    assert len(region_hits) == len(labels), f"Only {len(region_hits)} of {len(labels)} region labels hit a page"
    return {
        "point_records_with_page_hit": len(point_hits),
        "region_labels_with_page_hit": len(region_hits),
        "point_draw_instances": sum(page_point_draws),
        "region_draw_instances": sum(page_region_draws),
        "page_point_draw_counts": page_point_draws,
        "page_region_draw_counts": page_region_draws,
    }


def draw_wrapped(c, text, x_mm, y_mm, width_mm, font, size, leading=None, color="#28434c"):
    leading = leading or size * 1.25
    x, y, max_width = mm(x_mm), mm(y_mm), mm(width_mm)
    c.setFillColor(HexColor(color))
    c.setFont(font, size)
    lines, line = [], ""
    for word in text.split():
        candidate = word if not line else line + " " + word
        if line and pdfmetrics.stringWidth(candidate, font, size) > max_width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    for item in lines:
        c.drawString(x, y, item)
        y -= leading
    return y / PT_PER_MM


def draw_overview_board(c, native, ocean, x_mm, y_mm, width_mm):
    scale = width_mm / BOARD_W
    board_h = BOARD_H * scale
    map_h = MAP_H * scale
    board_top = y_mm + board_h
    map_bottom = board_top - (MAP_TOP + MAP_H) * scale
    thumb_w = 900
    thumb_h = round(thumb_w * NATIVE_SIZE[1] / NATIVE_SIZE[0])
    overview = native.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
    stream = BytesIO()
    overview.save(stream, format="JPEG", quality=88, subsampling=0)
    stream.seek(0)
    c.saveState()
    c.setFillColor(Color(*(channel / 255 for channel in ocean)))
    c.rect(mm(x_mm), mm(y_mm), mm(width_mm), mm(board_h), stroke=0, fill=1)
    c.drawImage(ImageReader(stream), mm(x_mm), mm(map_bottom), width=mm(width_mm), height=mm(map_h),
                preserveAspectRatio=False, mask=None)
    for row in range(ROWS):
        for col in range(COLS):
            left = x_mm + col * PITCH_X * scale
            top = board_top - row * PITCH_Y * scale
            bottom = top - PRINT_H * scale
            w, h = PRINT_W * scale, PRINT_H * scale
            c.setStrokeColor(white)
            c.setLineWidth(1.0)
            c.rect(mm(left), mm(bottom), mm(w), mm(h), stroke=1, fill=0)
            c.setStrokeColor(HexColor("#f53b5e"))
            c.setLineWidth(0.45)
            c.rect(mm(left), mm(bottom), mm(w), mm(h), stroke=1, fill=0)
            tag_w, tag_h = min(8.2, w - 1), min(4.0, h - 1)
            c.setFillColor(white)
            c.rect(mm(left + 0.8), mm(top - tag_h - 0.8), mm(tag_w), mm(tag_h), stroke=0, fill=1)
            c.setFillColor(HexColor("#17313b"))
            c.setFont("Helvetica-Bold", 4.2)
            c.drawCentredString(mm(left + 0.8 + tag_w / 2), mm(top - tag_h + 0.35),
                                f"{chr(65 + row)}{col + 1}")
    c.setStrokeColor(HexColor("#5f7278"))
    c.setLineWidth(0.35)
    c.rect(mm(x_mm), mm(y_mm), mm(width_mm), mm(board_h), stroke=1, fill=0)
    c.restoreState()


def draw_calibration_line(c):
    x0, y = mm(10), mm(238)
    x1 = x0 + mm(100)
    c.saveState()
    c.setStrokeColor(HexColor("#17313b"))
    c.setLineWidth(0.65)
    c.line(x0, y, x1, y)
    c.line(x0, y - mm(1.5), x0, y + mm(1.5))
    c.line(x1, y - mm(1.5), x1, y + mm(1.5))
    c.setFont("Helvetica", 6.8)
    c.setFillColor(HexColor("#28434c"))
    c.drawString(x0, y + mm(2.0), "100 mm print-size check, not a geographic scale")
    c.restoreState()


def draw_overlap_diagram(c):
    x, y = mm(151), mm(254)
    w, h, overlap = mm(26), mm(8), mm(1.3)
    c.saveState()
    c.setFillColor(HexColor("#e7eef0"))
    c.rect(x, y, w, h, stroke=0, fill=1)
    c.rect(x + w - overlap, y, w, h, stroke=0, fill=1)
    c.setFillColor(HexColor("#f6c85f"))
    c.rect(x + w - overlap, y, overlap, h, stroke=0, fill=1)
    c.setStrokeColor(HexColor("#587078"))
    c.setLineWidth(0.5)
    c.rect(x, y, w, h, stroke=1, fill=0)
    c.rect(x + w - overlap, y, w, h, stroke=1, fill=0)
    c.setFillColor(HexColor("#28434c"))
    c.setFont("Helvetica", 6.1)
    c.drawString(x, y - mm(2.8), "Shared band represents the 10 mm overlap")
    c.restoreState()


def draw_guide_footer(c, page):
    c.saveState()
    c.setFillColor(HexColor("#28434c"))
    c.setFont("Helvetica", 5.0)
    c.drawString(mm(MARGIN), mm(2.0), "Map data: Jean Ropke | jeanropke.github.io/GTAVIMap/ | Map imagery: Rockstar Games")
    c.drawRightString(mm(A4_W - MARGIN), mm(2.0), f"Guide {page}/2")
    c.restoreState()
    draw_trim_marks(c)


def draw_legend_symbol(c, group, x, y, colors, shapes):
    vehicle = group == VEHICLE
    shape = "circle" if vehicle else shapes[group]
    radius = mm(0.95 if vehicle else 1.15)
    color = HexColor(VEHICLE_COLOR) if vehicle else colors[group]
    c.setFillColor(color)
    c.setStrokeColor(color if vehicle else white)
    c.setLineWidth(0 if vehicle else mm(0.12))
    stroke = 0 if vehicle else 1
    if shape == "circle":
        c.circle(x, y, radius, stroke=stroke, fill=1)
    else:
        path = c.beginPath()
        if shape == "square":
            path.rect(x - radius, y - radius, 2 * radius, 2 * radius)
        elif shape == "triangle":
            path.moveTo(x, y + radius)
            path.lineTo(x + radius, y - radius)
            path.lineTo(x - radius, y - radius)
        else:
            path.moveTo(x, y + radius)
            path.lineTo(x + radius, y)
            path.lineTo(x, y - radius)
            path.lineTo(x - radius, y)
        path.close()
        c.drawPath(path, stroke=stroke, fill=1)


def create_guide_pdf(path, native, ocean, points, labels, source, styles, fonts):
    counts, colors, shapes, ordered = styles
    locale = source["locale"]
    regular, bold, unicode_font = fonts
    doc = canvas.Canvas(str(path), pagesize=PAGE_SIZE, pageCompression=1)
    doc.setTitle("GTAVI map printing and assembly guide")

    doc.setFillColor(HexColor("#17313b"))
    doc.setFont(bold, 17)
    doc.drawString(mm(10), mm(286), "GTAVI map printing and assembly guide")
    doc.setFont(regular, 8.1)
    doc.setFillColor(HexColor("#28434c"))
    doc.drawString(mm(10), mm(278), "36 portrait A4 sheets | 6 x 6 row-major layout | finished board 1150 x 1672 mm (115 x 167.2 cm)")

    left_bottom = draw_wrapped(
        doc, "Print portrait A4 at Actual Size / 100%. Disable Fit, Shrink, or other scaling and print one PDF page per sheet. Check the 100 mm test line before bulk printing.",
        10, 269, 92, regular, 7.4, 9.2)
    left_bottom = draw_wrapped(
        doc, "Each sheet has 5 mm unprinted borders and a 200 x 287 mm printable area. Adjacent sheets overlap by 10 mm, on a 190 x 277 mm pitch.",
        10, left_bottom - 1.2, 92, regular, 7.4, 9.2)
    right_bottom = draw_wrapped(
        doc, "Arrange A1-A6, then B1-B6 through F1-F6. Trim one of each pair of 10 mm overlap bands, keep the other, and align roads and crosshair marks.",
        108, 269, 92, regular, 7.4, 9.2)
    draw_wrapped(
        doc, "The 115 x 167.2 cm board is the trimmed printable map, not the outside size of all uncut sheets.",
        108, right_bottom - 1.2, 92, regular, 7.4, 9.2)

    draw_calibration_line(doc)
    doc.setFillColor(HexColor("#28434c"))
    doc.setFont(regular, 7.0)
    doc.drawString(mm(10), mm(225), "Sheet-thumbnail overview; page IDs match the PDF order and overlap layout.")
    overview_w = 145.0
    overview_x = (A4_W - overview_w) / 2
    draw_overview_board(doc, native, ocean, overview_x, 7.0, overview_w)
    draw_guide_footer(doc, 1)
    doc.showPage()

    doc.setFillColor(HexColor("#17313b"))
    doc.setFont(bold, 16)
    doc.drawString(mm(10), mm(285), "Legend and map-data notes")
    summary = (f"{len(points):,} raw POI records | {len(source['category_counts']):,} unique category keys | "
               f"{len(counts)} visual groups | {len(labels)} inline region labels")
    doc.setFont(regular, 8.0)
    doc.setFillColor(HexColor("#28434c"))
    doc.drawString(mm(10), mm(276), summary)
    draw_overlap_diagram(doc)
    doc.setFont(bold, 8.2)
    doc.setFillColor(HexColor("#17313b"))
    doc.drawString(mm(10), mm(260), "Point groups (one symbol per visual group)")
    for index, (group, count) in enumerate(ordered):
        col, row = divmod(index, 7)
        x_mm = 10 + col * 64
        y_mm = 248 - row * 8.4
        draw_legend_symbol(doc, group, mm(x_mm + 2.2), mm(y_mm + 1.15), colors, shapes)
        label = VEHICLE if group == VEHICLE else label_name(group, locale)
        text = f"{label} ({count:,})"
        ensure_font_text(text, unicode_font)
        size = 7.0
        max_width = mm(59)
        while size > 5.8 and pdfmetrics.stringWidth(text, regular, size) > max_width:
            size -= 0.2
        doc.setFont(regular, size)
        doc.setFillColor(HexColor("#17313b"))
        doc.drawString(mm(x_mm + 6.2), mm(y_mm), text)

    notes = (
        f"Includes all {len(points):,} raw records, including normally hidden and spoiler points. The {len(source['category_counts']):,} unique category keys are collapsed into {len(counts)} visual groups; symbols do not identify individual categories.",
        "Coincident points are intentionally not displaced and may overlap at this print scale. No individual point records are labeled.",
        "All 96 region names are printed inline. Wildlife distribution samples are separate from these datasets and are excluded.",
        "Map and point data by Jean Ropke: https://jeanropke.github.io/GTAVIMap/ | Map imagery: Rockstar Games.",
    )
    y = 181.0
    for note in notes:
        y = draw_wrapped(doc, note, 10, y, 190, regular, 8.0, 10.4) - 2.0
    draw_guide_footer(doc, 2)
    doc.showPage()
    doc.save()


def verify_pdf(path, expected_pages):
    reader = PdfReader(str(path), strict=True)
    if len(reader.pages) != expected_pages:
        raise AssertionError(f"{path.name}: expected {expected_pages} pages, got {len(reader.pages)}")
    for index, page in enumerate(reader.pages, 1):
        box = page.mediabox
        if (abs(float(box.width) - PAGE_SIZE[0]) > 0.01
                or abs(float(box.height) - PAGE_SIZE[1]) > 0.01):
            raise AssertionError(f"{path.name} page {index} is not exact A4 portrait: {box}")
        content = page.get_contents()
        if content is None or not content.get_data().strip():
            raise AssertionError(f"{path.name} page {index} is empty")
    return reader


def render_samples(main_pdf, guide_pdf):
    matrix = fitz.Matrix(120 / 72, 120 / 72)
    sample_paths = {8: OUTPUT_DIR / "print-sample-B3.png",
                    15: OUTPUT_DIR / "print-sample-C4.png"}
    dimensions = {}
    with fitz.open(main_pdf) as document:
        for index, path in sample_paths.items():
            page = document[index]
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            expected = (page.rect * matrix).irect
            if (pix.width, pix.height) != (expected.width, expected.height):
                raise AssertionError(f"Unexpected 120 DPI sample dimensions: {pix.width}x{pix.height}")
            pix.save(str(path))
            dimensions[path.name] = [pix.width, pix.height]
    overview_path = OUTPUT_DIR / "gtavi-assembly-overview.jpg"
    with fitz.open(guide_pdf) as document:
        page = document[0]
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        expected = (page.rect * matrix).irect
        if (pix.width, pix.height) != (expected.width, expected.height):
            raise AssertionError(f"Unexpected guide overview dimensions: {pix.width}x{pix.height}")
        Image.frombytes("RGB", (pix.width, pix.height), pix.samples).save(
            overview_path, format="JPEG", quality=94, subsampling=0)
        dimensions[overview_path.name] = [pix.width, pix.height]
    return dimensions


def main():
    validate_layout_math()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    ocean = load_preview_ocean()
    with Image.open(CITY_REFERENCE) as reference:
        if reference.size != (1024, 1024):
            raise ValueError(f"Expected 1024x1024 native city reference, got {reference.size}")
    print("Validating cached PMTiles archive or downloading it once...", flush=True)
    archive_path = OUTPUT_DIR / "day_v4.pmtiles"
    try:
        archive_size, header, archive_bounds = read_archive_header(archive_path)
        print(f"  reusing valid archive ({archive_size:,} bytes)", flush=True)
        if archive_size != EXPECTED_ARCHIVE_BYTES:
            print("  cached size differs from the observed size; PMTiles header is consistent", flush=True)
    except (OSError, ValueError):
        archive_size, header, archive_bounds = download_archive(archive_path)
        print(f"  downloaded and validated archive ({archive_size:,} bytes)", flush=True)

    print("Extracting the native z14 print crop...", flush=True)
    with archive_path.open("rb") as archive:
        reader, _ = reader_for_handle(archive, archive_size)
        validate_header(reader.header(), archive_size)
        native = extract_native(reader)
    check_city_patch(native)
    native_path = OUTPUT_DIR / "day-map-z14.jpg"
    native.save(native_path, format="JPEG", quality=95, subsampling=0, dpi=(DPI, DPI))
    with Image.open(native_path) as saved:
        if saved.format != "JPEG" or saved.size != NATIVE_SIZE:
            raise AssertionError(f"Invalid saved native raster: {saved.format} {saved.size}")
    print(f"  raw z14 city patch matched the reference before JPEG encoding; saved {NATIVE_SIZE[0]}x{NATIVE_SIZE[1]} crop at {DPI:.2f} DPI",
          flush=True)

    print("Fetching and validating all POI and region datasets...", flush=True)
    source = fetch_datasets()
    points, region_records = source["points"], source["regions"]
    styles = group_styles(points)
    counts, colors, shapes, legend = styles
    if len(region_records) != 96:
        raise AssertionError("Region label coverage changed after validation")
    fonts = register_fonts()
    labels = layout_region_labels(region_records, fonts)
    category_key_duplicates = {key: count for key, count in source["category_entries_by_key"].items()
                               if count > 1}
    marker_key_duplicates = {key: count for key, count in source["marker_key_counts"].items()
                             if count > 1}
    coords = Counter((point.x, point.y) for point in points)

    main_pdf = OUTPUT_DIR / "gtavi-day-all-points-36-a4.pdf"
    guide_pdf = OUTPUT_DIR / "gtavi-printing-guide.pdf"
    print("Composing 36 vector-overlaid A4 sheets...", flush=True)
    coverage = create_main_pdf(main_pdf, native, ocean, points, labels, styles, fonts)
    assert coverage["point_records_with_page_hit"] == len(points)
    assert coverage["region_labels_with_page_hit"] == len(region_records)
    verify_pdf(main_pdf, 36)
    print("Composing the two-page printing and assembly guide...", flush=True)
    create_guide_pdf(guide_pdf, native, ocean, points, labels, source, styles, fonts)
    verify_pdf(guide_pdf, 2)
    sample_dimensions = render_samples(main_pdf, guide_pdf)

    unique_group_rows = [{"group": group, "label": VEHICLE if group == VEHICLE else label_name(group, source["locale"]),
                          "count": count} for group, count in legend]
    metadata_path = OUTPUT_DIR / "print-metadata.json"
    metadata = {
        "source": {"poi_data": MAP_ROOT, "archive_url": ARCHIVE_URL,
                   "attribution": ATTRIBUTION, "dataset_count": source["dataset_count"]},
        "archive": {"file": archive_path.name, "size_bytes": archive_size,
                    "observed_size_bytes": EXPECTED_ARCHIVE_BYTES, "pmtiles_version": 3,
                    "tile_type": "JPEG", "min_zoom": int(header["min_zoom"]),
                    "max_zoom": int(header["max_zoom"]), "bounds": list(archive_bounds)},
        "raster": {"file": native_path.name, "zoom": Z14, "native_pixels": list(NATIVE_SIZE),
                   "dpi": round(DPI, 2), "z11_crop": list(BASE),
                   "z14_world_pixel_box": list(Z14_WORLD_BOX),
                   "z14_tile_range_inclusive": {"x": list(TILE_RANGE[:2]), "y": list(TILE_RANGE[2:])},
                   "tiles_extracted": 2288,
                   "raw_city_patch_verified_before_lossy_jpeg_save": True,
                   "ocean_rgb": list(ocean)},
        "layout": {"a4_mm": [A4_W, A4_H], "pdf_pages": 36, "margins_mm": MARGIN,
                   "printable_mm": [PRINT_W, PRINT_H], "overlap_mm": OVERLAP,
                   "pitch_mm": [PITCH_X, PITCH_Y], "grid": [COLS, ROWS],
                   "board_mm": [BOARD_W, BOARD_H], "page_order": "row-major A1 through F6"},
        "counts": {"point_records": len(points), "unique_category_keys": len(source["category_counts"]),
                   "category_entries": source["category_entries"],
                   "category_marker_counts": dict(sorted(source["category_counts"].items())),
                   "category_key_duplicate_entries": sum(n - 1 for n in category_key_duplicates.values()),
                   "category_key_duplicates": category_key_duplicates,
                   "hidden_markers": source["hidden_count"],
                   "default_hidden_category_entries": source["default_hidden_entries"],
                   "unique_default_hidden_category_keys": len(source["default_hidden_keys"]),
                   "marker_key_duplicate_records": sum(n - 1 for n in marker_key_duplicates.values()),
                   "marker_key_duplicates": marker_key_duplicates,
                   "coordinate_overlap_locations": sum(n > 1 for n in coords.values()),
                   "coordinate_overlap_extra_records": sum(n - 1 for n in coords.values() if n > 1),
                   "region_labels": len(region_records), "visual_group_count": len(counts),
                   "group_counts": unique_group_rows},
        "coverage": coverage,
        "outputs": {"map_pdf": main_pdf.name, "guide_pdf": guide_pdf.name,
                    "overview_jpg": "gtavi-assembly-overview.jpg",
                    "sample_pages": ["print-sample-B3.png", "print-sample-C4.png"],
                    "supporting_native_raster_not_a_pdf_deliverable": native_path.name,
                    "cached_archive_not_a_pdf_deliverable": archive_path.name,
                    "sample_dimensions_px": sample_dimensions,
                    "metadata": metadata_path.name},
    }
    with metadata_path.open("w", encoding="utf-8") as output:
        json.dump(metadata, output, indent=2, sort_keys=True)
        output.write("\n")
    print(json.dumps({
        "map_pdf": main_pdf.name,
        "guide_pdf": guide_pdf.name,
        "point_records": len(points),
        "category_keys": len(source["category_counts"]),
        "category_entries": source["category_entries"],
        "hidden_markers": source["hidden_count"],
        "region_labels": len(region_records),
        "visual_groups": len(counts),
        "point_page_coverage": coverage["point_records_with_page_hit"],
        "region_page_coverage": coverage["region_labels_with_page_hit"],
        "supporting_native_raster": native_path.name,
        "metadata": metadata_path.name,
    }, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()

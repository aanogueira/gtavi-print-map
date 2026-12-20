#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow"]
# ///
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
PREVIEW_DIR = ROOT / "outputs" / "preview"
DATA_ROOT = "https://jeanropke.github.io/GTAVIMap"
INPUT = PREVIEW_DIR / "day-full-map.png"
BASE = (410, 246, 1782, 1864)
MAP_W, MAP_H, MARGIN, PANEL_TOP = 1540, 2236, 50, 168
PAGE_W, PAGE_H, STEP_X, STEP_Y = 400, 574, 380, 554
VEHICLE, VEHICLE_COLOR = "Vehicle spawns", "#899ba1"
PALETTE = ("#ff595e", "#ff924c", "#ffca3a", "#8ac926", "#52b788", "#00b4d8",
           "#1982c4", "#4361ee", "#6a4c93", "#b5179e", "#f72585", "#e76f51",
           "#2a9d8f", "#90be6d", "#577590", "#f15bb5", "#9b5de5", "#00bbf9",
           "#f8961e", "#277da1")
SHAPES = ("circle", "square", "triangle", "diamond")
RETRY_HTTP = {408, 425, 429, 500, 502, 503, 504}
MAX_BYTES = 20 * 1024 * 1024


def number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value): raise ValueError(f"{label} must be a finite number")
    return float(value)


def pixel(x, y): return (x + 15872) / 12, (13312 - y) / 12


def same_origin(path):
    url = urllib.parse.urljoin(DATA_ROOT + "/", path)
    parsed = urllib.parse.urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname != "jeanropke.github.io"
            or parsed.port not in (None, 443) or parsed.username or parsed.password):
        raise ValueError(f"Dataset URL is not same-origin HTTPS: {url}")
    return url


def get_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "GTAVI-map-proof/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                length = response.headers.get("Content-Length")
                if length and int(length) > MAX_BYTES:
                    raise ValueError(f"Response exceeds 20 MB: {url}")
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError(f"Response exceeds 20 MB: {url}")
                return json.loads(data)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_HTTP or attempt == 2:
                raise
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, (TimeoutError, ConnectionError, socket.gaierror)) or attempt == 2:
                raise
        except (TimeoutError, ConnectionError, socket.gaierror):
            if attempt == 2:
                raise
        time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"Could not fetch {url}")


def font(size):
    try:
        return ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def label_name(key, locale):
    value = locale.get(f"base.{key}.name")
    return value if isinstance(value, str) and value.strip() else key.replace("_", " ").replace("-", " ").title()


def visual_group(group): return VEHICLE if group.startswith("native_vehicle_") else group


def symbol(draw, x, y, shape, color, radius, halo=0):
    if halo:
        draw.ellipse((x - halo, y - halo, x + halo, y + halo), fill="#ffffff")
    if shape == "square":
        draw.rectangle((x - radius, y - radius, x + radius, y + radius), fill=color)
    elif shape == "triangle":
        draw.polygon(((x, y - radius), (x + radius, y + radius), (x - radius, y + radius)), fill=color)
    elif shape == "diamond":
        draw.polygon(((x, y - radius), (x + radius, y), (x, y + radius), (x - radius, y)), fill=color)
    else:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)


def region_text(draw, size, anchor, text, face):
    box = draw.textbbox((0, 0), text, font=face, stroke_width=2)
    l, t, r, b = box
    x, y = anchor
    tx, ty = x - (l + r) / 2, y - (t + b) / 2
    tx = min(max(tx, 2 - l), size[0] - 2 - r)
    ty = min(max(ty, 2 - t), size[1] - 2 - b)
    cx, cy = tx + (l + r) / 2, ty + (t + b) / 2
    if abs(cx - x) > 0.5 or abs(cy - y) > 0.5:
        draw.line((x, y, min(max(x, tx + l), tx + r), min(max(y, ty + t), ty + b)), fill="#ffffff", width=1)
    draw.text((tx, ty), text, font=face, fill="#17313b", stroke_width=2, stroke_fill="#ffffff")


def main():
    assert pixel(-15872, 13312) == (0.0, 0.0) and pixel(8704, -11264) == (2048.0, 2048.0)
    with Image.open(INPUT) as im:
        if im.size != (2048, 2048):
            raise ValueError(f"Expected 2048x2048 source map, got {im.size}")
        source = im.convert("RGB")

    manifest = get_json(DATA_ROOT + "/data/datasets.json")
    if not isinstance(manifest, dict) or "version" not in manifest or not isinstance(manifest.get("datasets"), list):
        raise ValueError("datasets.json must contain version and datasets")
    datasets = manifest["datasets"]
    if any(not isinstance(d, dict) or any(not isinstance(d.get(k), str) or not d[k]
                                          for k in ("id", "path", "mode", "type")) for d in datasets):
        raise ValueError("Each dataset needs string id, path, mode, and type fields")
    urls = [same_origin(d["path"]) for d in datasets]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(get_json, url) for url in urls]
        regions_future = pool.submit(get_json, DATA_ROOT + "/data/gtavi/regions.json")
        locale_future = pool.submit(get_json, DATA_ROOT + "/locales/en.json")
        files = [f.result() for f in futures]
        regions, locale = regions_future.result(), locale_future.result()
    if not isinstance(locale, dict):
        raise ValueError("English locale must be a flat key/value object")

    points, category_counts, hidden_categories = [], Counter(), set()
    category_entries = hidden_count = 0
    for data in files:
        if not isinstance(data, list): raise ValueError("Each dataset file must be a category array")
        for cat in data:
            if not isinstance(cat, dict): raise ValueError("Category entries must be objects")
            key, group, markers = cat.get("key"), cat.get("group"), cat.get("markers")
            if not isinstance(key, str) or not key or not isinstance(group, str) or not group or not isinstance(markers, list): raise ValueError("Category needs key, group, and markers")
            category_entries += 1
            default_hidden = cat.get("defaultHidden", False)
            if not isinstance(default_hidden, bool): raise ValueError(f"{key}.defaultHidden must be boolean")
            if default_hidden:
                hidden_categories.add(key)
            category_counts[key] += len(markers)
            for marker in markers:
                if not isinstance(marker, dict) or not isinstance(marker.get("key"), str) or not marker["key"]: raise ValueError(f"{key} contains a marker without a key")
                mk = marker["key"]
                x, y = number(marker.get("x"), f"{key}/{mk}.x"), number(marker.get("y"), f"{key}/{mk}.y")
                anchor = marker.get("mapAnchor")
                if anchor is not None:
                    if not isinstance(anchor, dict): raise ValueError(f"{key}/{mk}.mapAnchor must be an object")
                    x, y = number(anchor.get("x"), f"{key}/{mk}.mapAnchor.x"), number(anchor.get("y"), f"{key}/{mk}.mapAnchor.y")
                x, y = pixel(x, y)
                if not (0 <= x < 2048 and 0 <= y < 2048): raise ValueError(f"Point outside full map extent: {key}/{mk} at {x},{y}")
                hidden = marker.get("hidden", False)
                if not isinstance(hidden, bool): raise ValueError(f"{key}/{mk}.hidden must be boolean")
                hidden_count += hidden
                points.append((key, group, mk, x, y))

    if not isinstance(regions, list): raise ValueError("regions.json must be an array")
    labels = []
    for group in regions:
        if not isinstance(group, dict) or not isinstance(group.get("key"), str) or not isinstance(group.get("markers"), list): raise ValueError("Region group needs key and markers")
        for item in group["markers"]:
            if not isinstance(item, dict) or not isinstance(item.get("title"), str) or not item["title"].strip(): raise ValueError("Region labels need a title")
            x, y = pixel(number(item.get("x"), "region.x"), number(item.get("y"), "region.y"))
            if not (0 <= x < 2048 and 0 <= y < 2048): raise ValueError(f"Region label outside full map extent: {item['title']}")
            importance = item.get("importance")
            importance_rank = 0 if importance == "major" else 1 if importance == "regional" else 2
            labels.append((item["title"], x, y, importance_rank, number(item.get("minZoom", 0), "minZoom")))

    if len(points) < 10000: raise ValueError(f"Unexpectedly few points: {len(points)}")
    coords = [(p[3], p[4]) for p in points]
    overlaps = Counter(coords)
    anchors = coords + [(r[1], r[2]) for r in labels]
    xs, ys = [p[0] for p in anchors], [p[1] for p in anchors]
    l, t, r, b = BASE
    outside = min(xs) < l or max(xs) >= r or min(ys) < t or max(ys) >= b
    crop = (max(0, min(l, math.floor(min(xs) - 12))) if min(xs) < l else l,
            max(0, min(t, math.floor(min(ys) - 12))) if min(ys) < t else t,
            min(2048, max(r, math.ceil(max(xs) + 12) + 1)) if max(xs) >= r else r,
            min(2048, max(b, math.ceil(max(ys) + 12) + 1)) if max(ys) >= b else b)
    expanded = crop != BASE
    preview = source.crop(crop).resize(((crop[2] - crop[0]) * 2, (crop[3] - crop[1]) * 2), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(preview)
    group_counts = Counter(visual_group(p[1]) for p in points)
    others = sorted(g for g in group_counts if g != VEHICLE)
    colors = {g: PALETTE[i % len(PALETTE)] for i, g in enumerate(others)}
    shapes = {g: SHAPES[i % len(SHAPES)] for i, g in enumerate(others)}
    drawn = 0
    for vehicles_first in (True, False):
        for _, group, _, x, y in points:
            vehicle = group.startswith("native_vehicle_")
            if vehicle != vehicles_first:
                continue
            x, y = (x - crop[0]) * 2, (y - crop[1]) * 2
            symbol(draw, x, y, "circle", VEHICLE_COLOR, 1.5) if vehicle else symbol(
                draw, x, y, shapes[group], colors[group], 2.3, 3.2)
            drawn += 1
    assert drawn == len(points)
    ordered = sorted(labels, key=lambda item: (item[3], item[4]))
    for title, x, y, importance_rank, _ in reversed(ordered):
        region_text(draw, preview.size, ((x - crop[0]) * 2, (y - crop[1]) * 2), title,
                    font(22 if importance_rank == 0 else 16 if importance_rank == 1 else 12))

    output_dir = PREVIEW_DIR
    map_path = output_dir / "day-all-points-map-preview.png"
    preview.save(map_path, format="PNG", optimize=True)
    corners = [source.getpixel(pt) for pt in ((0, 0), (2047, 0), (0, 2047), (2047, 2047))]
    ocean = tuple(round(sum(c[i] for c in corners) / 4) for i in range(3))
    panel = Image.new("RGB", (MAP_W, MAP_H), ocean)
    scale = min(MAP_W / preview.width, MAP_H / preview.height)
    size = (round(preview.width * scale), round(preview.height * scale))
    fitted = preview.resize(size, Image.Resampling.LANCZOS)
    panel.paste(fitted, ((MAP_W - size[0]) // 2, (MAP_H - size[1]) // 2))
    assert MAP_W == PAGE_W + 3 * STEP_X and MAP_H == PAGE_H + 3 * STEP_Y
    overlay = Image.new("RGBA", (MAP_W, MAP_H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(overlay)
    for row in range(4):
        for col in range(4):
            x, y = col * STEP_X, row * STEP_Y
            box = (x, y, x + PAGE_W - 1, y + PAGE_H - 1)
            pd.rectangle(box, outline=(255, 255, 255, 245), width=6)
            pd.rectangle(box, outline=(245, 55, 90, 255), width=3)
            pd.text((x + 12, y + 10), f"{chr(65 + row)}{col + 1}", font=font(24), fill="#f53b5e",
                    stroke_width=3, stroke_fill="#ffffff")
    panel = Image.alpha_composite(panel.convert("RGBA"), overlay).convert("RGB")

    legend = sorted(group_counts.items(), key=lambda item: (-item[1], label_name(item[0], locale).casefold()))
    rows, title_y = math.ceil(len(legend) / 3), PANEL_TOP + MAP_H + 28
    start_y, footer_y = title_y + 40, title_y + 40 + rows * 34 + 28
    poster = Image.new("RGB", (MAP_W + 2 * MARGIN, footer_y + 3 * 25 + 32), "#f3f4ef")
    out = ImageDraw.Draw(poster)
    out.text((MARGIN, 30), "All available points: print proof", font=font(40), fill="#17313b")
    out.text((MARGIN, 88), f"{len(points):,} points | {len(category_counts):,} categories | {len(labels):,} region labels",
             font=font(25), fill="#28434c")
    out.text((MARGIN, 124), "16 portrait A4 sheets | 77 x 111.8 cm | 10 mm overlap", font=font(22), fill="#28434c")
    poster.paste(panel, (MARGIN, PANEL_TOP))
    out = ImageDraw.Draw(poster)
    out.text((MARGIN, title_y), "Point groups", font=font(24), fill="#17313b")
    for i, (group, count) in enumerate(legend):
        col, row = i % 3, i // 3
        x, y = MARGIN + col * (MAP_W // 3) + 8, start_y + row * 34
        shape, color = ("circle", VEHICLE_COLOR) if group == VEHICLE else (shapes[group], colors[group])
        symbol(out, x + 8, y + 13, shape, color, 5, 7)
        name = VEHICLE if group == VEHICLE else label_name(group, locale)
        out.text((x + 25, y), f"{name} ({count:,})", font=font(18), fill="#17313b")
    footer = ("Includes spoilers and normally hidden points. Wildlife distribution samples are separate.",
              "Preview imagery only. Final PDF needs higher-resolution tiles.",
              "Source: https://jeanropke.github.io/GTAVIMap/ | Map data © Rockstar Games.")
    for i, text in enumerate(footer):
        out.text((MARGIN, footer_y + i * 25), text, font=font(17), fill="#28434c")

    proof_path = output_dir / "day-all-points-16-a4-proof.jpg"
    poster.save(proof_path, format="JPEG", quality=94, subsampling=0, optimize=True)
    with Image.open(map_path) as check:
        assert check.size == preview.size
    with Image.open(proof_path) as check:
        assert check.size == poster.size
    assert drawn == len(points) and len(points) >= 10000
    print(json.dumps({
        "point_count": len(points), "category_count": len(category_counts),
        "category_entry_count": category_entries, "dataset_count": len(urls),
        "hidden_true_count": hidden_count, "default_hidden_count": len(hidden_categories),
        "coordinate_overlap_count": sum(n - 1 for n in overlaps.values() if n > 1),
        "group_counts": [{"group": VEHICLE if g == VEHICLE else label_name(g, locale), "count": n} for g, n in legend],
        "region_label_count": len(labels), "drawn_point_count": drawn,
        "point_bounds_px": [min(p[3] for p in points), min(p[4] for p in points),
                            max(p[3] for p in points), max(p[4] for p in points)],
        "any_outside_initial_crop": outside, "expanded_crop": expanded, "crop_box": crop,
        "outputs": [{"path": str(map_path), "width": preview.width, "height": preview.height},
                    {"path": str(proof_path), "width": poster.width, "height": poster.height}],
    }, sort_keys=True))


if __name__ == "__main__":
    main()

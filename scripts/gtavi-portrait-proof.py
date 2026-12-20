# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow"]
# ///
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageStat


ROOT = Path(__file__).resolve().parents[1]
PREVIEW_DIR = ROOT / "outputs" / "preview"
SOURCE = PREVIEW_DIR / "day-full-map.png"
CROP_PATH = PREVIEW_DIR / "day-portrait-crop.png"
PROOF_PATH = PREVIEW_DIR / "day-portrait-print-preview.jpg"

NORMALIZED_CROP = (0.20, 0.12, 0.87, 0.91)
PRINTABLE_PAGE_MM = (200, 287)
OVERLAP_MM = 10
GRID_COLUMNS = 3
GRID_ROWS = 3
GRID_WIDTH_MM = GRID_COLUMNS * PRINTABLE_PAGE_MM[0] - (GRID_COLUMNS - 1) * OVERLAP_MM
GRID_HEIGHT_MM = GRID_ROWS * PRINTABLE_PAGE_MM[1] - (GRID_ROWS - 1) * OVERLAP_MM

THUMB_SIZE = 650
GRID_WIDTH_PX = THUMB_SIZE
GRID_HEIGHT_PX = round(GRID_WIDTH_PX * GRID_HEIGHT_MM / GRID_WIDTH_MM)
CANVAS_SIZE = (1520, 1280)
LEFT_X = 64
RIGHT_X = 806
ART_Y = 220
ORANGE = "#f47621"
INK = "#26343b"
MUTED = "#66747a"


def load_font(size, bold=False):
    candidates = (
        [
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/Library/Fonts/Arial Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/Library/Fonts/Arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for candidate in candidates:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def px_x(mm):
    return min(GRID_WIDTH_PX - 1, round(mm * GRID_WIDTH_PX / GRID_WIDTH_MM))


def px_y(mm):
    return min(GRID_HEIGHT_PX - 1, round(mm * GRID_HEIGHT_PX / GRID_HEIGHT_MM))


def main():
    with Image.open(SOURCE) as opened:
        assert opened.size == (2048, 2048), f"Expected 2048x2048 input, got {opened.size}"
        source = opened.convert("RGB")

    source_width, source_height = source.size
    left, top, right, bottom = (
        round(NORMALIZED_CROP[0] * source_width),
        round(NORMALIZED_CROP[1] * source_height),
        round(NORMALIZED_CROP[2] * source_width),
        round(NORMALIZED_CROP[3] * source_height),
    )
    assert 0 <= left < right <= source_width and 0 <= top < bottom <= source_height
    crop_box = (left, top, right, bottom)
    crop = source.crop(crop_box)
    crop.save(CROP_PATH, format="PNG")

    corner_size = 24
    corner_boxes = (
        (0, 0, corner_size, corner_size),
        (source_width - corner_size, 0, source_width, corner_size),
        (0, source_height - corner_size, corner_size, source_height),
        (source_width - corner_size, source_height - corner_size, source_width, source_height),
    )
    corner_means = [ImageStat.Stat(source.crop(box)).mean[:3] for box in corner_boxes]
    ocean_color = tuple(round(sum(sample[channel] for sample in corner_means) / len(corner_means)) for channel in range(3))

    fit_scale = min(GRID_WIDTH_PX / crop.width, GRID_HEIGHT_PX / crop.height)
    fit_size = (round(crop.width * fit_scale), round(crop.height * fit_scale))
    assert fit_size[0] <= GRID_WIDTH_PX and fit_size[1] <= GRID_HEIGHT_PX
    fitted_crop = crop.resize(fit_size, Image.Resampling.LANCZOS)
    fit_offset = ((GRID_WIDTH_PX - fit_size[0]) // 2, (GRID_HEIGHT_PX - fit_size[1]) // 2)
    grid_preview = Image.new("RGB", (GRID_WIDTH_PX, GRID_HEIGHT_PX), ocean_color)
    grid_preview.paste(fitted_crop, fit_offset)

    guides = Image.new("RGBA", grid_preview.size, (0, 0, 0, 0))
    guide_draw = ImageDraw.Draw(guides)
    for start_mm in (PRINTABLE_PAGE_MM[0] - OVERLAP_MM, 2 * (PRINTABLE_PAGE_MM[0] - OVERLAP_MM)):
        x0, x1 = px_x(start_mm), px_x(start_mm + OVERLAP_MM)
        guide_draw.rectangle((x0, 0, max(x0, x1 - 1), GRID_HEIGHT_PX - 1), fill=(244, 142, 62, 42))
    for start_mm in (PRINTABLE_PAGE_MM[1] - OVERLAP_MM, 2 * (PRINTABLE_PAGE_MM[1] - OVERLAP_MM)):
        y0, y1 = px_y(start_mm), px_y(start_mm + OVERLAP_MM)
        guide_draw.rectangle((0, y0, GRID_WIDTH_PX - 1, max(y0, y1 - 1)), fill=(244, 142, 62, 42))

    label_font = load_font(15, bold=True)
    for row in range(GRID_ROWS):
        for column in range(GRID_COLUMNS):
            page_x_mm = column * (PRINTABLE_PAGE_MM[0] - OVERLAP_MM)
            page_y_mm = row * (PRINTABLE_PAGE_MM[1] - OVERLAP_MM)
            page_box = (
                px_x(page_x_mm),
                px_y(page_y_mm),
                px_x(page_x_mm + PRINTABLE_PAGE_MM[0]),
                px_y(page_y_mm + PRINTABLE_PAGE_MM[1]),
            )
            guide_draw.rectangle(page_box, outline=(255, 255, 250, 235), width=3)
            guide_draw.rectangle(page_box, outline=(30, 44, 50, 225), width=1)

    grid_preview = Image.alpha_composite(grid_preview.convert("RGBA"), guides).convert("RGB")
    grid_draw = ImageDraw.Draw(grid_preview)
    for row, row_label in enumerate("ABC"):
        for column in range(GRID_COLUMNS):
            page_x_mm = column * (PRINTABLE_PAGE_MM[0] - OVERLAP_MM)
            page_y_mm = row * (PRINTABLE_PAGE_MM[1] - OVERLAP_MM)
            label = f"{row_label}{column + 1}"
            label_x = px_x(page_x_mm) + 10
            label_y = px_y(page_y_mm) + 10
            text_box = grid_draw.textbbox((0, 0), label, font=label_font)
            text_width = text_box[2] - text_box[0]
            text_height = text_box[3] - text_box[1]
            tag_box = (label_x, label_y, label_x + text_width + 14, label_y + text_height + 10)
            grid_draw.rectangle(tag_box, fill="#fffefa", outline=INK, width=1)
            grid_draw.text(
                (label_x + 7 - text_box[0], label_y + 5 - text_box[1]),
                label,
                font=label_font,
                fill="#11191d",
            )

    canvas = Image.new("RGB", CANVAS_SIZE, "#f5f2ec")
    draw = ImageDraw.Draw(canvas)
    draw.text((64, 34), "Portrait map proof", font=load_font(36, bold=True), fill=INK)
    draw.text(
        (64, 88),
        "Proposed ocean trim, no stretching. 9 portrait A4 sheets, 3 columns x 3 rows.",
        font=load_font(17),
        fill=MUTED,
    )
    draw.line((64, 137, 1456, 137), fill="#d5d0c7", width=1)

    draw.text((LEFT_X, 158), "Full archive and proposed crop", font=load_font(20, bold=True), fill=INK)
    draw.text(
        (LEFT_X, 189),
        f"2048 x 2048 px  |  crop {crop.width} x {crop.height} px",
        font=load_font(14),
        fill=MUTED,
    )
    draw.text((RIGHT_X, 158), "Assembly: 58 x 84.1 cm", font=load_font(20, bold=True), fill=INK)
    draw.text(
        (RIGHT_X, 189),
        "3 x 3 portrait A4  |  200 x 287 mm printable, 10 mm overlap",
        font=load_font(14),
        fill=MUTED,
    )

    full_preview = source.resize((THUMB_SIZE, THUMB_SIZE), Image.Resampling.LANCZOS)
    canvas.paste(full_preview, (LEFT_X, ART_Y))
    draw.rectangle((LEFT_X, ART_Y, LEFT_X + THUMB_SIZE - 1, ART_Y + THUMB_SIZE - 1), outline="#b9b5ae", width=1)
    crop_outline = (
        LEFT_X + round(left * THUMB_SIZE / source_width),
        ART_Y + round(top * THUMB_SIZE / source_height),
        LEFT_X + round(right * THUMB_SIZE / source_width),
        ART_Y + round(bottom * THUMB_SIZE / source_height),
    )
    draw.rectangle(crop_outline, outline=ORANGE, width=4)
    draw.line((LEFT_X, ART_Y + THUMB_SIZE + 22, LEFT_X + 30, ART_Y + THUMB_SIZE + 22), fill=ORANGE, width=4)
    draw.text(
        (LEFT_X + 40, ART_Y + THUMB_SIZE + 12),
        "Orange outline: proposed ocean trim",
        font=load_font(14),
        fill=MUTED,
    )

    canvas.paste(grid_preview, (RIGHT_X, ART_Y))
    draw.rectangle(
        (RIGHT_X, ART_Y, RIGHT_X + GRID_WIDTH_PX - 1, ART_Y + GRID_HEIGHT_PX - 1),
        outline="#b9b5ae",
        width=1,
    )
    draw.line((64, 1190, 1456, 1190), fill="#d5d0c7", width=1)
    draw.text(
        (64, 1204),
        "Preview resolution only. Final print tiles will use a higher zoom.",
        font=load_font(15),
        fill=INK,
    )
    draw.text(
        (64, 1234),
        "Source: jeanropke.github.io/GTAVIMap/ | Map imagery: Rockstar Games",
        font=load_font(13),
        fill=MUTED,
    )
    canvas.save(PROOF_PATH, format="JPEG", quality=94, optimize=True)

    with Image.open(CROP_PATH) as saved_crop:
        crop_file_size = saved_crop.size
        assert crop_file_size == crop.size
    with Image.open(PROOF_PATH) as saved_proof:
        proof_file_size = saved_proof.size
        assert proof_file_size == CANVAS_SIZE

    checks = {
        "input_is_2048_square": source.size == (2048, 2048),
        "crop_bounds_valid": 0 <= left < right <= source_width and 0 <= top < bottom <= source_height,
        "crop_png_dimensions_match": crop_file_size == crop.size,
        "proof_jpeg_dimensions_match": proof_file_size == CANVAS_SIZE,
        "grid_ratio_matches_580_by_841": abs(GRID_WIDTH_PX / GRID_HEIGHT_PX - GRID_WIDTH_MM / GRID_HEIGHT_MM) < 0.001,
        "crop_fit_is_contained": fit_size[0] <= GRID_WIDTH_PX and fit_size[1] <= GRID_HEIGHT_PX,
    }
    assert all(checks.values()), checks

    metadata = {
        "paths": {
            "source": str(SOURCE),
            "crop": str(CROP_PATH),
            "print_preview": str(PROOF_PATH),
        },
        "dimensions_px": {
            "input": list(source.size),
            "crop": list(crop.size),
            "saved_crop": list(crop_file_size),
            "print_preview": list(proof_file_size),
            "grid": [GRID_WIDTH_PX, GRID_HEIGHT_PX],
            "fit_crop": list(fit_size),
        },
        "crop": {
            "normalized": {
                "left": NORMALIZED_CROP[0],
                "top": NORMALIZED_CROP[1],
                "right": NORMALIZED_CROP[2],
                "bottom": NORMALIZED_CROP[3],
            },
            "pixels": {"left": left, "top": top, "right": right, "bottom": bottom},
        },
        "grid": {
            "columns": GRID_COLUMNS,
            "rows": GRID_ROWS,
            "page_printable_mm": list(PRINTABLE_PAGE_MM),
            "overlap_mm": OVERLAP_MM,
            "assembly_mm": [GRID_WIDTH_MM, GRID_HEIGHT_MM],
        },
        "checks": checks,
    }
    print(json.dumps(metadata, indent=2, default=str))


if __name__ == "__main__":
    main()

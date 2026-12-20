#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow", "pmtiles", "reportlab", "pypdf", "pymupdf"]
# ///
"""Create a Portuguese Portugal guide from the cached GTAVI print assets."""

from importlib.util import module_from_spec, spec_from_file_location
from itertools import chain, repeat
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unicodedata

import fitz
from PIL import Image
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
OUTDIR = ROOT / "outputs" / "print"
PREVIEW_DIR = ROOT / "outputs" / "preview"
EXPORTER_PATH = Path(__file__).resolve().with_name("gtavi-print-export.py")
METADATA_PATH = OUTDIR / "print-metadata.json"
RASTER_PATH = OUTDIR / "day-map-z14.jpg"
PDF_PATH = OUTDIR / "gtavi-printing-guide-pt-PT.pdf"
PREVIEW_PATHS = (
    OUTDIR / "guia-pt-PT-pagina-1.png",
    OUTDIR / "guia-pt-PT-pagina-2.png",
)
ENGLISH_GUIDE = OUTDIR / "gtavi-printing-guide.pdf"
MAIN_MAP = OUTDIR / "gtavi-day-all-points-36-a4.pdf"
PROTECTED_FILES = (ENGLISH_GUIDE, MAIN_MAP)

TITLE = "Guia de impressão e montagem do mapa GTA VI"
GROUP_LABELS_PT = {
    "Vehicle spawns": "Locais de aparecimento de veículos",
    "Exploration": "Exploração",
    "Vehicles": "Veículos",
    "Robberies": "Roubos",
    "Random Encounters": "Encontros aleatórios",
    "Collectible Cards": "Cartas colecionáveis",
    "Stunts": "Acrobacias",
    "Food & Drink": "Comida e bebida",
    "Points of Interest": "Pontos de interesse",
    "Sports": "Desportos",
    "Style": "Estilo",
    "WAiNK Locations": "Locais WAiNK",
    "Activities": "Atividades",
    "Easter Eggs": "Segredos (easter eggs)",
    "Locations": "Locais",
    "Racing": "Corridas",
    "Challenges": "Desafios",
    "Illegal Operations": "Operações ilegais",
    "Missions": "Missões",
    "Drop-Offs - Goods": "Entregas de mercadorias",
    "Drop-Offs - Vehicles": "Entregas de veículos",
}
ENGLISH_COPY_SENTINELS = (
    "GTAVI map printing and assembly guide",
    "Print portrait A4 at Actual Size / 100%",
    "Each sheet has 5 mm unprinted borders",
    "Adjacent sheets overlap by 10 mm",
    "Arrange A1-A6",
    "Shared band represents the 10 mm overlap",
    "Legend and map-data notes",
    "Point groups (one symbol per visual group)",
    "Coincident points are intentionally not displaced",
    "No individual point records are labeled",
    "All 96 region names are printed inline",
    "Wildlife distribution samples are separate",
    "Map and point data by Jean Ropke",
    "Guide 1/2",
    "Guide 2/2",
)


def load_exporter():
    if not EXPORTER_PATH.is_file():
        raise FileNotFoundError(EXPORTER_PATH)
    spec = spec_from_file_location("gtavi_print_export_source", EXPORTER_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot import {EXPORTER_PATH}")
    exporter = module_from_spec(spec)
    sys.modules[spec.name] = exporter
    spec.loader.exec_module(exporter)
    if Path(exporter.OUTPUT_DIR) != OUTDIR:
        raise AssertionError("Exporter and guide output directories differ")
    return exporter


def pt_integer(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"Expected a non-negative integer, got {value!r}")
    return f"{value:,}".replace(",", " ")


def pt_measure(value):
    text = f"{round(float(value), 1):.1f}".replace(".", ",")
    return text[:-2] if text.endswith(",0") else text


def validate_layout(exporter, layout):
    expected = {
        "a4_mm": [exporter.A4_W, exporter.A4_H],
        "margins_mm": exporter.MARGIN,
        "printable_mm": [exporter.PRINT_W, exporter.PRINT_H],
        "overlap_mm": exporter.OVERLAP,
        "pitch_mm": [exporter.PITCH_X, exporter.PITCH_Y],
        "grid": [exporter.COLS, exporter.ROWS],
        "board_mm": [exporter.BOARD_W, exporter.BOARD_H],
        "pdf_pages": exporter.COLS * exporter.ROWS,
    }
    for key, value in expected.items():
        if layout.get(key) != value:
            raise ValueError(f"Metadata layout mismatch for {key}: {layout.get(key)!r}")


def load_inputs(exporter):
    with METADATA_PATH.open(encoding="utf-8") as source:
        metadata = json.load(source)

    counts = metadata["counts"]
    layout = metadata["layout"]
    raster = metadata["raster"]
    validate_layout(exporter, layout)

    group_rows = counts["group_counts"]
    if not isinstance(group_rows, list) or len(group_rows) != counts["visual_group_count"]:
        raise ValueError("Metadata group list does not match its visual group count")
    clean_rows = []
    for row in group_rows:
        group, label, count = row.get("group"), row.get("label"), row.get("count")
        if not isinstance(group, str) or not isinstance(label, str):
            raise ValueError(f"Invalid metadata group row: {row!r}")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"Invalid count for group {group!r}: {count!r}")
        clean_rows.append({"group": group, "label": label, "count": count})

    source_labels = {row["label"] for row in clean_rows}
    if len(clean_rows) != 21 or source_labels != set(GROUP_LABELS_PT):
        raise ValueError("Portuguese translations must cover all 21 metadata labels exactly")
    if sum(row["count"] for row in clean_rows) != counts["point_records"]:
        raise ValueError("Visual group counts do not add up to all point records")

    raster_file = raster.get("file")
    if not isinstance(raster_file, str) or not raster_file:
        raise ValueError("Print metadata does not identify a cached map raster")
    raster_path = OUTDIR / Path(raster_file).name
    if raster_path.name != RASTER_PATH.name:
        raise ValueError(f"Expected cached raster {RASTER_PATH.name}, got {raster_file!r}")
    if tuple(raster.get("native_pixels", ())) != tuple(exporter.NATIVE_SIZE):
        raise ValueError("Cached raster dimensions do not match print metadata")
    ocean = raster.get("ocean_rgb")
    if (not isinstance(ocean, list) or len(ocean) != 3
            or any(isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255
                   for value in ocean)):
        raise ValueError("Invalid ocean RGB value in print metadata")
    with Image.open(raster_path) as source_image:
        if source_image.format != "JPEG" or source_image.size != tuple(raster["native_pixels"]):
            raise ValueError(f"Unexpected cached map raster: {source_image.format} {source_image.size}")
        native = source_image.convert("RGB")

    point_stream = chain.from_iterable(
        repeat(SimpleNamespace(visual_group=row["group"]), row["count"])
        for row in clean_rows
    )
    styles = exporter.group_styles(point_stream)
    expected_order = [(row["group"], row["count"]) for row in clean_rows]
    if styles[3] != expected_order:
        raise ValueError("Metadata legend order differs from the exporter's style order")
    return metadata, clean_rows, native, tuple(ocean), styles


def draw_fitted_line(c, exporter, text, x_mm, y_mm, width_mm, font, size, min_size,
                     unicode_font, color="#28434c", align="left"):
    exporter.ensure_font_text(text, unicode_font)
    max_width = exporter.mm(width_mm)
    font_size = size
    while exporter.pdfmetrics.stringWidth(text, font, font_size) > max_width and font_size > min_size:
        font_size = max(min_size, round(font_size - 0.2, 2))
    if exporter.pdfmetrics.stringWidth(text, font, font_size) > max_width:
        raise ValueError(f"Guide line does not fit: {text}")
    c.setFillColor(exporter.HexColor(color))
    c.setFont(font, font_size)
    y = exporter.mm(y_mm)
    if align == "right":
        c.drawRightString(exporter.mm(x_mm + width_mm), y, text)
    else:
        c.drawString(exporter.mm(x_mm), y, text)
    return font_size


def draw_calibration_line(c, exporter, regular, unicode_font):
    x, y = exporter.mm(10), exporter.mm(230)
    c.saveState()
    c.setStrokeColor(exporter.HexColor("#17313b"))
    c.setLineWidth(0.65)
    c.line(x, y, x + exporter.mm(100), y)
    c.line(x, y - exporter.mm(1.5), x, y + exporter.mm(1.5))
    c.line(x + exporter.mm(100), y - exporter.mm(1.5), x + exporter.mm(100), y + exporter.mm(1.5))
    draw_fitted_line(c, exporter, "Teste de impressão: 100 mm (não é uma escala geográfica)",
                     10, 232, 112, regular, 6.8, 6.2, unicode_font)
    c.restoreState()


def draw_overlap_diagram(c, exporter, regular, unicode_font):
    x, y = exporter.mm(151), exporter.mm(254)
    width, height, overlap = exporter.mm(26), exporter.mm(8), exporter.mm(1.3)
    c.saveState()
    c.setFillColor(exporter.HexColor("#e7eef0"))
    c.rect(x, y, width, height, stroke=0, fill=1)
    c.rect(x + width - overlap, y, width, height, stroke=0, fill=1)
    c.setFillColor(exporter.HexColor("#f6c85f"))
    c.rect(x + width - overlap, y, overlap, height, stroke=0, fill=1)
    c.setStrokeColor(exporter.HexColor("#587078"))
    c.setLineWidth(0.5)
    c.rect(x, y, width, height, stroke=1, fill=0)
    c.rect(x + width - overlap, y, width, height, stroke=1, fill=0)
    c.restoreState()
    draw_fitted_line(c, exporter, "Faixa partilhada: sobreposição de 10 mm",
                     151, 251.2, 54, regular, 6.1, 5.6, unicode_font)


def draw_footer(c, exporter, page, regular, unicode_font):
    c.saveState()
    draw_fitted_line(
        c, exporter,
        "Dados do mapa: Jean Ropke | jeanropke.github.io/GTAVIMap/ | Imagens do mapa: Rockstar Games",
        exporter.MARGIN, 2, 178, regular, 5, 4.8, unicode_font,
    )
    draw_fitted_line(c, exporter, f"Guia {page}/2", 183, 2, 22, "Helvetica", 5, 5,
                     unicode_font, align="right")
    c.restoreState()
    exporter.draw_trim_marks(c)


def create_pt_guide(exporter, path, metadata, group_rows, native, ocean, styles, fonts):
    regular, bold, unicode_font = fonts
    layout = metadata["layout"]
    counts = metadata["counts"]
    columns, rows = layout["grid"]
    board_width, board_height = layout["board_mm"]
    margin = pt_measure(layout["margins_mm"])
    print_width, print_height = (pt_measure(value) for value in layout["printable_mm"])
    overlap = pt_measure(layout["overlap_mm"])
    pitch_x, pitch_y = (pt_measure(value) for value in layout["pitch_mm"])
    board_width_cm = pt_measure(board_width / 10)
    board_height_cm = pt_measure(board_height / 10)

    doc = canvas.Canvas(str(path), pagesize=exporter.PAGE_SIZE, pageCompression=1)
    doc.setTitle(TITLE)
    doc.setSubject("Instruções em português europeu para imprimir e montar o mapa.")
    doc.setAuthor("Guia de montagem")

    doc.setFillColor(exporter.HexColor("#17313b"))
    draw_fitted_line(doc, exporter, TITLE, 10, 286, 190, bold, 17, 14, unicode_font,
                     color="#17313b")
    subtitle = (f"{layout['pdf_pages']} folhas A4 ao alto | Grelha {columns} × {rows} | "
                f"Mapa montado: {board_width_cm} × {board_height_cm} cm")
    draw_fitted_line(doc, exporter, subtitle, 10, 278, 190, regular, 8.1, 7.5, unicode_font)

    print_instruction = (
        "Imprima em A4 ao alto, em Tamanho real / 100%. Desative Ajustar, Reduzir e qualquer "
        "outra escala. Imprima uma página do PDF por folha. Antes de imprimir o mapa completo, "
        "confirme com uma régua que a linha de teste mede 100 mm."
    )
    geometry = (
        f"Cada folha tem margens de {margin} mm e uma área de mapa de {print_width} × "
        f"{print_height} mm. As folhas vizinhas sobrepõem-se {overlap} mm, com um avanço de "
        f"{pitch_x} mm na horizontal e {pitch_y} mm na vertical."
    )
    row_labels = [chr(ord("A") + index) for index in range(rows)]
    assembly = (
        f"Disponha as folhas de {row_labels[0]}1 a {row_labels[0]}{columns} na primeira fila, "
        f"de {row_labels[1]}1 a {row_labels[1]}{columns} na segunda, e assim sucessivamente "
        f"até {row_labels[-1]}1 a {row_labels[-1]}{columns}. Em cada união, recorte a margem "
        "e a faixa de sobreposição de uma das folhas e deixe a faixa da outra intacta. Alinhe "
        "as estradas e os restantes detalhes iguais antes de colar."
    )
    finished_size = (
        f"As dimensões de {board_width_cm} × {board_height_cm} cm referem-se ao mapa depois de "
        "recortado e montado, não ao conjunto das folhas por recortar."
    )
    left_bottom = exporter.draw_wrapped(doc, print_instruction, 10, 269, 92, regular, 7.4, 9.2)
    left_bottom = exporter.draw_wrapped(doc, geometry, 10, left_bottom - 1.2, 92, regular, 7.4, 9.2)
    right_bottom = exporter.draw_wrapped(doc, assembly, 108, 269, 92, regular, 7.4, 9.2)
    right_bottom = exporter.draw_wrapped(doc, finished_size, 108, right_bottom - 1.2,
                                         92, regular, 7.4, 9.2)
    if min(left_bottom, right_bottom) < 236:
        raise ValueError("Portuguese instructions extend into the test-line area")

    draw_calibration_line(doc, exporter, regular, unicode_font)
    overview_heading = "Plano de montagem: as referências das folhas correspondem à ordem das páginas no PDF."
    draw_fitted_line(doc, exporter, overview_heading, 10, 225, 190, regular, 7, 6.6, unicode_font)
    overview_width = 145.0
    exporter.draw_overview_board(doc, native, ocean, (exporter.A4_W - overview_width) / 2,
                                 7, overview_width)
    draw_footer(doc, exporter, 1, regular, unicode_font)
    doc.showPage()

    doc.setFillColor(exporter.HexColor("#17313b"))
    draw_fitted_line(doc, exporter, "Legenda e notas sobre os dados do mapa",
                     10, 285, 190, bold, 16, 14, unicode_font, color="#17313b")
    summary = (
        f"{pt_integer(counts['point_records'])} pontos | "
        f"{pt_integer(counts['unique_category_keys'])} categorias | "
        f"{pt_integer(counts['visual_group_count'])} grupos visuais | "
        f"{pt_integer(counts['region_labels'])} nomes de regiões"
    )
    draw_fitted_line(doc, exporter, summary, 10, 276, 190, regular, 8, 7.5, unicode_font)
    draw_overlap_diagram(doc, exporter, regular, unicode_font)
    draw_fitted_line(doc, exporter, "Grupos de pontos (um símbolo por grupo)",
                     10, 260, 135, bold, 8.2, 7.8, unicode_font, color="#17313b")

    _, colors, shapes, ordered = styles
    row_step = 8.7
    for index, (group, count) in enumerate(ordered):
        column, row = divmod(index, 11)
        x_mm = 10 + column * 98
        y_mm = 248 - row * row_step
        exporter.draw_legend_symbol(doc, group, exporter.mm(x_mm + 2.2),
                                    exporter.mm(y_mm + 1.15), colors, shapes)
        label = next(item["label"] for item in group_rows if item["group"] == group)
        text = f"{GROUP_LABELS_PT[label]} ({pt_integer(count)})"
        bottom = exporter.draw_wrapped(doc, text, x_mm + 6.2, y_mm, 86, regular,
                                       9, 10.8, color="#17313b")
        if bottom < y_mm - row_step + 0.3:
            raise ValueError(f"Portuguese legend entry needs more than two lines: {text}")

    point_count = pt_integer(counts["point_records"])
    category_count = pt_integer(counts["unique_category_keys"])
    group_count = pt_integer(counts["visual_group_count"])
    region_count = pt_integer(counts["region_labels"])
    notes = (
        f"Inclui todos os {point_count} registos, incluindo pontos normalmente ocultos e pontos "
        f"que podem revelar conteúdo do jogo (spoilers). As {category_count} categorias estão "
        f"agrupadas em {group_count} grupos visuais; os símbolos não distinguem cada categoria "
        "individualmente.",
        "Os pontos com as mesmas coordenadas não foram deslocados e podem sobrepor-se nesta "
        "escala. Os pontos individuais não têm nomes escritos no mapa.",
        f"Os {region_count} nomes de regiões estão assinalados no mapa. As amostras de "
        "distribuição de animais selvagens não estão incluídas.",
        "Dados do mapa e dos pontos: Jean Ropke | jeanropke.github.io/GTAVIMap/ | Imagens do "
        "mapa: Rockstar Games.",
    )
    y_mm = 145.0
    for note in notes:
        y_mm = exporter.draw_wrapped(doc, note, 10, y_mm, 190, regular, 8, 10.4) - 2
    if y_mm < 25:
        raise ValueError("Portuguese data notes extend into the footer")

    draw_footer(doc, exporter, 2, regular, unicode_font)
    doc.showPage()
    doc.save()


def verify_output(exporter, group_rows, counts):
    reader = exporter.verify_pdf(PDF_PATH, 2)
    text = unicodedata.normalize("NFC", " ".join(
        (page.extract_text() or "") for page in reader.pages
    ))
    required = (
        TITLE,
        "impressão",
        "sobreposição",
        "Exploração",
        "Desportos",
        "100 mm",
        f"{pt_integer(counts['region_labels'])} nomes de regiões",
        "Guia 1/2",
        "Guia 2/2",
    )
    for phrase in required:
        if phrase not in text:
            raise AssertionError(f"Missing Portuguese guide text: {phrase}")
    for row in group_rows:
        entry = f"{GROUP_LABELS_PT[row['label']]} ({pt_integer(row['count'])})"
        if unicodedata.normalize("NFC", entry) not in text:
            raise AssertionError(f"Missing translated legend entry: {entry}")
    if any(phrase in text for phrase in ENGLISH_COPY_SENTINELS):
        raise AssertionError("An English guide sentence remains in the Portuguese PDF")
    if reader.metadata.title != TITLE or reader.metadata.author != "Guia de montagem":
        raise AssertionError("Portuguese PDF metadata is incomplete or misattributed")


def render_previews():
    matrix = fitz.Matrix(120 / 72, 120 / 72)
    dimensions = {}
    with fitz.open(PDF_PATH) as document:
        if len(document) != 2:
            raise AssertionError(f"Expected 2 guide pages, got {len(document)}")
        for index, path in enumerate(PREVIEW_PATHS):
            page = document[index]
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            expected = (page.rect * matrix).irect
            if (pixmap.width, pixmap.height) != (expected.width, expected.height):
                raise AssertionError(f"Unexpected 120 DPI preview dimensions for {path.name}")
            pixmap.save(str(path))
            dimensions[path.name] = [pixmap.width, pixmap.height]
    return dimensions


def file_snapshot(paths):
    snapshot = {}
    for path in paths:
        stat = path.stat()
        snapshot[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


def assert_originals_unchanged(before):
    after = file_snapshot(PROTECTED_FILES)
    if after != before:
        raise AssertionError("The original English guide or 36-page map changed")
    return {
        path.name: {
            "size": before[str(path)][0],
            "mtime_ns": before[str(path)][1],
            "unchanged": True,
        }
        for path in PROTECTED_FILES
    }


def main():
    if not OUTDIR.is_dir():
        raise FileNotFoundError(OUTDIR)
    originals_before = file_snapshot(PROTECTED_FILES)
    exporter = load_exporter()
    metadata, group_rows, native, ocean, styles = load_inputs(exporter)
    fonts = exporter.register_fonts()
    create_pt_guide(exporter, PDF_PATH, metadata, group_rows, native, ocean, styles, fonts)
    verify_output(exporter, group_rows, metadata["counts"])
    previews = render_previews()
    unchanged = assert_originals_unchanged(originals_before)
    print(json.dumps({
        "pdf": str(PDF_PATH),
        "pages": 2,
        "previews": {str(path): previews[path.name] for path in PREVIEW_PATHS},
        "unchanged_originals": unchanged,
    }, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()

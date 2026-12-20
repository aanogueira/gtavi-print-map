#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow", "pmtiles", "reportlab", "pypdf", "pymupdf"]
# ///
"""Create a warm, recipient-facing Portuguese assembly guide from cached assets."""

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import sys
import unicodedata

import fitz
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
OUTDIR = ROOT / "outputs" / "print"
GUIDE_HELPER_PATH = Path(__file__).with_name("gtavi-guide-pt.py")
PDF_PATH = OUTDIR / "guia-de-montagem-pt-PT.pdf"
PREVIEW_DIR = OUTDIR
PREVIEW_PATHS = (
    PREVIEW_DIR / "guia-presente-pt-PT-pagina-1.png",
    PREVIEW_DIR / "guia-presente-pt-PT-pagina-2.png",
)
MAIN_MAP = OUTDIR / "gtavi-day-all-points-36-a4.pdf"
ENGLISH_GUIDE = OUTDIR / "gtavi-printing-guide.pdf"
PT_TECHNICAL_GUIDE = OUTDIR / "gtavi-printing-guide-pt-PT.pdf"
PROTECTED_FILES = (MAIN_MAP, ENGLISH_GUIDE, PT_TECHNICAL_GUIDE)

PDF_TITLE = "Uma aventura para montar"
PDF_AUTHOR = "Guia de montagem"
TITLE = "Uma aventura para montar"
SUBTITLE = "GTA VI · Guia de montagem"
INTRO = "36 peças, um mapa para descobrir. Junta as folhas e constrói o teu mapa de Leonida."
SPECS = "36 folhas · 6 × 6 · Cerca de 115 × 167 cm depois de montado"
PAGE2_TITLE = "Descobre o que está no mapa"
PAGE2_INTRO = (
    "As cores e os símbolos indicam diferentes tipos de locais e atividades. "
    "Usa esta legenda para explorar o mapa."
)
OVERVIEW_CAPTION = "Segue este esquema: as letras indicam as filas e os números, as colunas."
EXPLORATION_TIP = (
    "Guia-te pelos nomes das regiões. Nas zonas mais movimentadas, vários símbolos podem ficar "
    "sobrepostos. Alguns pontos podem revelar surpresas do jogo."
)
ASSEMBLY_TIP = (
    "Antes de colares cada fila, confirma que as estradas e a costa continuam alinhadas. "
    "Coloca a fita adesiva pelo verso para manter o mapa plano."
)
EXPLORATION_NUDGE = "Começa pelo sítio que mais te desperta curiosidade."

STEP_COPY = (
    (
        "1. Guarda as referências",
        "Antes de recortares, copia a lápis para o verso a referência de cada folha (A1, A2, etc.).",
    ),
    (
        "2. Organiza as folhas",
        "Coloca A1 a A6 na primeira fila, B1 a B6 na segunda, e assim sucessivamente até F1 a F6. "
        "Confirma a ordem antes de colar.",
    ),
    (
        "3. Recorta e alinha",
        "Recorta apenas as margens brancas, sem cortar a imagem. Sobrepõe 1 cm das imagens "
        "de folhas vizinhas e faz coincidir as estradas e a costa.",
    ),
    (
        "4. Une as peças",
        "Monta primeiro cada fila e depois junta as filas. Prende as uniões com fita adesiva "
        "pelo verso ou usa uma base de cartolina.",
    ),
)

INK = "#17313b"
BODY = "#28434c"
TEAL = "#258b83"
MUTED = "#546b72"
SAFE_MM = 10.0
FOOTER_Y_MM = 11.8


def import_from_path(module_name, path):
    if not path.is_file():
        raise FileNotFoundError(path)
    spec = spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot import {path}")
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_helpers():
    guide = import_from_path("gtavi_existing_pt_guide", GUIDE_HELPER_PATH)
    exporter = guide.load_exporter()
    if Path(exporter.OUTPUT_DIR) != OUTDIR:
        raise AssertionError("The existing helper and gift guide output directories differ")
    return guide, exporter


def file_snapshot(paths):
    snapshot = {}
    for path in paths:
        stat = path.stat()
        snapshot[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


def assert_originals_unchanged(before):
    after = file_snapshot(PROTECTED_FILES)
    if after != before:
        raise AssertionError("An existing map or technical guide changed")
    return {
        path.name: {
            "size_bytes": before[str(path)][0],
            "mtime_ns": before[str(path)][1],
            "unchanged": True,
        }
        for path in PROTECTED_FILES
    }


def record_bounds(bounds, page_number, name, box):
    left, bottom, right, top = box
    bounds.append({
        "page": page_number,
        "name": name,
        "left": left,
        "bottom": bottom,
        "right": right,
        "top": top,
    })


def text_box(exporter, text, x_mm, baseline_mm, font, size, align="left"):
    width_mm = exporter.pdfmetrics.stringWidth(text, font, size) / exporter.PT_PER_MM
    if align == "right":
        left = x_mm - width_mm
    elif align == "center":
        left = x_mm - width_mm / 2
    else:
        left = x_mm
    ascent, descent = exporter.pdfmetrics.getAscentDescent(font, size)
    return (
        left,
        baseline_mm + descent / exporter.PT_PER_MM,
        left + width_mm,
        baseline_mm + ascent / exporter.PT_PER_MM,
    )


def draw_text(doc, exporter, bounds, page_number, name, text, x_mm, baseline_mm,
              font, size, color=BODY, align="left", unicode_font=True):
    exporter.ensure_font_text(text, unicode_font)
    doc.saveState()
    doc.setFillColor(HexColor(color))
    doc.setFont(font, size)
    x, y = exporter.mm(x_mm), exporter.mm(baseline_mm)
    if align == "right":
        doc.drawRightString(x, y, text)
    elif align == "center":
        doc.drawCentredString(x, y, text)
    else:
        doc.drawString(x, y, text)
    doc.restoreState()
    box = text_box(exporter, text, x_mm, baseline_mm, font, size, align)
    record_bounds(bounds, page_number, name, box)
    return box


def wrap_text(exporter, text, font, size, width_mm, unicode_font):
    exporter.ensure_font_text(text, unicode_font)
    max_width = exporter.mm(width_mm)
    lines = []
    line = ""
    for word in text.split():
        candidate = word if not line else f"{line} {word}"
        if exporter.pdfmetrics.stringWidth(candidate, font, size) > max_width:
            if not line:
                raise ValueError(f"Word does not fit in guide column: {word}")
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    if not lines:
        raise ValueError("Guide text cannot be empty")
    return lines


def draw_wrapped(doc, exporter, bounds, page_number, name, text, x_mm, baseline_mm,
                 width_mm, font, size, leading_pt, color=BODY, unicode_font=True):
    lines = wrap_text(exporter, text, font, size, width_mm, unicode_font)
    bottom = float("inf")
    for index, line in enumerate(lines):
        line_y = baseline_mm - index * leading_pt / exporter.PT_PER_MM
        box = draw_text(
            doc, exporter, bounds, page_number, f"{name} line {index + 1}", line,
            x_mm, line_y, font, size, color, unicode_font=unicode_font,
        )
        bottom = min(bottom, box[1])
    return lines, bottom


def draw_rect(doc, exporter, bounds, page_number, name, x_mm, y_mm,
              width_mm, height_mm, color):
    doc.saveState()
    doc.setFillColor(HexColor(color))
    doc.rect(exporter.mm(x_mm), exporter.mm(y_mm), exporter.mm(width_mm),
             exporter.mm(height_mm), stroke=0, fill=1)
    doc.restoreState()
    record_bounds(bounds, page_number, name,
                  (x_mm, y_mm, x_mm + width_mm, y_mm + height_mm))


def assert_safe_bounds(bounds, exporter, page_number):
    for item in bounds:
        if item["page"] != page_number:
            continue
        if (item["left"] < SAFE_MM - 0.05
                or item["right"] > exporter.A4_W - SAFE_MM + 0.05
                or item["bottom"] < SAFE_MM - 0.05
                or item["top"] > exporter.A4_H - SAFE_MM + 0.05):
            raise ValueError(
                f"Page {page_number} content falls outside the safe area: "
                f"{item['name']} {item['left']:.2f},{item['bottom']:.2f},"
                f"{item['right']:.2f},{item['top']:.2f} mm"
            )


def draw_steps(doc, exporter, bounds, fonts):
    regular, bold, unicode_font = fonts
    heading_size, body_size = 10.6, 9.6
    heading_ascent, _ = exporter.pdfmetrics.getAscentDescent(bold, heading_size)
    heading_ascent_mm = heading_ascent / exporter.PT_PER_MM
    heading_y = 248.0
    body_bottom = float("inf")

    for index, (heading, body) in enumerate(STEP_COPY):
        heading_box = draw_text(
            doc, exporter, bounds, 1, f"step {index + 1} heading", heading,
            SAFE_MM, heading_y, bold, heading_size, TEAL, unicode_font=unicode_font,
        )
        body_y = heading_y - 4.5
        _, current_bottom = draw_wrapped(
            doc, exporter, bounds, 1, f"step {index + 1} body", body,
            SAFE_MM, body_y, 190.0, regular, body_size, 11.5,
            color=BODY, unicode_font=unicode_font,
        )
        body_top = body_y + exporter.pdfmetrics.getAscentDescent(regular, body_size)[0] / exporter.PT_PER_MM
        if body_top > heading_box[1] - 0.25:
            raise ValueError(f"Step heading and body are too close: {heading}")
        body_bottom = min(body_bottom, current_bottom)
        if index < len(STEP_COPY) - 1:
            heading_y = current_bottom - 1.5 - heading_ascent_mm

    return body_bottom


def draw_overview_ids(doc, exporter, bounds, x_mm, y_mm, width_mm, fonts):
    _, _, unicode_font = fonts
    scale = width_mm / exporter.BOARD_W
    board_top = y_mm + exporter.BOARD_H * scale
    tag_width, tag_height = 8.2, 4.0
    ascent, descent = exporter.pdfmetrics.getAscentDescent("Helvetica-Bold", 6.2)
    baseline_offset = (ascent + descent) / (2 * exporter.PT_PER_MM)
    identifiers = 0

    for row in range(exporter.ROWS):
        for column in range(exporter.COLS):
            left = x_mm + column * exporter.PITCH_X * scale
            top = board_top - row * exporter.PITCH_Y * scale
            tag_x = left + 0.8
            tag_y = top - tag_height - 0.8
            draw_rect(doc, exporter, bounds, 1, f"sheet ID tag {row}-{column}",
                      tag_x, tag_y, tag_width, tag_height, "#ffffff")
            identifier = f"{chr(65 + row)}{column + 1}"
            baseline = tag_y + tag_height / 2 - baseline_offset
            draw_text(
                doc, exporter, bounds, 1, f"sheet ID {identifier}", identifier,
                tag_x + tag_width / 2, baseline, "Helvetica-Bold", 6.2,
                INK, align="center", unicode_font=unicode_font,
            )
            identifiers += 1

    if identifiers != 36:
        raise AssertionError(f"Expected 36 sheet IDs, drew {identifiers}")


def draw_footer(doc, exporter, bounds, fonts, page_number, label):
    regular, bold, unicode_font = fonts
    credit = (
        "Mapa e pontos: Jean Ropke · jeanropke.github.io/GTAVIMap/ · "
        "Imagens: Rockstar Games"
    )
    credit_box = draw_text(
        doc, exporter, bounds, page_number, "source credit", credit,
        SAFE_MM, FOOTER_Y_MM, regular, 6.5, MUTED, unicode_font=unicode_font,
    )
    page_box = draw_text(
        doc, exporter, bounds, page_number, "page label", label,
        exporter.A4_W - SAFE_MM, FOOTER_Y_MM, bold, 7.0, INK,
        align="right", unicode_font=unicode_font,
    )
    if credit_box[2] > page_box[0] - 4.0:
        raise ValueError("The source credit collides with the page label")


def draw_page_one(doc, exporter, metadata, native, ocean, fonts, bounds):
    regular, bold, unicode_font = fonts
    draw_text(doc, exporter, bounds, 1, "title", TITLE, SAFE_MM, 279.5,
              bold, 20.0, INK, unicode_font=unicode_font)
    draw_text(doc, exporter, bounds, 1, "subtitle", SUBTITLE, SAFE_MM, 269.7,
              regular, 10.6, BODY, unicode_font=unicode_font)
    draw_text(doc, exporter, bounds, 1, "intro", INTRO, SAFE_MM, 261.4,
              regular, 10.2, BODY, unicode_font=unicode_font)
    draw_text(doc, exporter, bounds, 1, "map size", SPECS, SAFE_MM, 252.8,
              bold, 9.5, TEAL, unicode_font=unicode_font)

    steps_bottom = draw_steps(doc, exporter, bounds, fonts)
    caption_y = steps_bottom - 6.2
    caption_lines, caption_bottom = draw_wrapped(
        doc, exporter, bounds, 1, "overview caption", OVERVIEW_CAPTION,
        SAFE_MM, caption_y, 190.0, regular, 9.4, 11.5,
        color=BODY, unicode_font=unicode_font,
    )
    if len(caption_lines) != 1:
        raise ValueError("The overview caption should fit on one line")

    overview_top = caption_bottom - 5.5
    board_width, board_height = metadata["layout"]["board_mm"]
    aspect = board_height / board_width
    overview_width = min(125.0, (overview_top - 18.0) / aspect)
    if overview_width < 112.0:
        raise ValueError(f"The assembly overview became too small: {overview_width:.1f} mm")
    overview_height = overview_width * aspect
    overview_x = (exporter.A4_W - overview_width) / 2
    overview_y = overview_top - overview_height
    if overview_y < 18.0:
        raise ValueError("The assembly overview is too close to the footer")

    exporter.draw_overview_board(doc, native, ocean, overview_x, overview_y, overview_width)
    record_bounds(bounds, 1, "assembly overview",
                  (overview_x, overview_y, overview_x + overview_width, overview_top))
    draw_overview_ids(doc, exporter, bounds, overview_x, overview_y, overview_width, fonts)
    draw_footer(doc, exporter, bounds, fonts, 1, "Montagem 1/2")
    assert_safe_bounds(bounds, exporter, 1)
    return overview_width


def draw_legend(doc, guide, exporter, group_rows, styles, fonts, bounds):
    regular, _, unicode_font = fonts
    _, colors, shapes, ordered = styles
    if len(ordered) != 21:
        raise ValueError(f"Expected 21 visual legend groups, found {len(ordered)}")
    rows_by_group = {row["group"]: row for row in group_rows}
    if len(rows_by_group) != 21:
        raise ValueError("Metadata legend groups are not unique")

    row_step = 9.1
    first_y = 252.5
    lowest = float("inf")
    translations = guide.GROUP_LABELS_PT

    for index, (group, count) in enumerate(ordered):
        column, row_index = divmod(index, 11)
        x_mm = 10.0 + column * 98.0
        y_mm = first_y - row_index * row_step
        source_row = rows_by_group[group]
        label = translations[source_row["label"]]
        entry = f"{label} ({guide.pt_integer(count)})"
        symbol_x, symbol_y = x_mm + 2.2, y_mm + 1.15
        exporter.draw_legend_symbol(
            doc, group, exporter.mm(symbol_x), exporter.mm(symbol_y), colors, shapes,
        )
        radius = 0.95 if group == exporter.VEHICLE else 1.15
        record_bounds(
            bounds, 2, f"legend symbol {group}",
            (symbol_x - radius - 0.1, symbol_y - radius - 0.1,
             symbol_x + radius + 0.1, symbol_y + radius + 0.1),
        )
        lines, bottom = draw_wrapped(
            doc, exporter, bounds, 2, f"legend entry {group}", entry,
            x_mm + 6.2, y_mm, 85.0, regular, 9.5, 11.4,
            color=INK, unicode_font=unicode_font,
        )
        if len(lines) > 2:
            raise ValueError(f"Portuguese legend entry needs more than two lines: {entry}")
        if bottom < y_mm - row_step + 0.55:
            raise ValueError(f"Portuguese legend entry collides with the next row: {entry}")
        lowest = min(lowest, bottom)

    return lowest


def draw_callouts(doc, exporter, fonts, bounds, legend_bottom):
    regular, bold, unicode_font = fonts
    heading_size, body_size = 11.0, 10.0
    heading_ascent, _ = exporter.pdfmetrics.getAscentDescent(bold, heading_size)
    heading_ascent_mm = heading_ascent / exporter.PT_PER_MM

    exploration_heading_y = legend_bottom - 23.0
    exploration_heading_box = draw_text(
        doc, exporter, bounds, 2, "exploration tip heading", "Para explorares melhor",
        14.0, exploration_heading_y, bold, heading_size, TEAL,
        unicode_font=unicode_font,
    )
    exploration_body_y = exploration_heading_y - 7.2
    exploration_lines, exploration_bottom = draw_wrapped(
        doc, exporter, bounds, 2, "exploration tip", EXPLORATION_TIP,
        14.0, exploration_body_y, 186.0, regular, body_size, 13.0,
        color=BODY, unicode_font=unicode_font,
    )

    assembly_heading_y = exploration_bottom - 8.0 - heading_ascent_mm
    assembly_heading_box = draw_text(
        doc, exporter, bounds, 2, "assembly tip heading", "Dica de montagem",
        14.0, assembly_heading_y, bold, heading_size, INK,
        unicode_font=unicode_font,
    )
    assembly_body_y = assembly_heading_y - 7.2
    assembly_lines, assembly_bottom = draw_wrapped(
        doc, exporter, bounds, 2, "assembly tip", ASSEMBLY_TIP,
        14.0, assembly_body_y, 186.0, regular, body_size, 13.0,
        color=BODY, unicode_font=unicode_font,
    )

    nudge_y = assembly_bottom - 8.0
    nudge_box = draw_text(
        doc, exporter, bounds, 2, "exploration nudge", EXPLORATION_NUDGE,
        14.0, nudge_y, regular, 9.8, TEAL, unicode_font=unicode_font,
    )
    if exploration_lines and assembly_lines:
        callout_top = max(exploration_heading_box[3], assembly_heading_box[3])
        callout_bottom = nudge_box[1]
        if callout_top >= legend_bottom - 4.0:
            raise ValueError("The page-two tips collide with the legend")
        draw_rect(doc, exporter, bounds, 2, "teal tip accent", 10.0,
                  callout_bottom - 1.5, 1.2, callout_top - callout_bottom + 3.0, TEAL)


def draw_page_two(doc, guide, exporter, group_rows, styles, fonts, bounds):
    regular, bold, unicode_font = fonts
    draw_text(doc, exporter, bounds, 2, "title", PAGE2_TITLE, SAFE_MM, 279.5,
              bold, 19.5, INK, unicode_font=unicode_font)
    intro_lines, intro_bottom = draw_wrapped(
        doc, exporter, bounds, 2, "intro", PAGE2_INTRO,
        SAFE_MM, 269.7, 190.0, regular, 10.2, 12.6,
        color=BODY, unicode_font=unicode_font,
    )
    if len(intro_lines) > 2:
        raise ValueError("The page-two introduction needs more than two lines")
    draw_rect(doc, exporter, bounds, 2, "header accent", SAFE_MM,
              intro_bottom - 6.0, 9.0, 0.7, TEAL)

    legend_bottom = draw_legend(doc, guide, exporter, group_rows, styles, fonts, bounds)
    if legend_bottom >= intro_bottom - 8.0:
        raise ValueError("The legend is too close to the introduction")
    draw_callouts(doc, exporter, fonts, bounds, legend_bottom)
    draw_footer(doc, exporter, bounds, fonts, 2, "Legenda 2/2")
    assert_safe_bounds(bounds, exporter, 2)


def create_pdf(guide, exporter, metadata, group_rows, native, ocean, styles, fonts):
    bounds = []
    doc = canvas.Canvas(str(PDF_PATH), pagesize=exporter.PAGE_SIZE, pageCompression=1)
    doc.setTitle(PDF_TITLE)
    doc.setSubject("Guia de montagem das 36 folhas do mapa.")
    doc.setAuthor(PDF_AUTHOR)

    overview_width = draw_page_one(
        doc, exporter, metadata, native, ocean, fonts, bounds,
    )
    doc.showPage()
    draw_page_two(doc, guide, exporter, group_rows, styles, fonts, bounds)
    doc.showPage()
    doc.save()
    return bounds, overview_width


def normalized_text(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def verify_output(exporter, guide, group_rows, styles):
    reader = exporter.verify_pdf(PDF_PATH, 2)
    if reader.metadata.title != PDF_TITLE or reader.metadata.author != PDF_AUTHOR:
        raise AssertionError("Gift guide PDF metadata is incomplete")
    page_texts = [normalized_text(page.extract_text() or "") for page in reader.pages]
    page_one, page_two = page_texts

    required_page_one = (
        TITLE, SUBTITLE, INTRO, SPECS,
        OVERVIEW_CAPTION, "Mapa e pontos: Jean Ropke", "Montagem 1/2",
    ) + tuple(text for pair in STEP_COPY for text in pair)
    for phrase in required_page_one:
        if normalized_text(phrase) not in page_one:
            raise AssertionError(f"Missing assembly-guide text: {phrase}")

    for row in range(6):
        for column in range(1, 7):
            identifier = f"{chr(65 + row)}{column}"
            if identifier not in page_one:
                raise AssertionError(f"Missing overview sheet ID: {identifier}")

    required_page_two = (
        PAGE2_TITLE, PAGE2_INTRO, "Para explorares melhor", EXPLORATION_TIP,
        "Dica de montagem", ASSEMBLY_TIP, EXPLORATION_NUDGE,
        "Legenda 2/2", "Mapa e pontos: Jean Ropke",
    )
    for phrase in required_page_two:
        if normalized_text(phrase) not in page_two:
            raise AssertionError(f"Missing legend-page text: {phrase}")

    rows_by_group = {row["group"]: row for row in group_rows}
    for group, count in styles[3]:
        row = rows_by_group[group]
        label = guide.GROUP_LABELS_PT[row["label"]]
        entry = f"{label} ({guide.pt_integer(count)})"
        if normalized_text(entry) not in page_two:
            raise AssertionError(f"Missing translated legend entry: {entry}")

    combined = " ".join(page_texts)
    direct_address_phrases = (
        "Guarda as referências",
        "Organiza as folhas",
        "Recorta e alinha",
        "Une as peças",
        "Recorta apenas as margens brancas",
        "Sobrepõe 1 cm",
    )
    for phrase in direct_address_phrases:
        if normalized_text(phrase).casefold() not in combined.casefold():
            raise AssertionError(f"Missing direct-address wording in gift guide: {phrase}")

    first_person_words = (
        "minha", "meu", "construo", "Guardo", "copio", "Organizo", "Coloco",
        "Confirmo", "Recorto", "Sobreponho", "faço", "Uno", "Monto", "junto",
        "Prendo", "uso", "Oriento-me", "Uso", "Consulto", "Guio-me", "posso",
        "Começo",
    )
    for word in first_person_words:
        if re.search(rf"\b{re.escape(word)}\b", combined, re.IGNORECASE):
            raise AssertionError(f"Unexpected first-person wording in gift guide: {word}")

    formal_address_words = (
        "você", "guarde", "copie", "organize", "coloque", "confirme", "recorte",
        "sobreponha", "faça", "una", "monte", "prenda", "use", "siga", "descubra",
        "comece",
    )
    for word in formal_address_words:
        if re.search(rf"\b{re.escape(word)}\b", combined, re.IGNORECASE):
            raise AssertionError(f"Unexpected formal-address wording in gift guide: {word}")

    for phrase in ("sobrepõe", "margens brancas", "regiões", "símbolos", "Desportos"):
        if phrase.casefold() not in combined.casefold():
            raise AssertionError(f"Missing Portuguese wording or accents: {phrase}")

    forbidden = ("dpi", "tamanho real", "100 mm", "actual size", "imprimir", "impressão")
    for phrase in forbidden:
        if phrase.casefold() in combined.casefold():
            raise AssertionError(f"Unexpected printing/setup language in gift guide: {phrase}")


def render_previews():
    matrix = fitz.Matrix(120 / 72, 120 / 72)
    dimensions = {}
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    with fitz.open(PDF_PATH) as document:
        if len(document) != 2:
            raise AssertionError(f"Expected 2 gift-guide pages, got {len(document)}")
        for index, path in enumerate(PREVIEW_PATHS):
            page = document[index]
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            expected = (page.rect * matrix).irect
            if (pixmap.width, pixmap.height) != (expected.width, expected.height):
                raise AssertionError(f"Unexpected 120 DPI preview dimensions for {path.name}")
            pixmap.save(str(path))
            dimensions[str(path)] = [pixmap.width, pixmap.height]
    return dimensions


def main():
    if not OUTDIR.is_dir():
        raise FileNotFoundError(OUTDIR)
    originals_before = file_snapshot(PROTECTED_FILES)
    guide, exporter = load_helpers()
    metadata, group_rows, native, ocean, styles = guide.load_inputs(exporter)
    fonts = exporter.register_fonts()

    _, overview_width = create_pdf(
        guide, exporter, metadata, group_rows, native, ocean, styles, fonts,
    )
    verify_output(exporter, guide, group_rows, styles)
    previews = render_previews()
    unchanged = assert_originals_unchanged(originals_before)
    print(json.dumps({
        "pdf": str(PDF_PATH),
        "pdf_bytes": PDF_PATH.stat().st_size,
        "pages": 2,
        "overview_width_mm": round(overview_width, 1),
        "legend_entries": len(styles[3]),
        "previews": previews,
        "unchanged_originals": unchanged,
    }, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()

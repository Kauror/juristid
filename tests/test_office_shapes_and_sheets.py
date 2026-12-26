"""Slide tables and groups, sheets with a wrong size record, and damaged merges are read."""

from __future__ import annotations

import io
import re
import zipfile

import pytest

from app.documents.extraction import parsers  # noqa: F401  (registers every parser)
from app.documents.extraction.base import SourceFile, registry
from app.documents.extraction.errors import ExtractionFailed

OOXML = "application/vnd.openxmlformats-officedocument."
DOCX = OOXML + "wordprocessingml.document"
XLSX = OOXML + "spreadsheetml.sheet"
PPTX = OOXML + "presentationml.presentation"


def _fragments(mime_type: str, content: bytes):
    parser = registry.for_mime_type(mime_type)
    assert parser is not None
    result = parser.parse(SourceFile(content=content, filename="fail", mime_type=mime_type))
    return result.derivatives[0].fragments


def _edited(content: bytes, member: str, edit) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(content))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            target.writestr(info.filename, edit(data) if info.filename == member else data)
    return out.getvalue()


def _slide_with_table_and_group() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    size = [Inches(1)] * 4
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(*size).text_frame.text = "Pealkiri"
    table = slide.shapes.add_table(2, 2, *size).table
    for row, column, text in ((0, 0, "Säte"), (0, 1, "Märkus"), (1, 0, "§ 12"), (1, 1, "kaotada")):
        table.cell(row, column).text = text
    group = slide.shapes.add_group_shape()
    group.shapes.add_textbox(*size).text_frame.text = "Rühmas"
    inner = group.shapes.add_group_shape()
    inner.shapes.add_textbox(*size).text_frame.text = "Rühma rühmas"
    slide.shapes.add_textbox(*size).text_frame.text = "Lõpp"
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def test_slide_tables_and_groups_are_read_in_order() -> None:
    [slide] = _fragments(PPTX, _slide_with_table_and_group())
    assert slide.text.splitlines() == [
        "Pealkiri",
        "Säte | Märkus",
        "§ 12 | kaotada",
        "Rühmas",
        "Rühma rühmas",
        "Lõpp",
    ]
    assert slide.locator == {"slide": 1}


def test_a_slide_table_counts_towards_the_table_budget(settings) -> None:
    settings.EXTRACTION_MAX_TABLE_CELLS = 3
    with pytest.raises(ExtractionFailed) as refused:
        _fragments(PPTX, _slide_with_table_and_group())
    assert refused.value.code == "table_cell_limit"


def test_a_sheet_is_read_past_a_size_record_that_is_too_small() -> None:
    import openpyxl

    workbook = openpyxl.Workbook()
    for row in range(1, 6):
        workbook.active.append([f"a{row}", f"b{row}", f"c{row}"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    content = _edited(
        buffer.getvalue(),
        "xl/worksheets/sheet1.xml",
        lambda data: re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="A1:B2"', data),
    )
    [sheet] = _fragments(XLSX, content)
    assert sheet.text.splitlines()[-1] == "5: a5 | b5 | c5"
    assert sheet.text.splitlines()[0] == "1: a1 | b1 | c1"


def test_a_merged_cell_with_nothing_above_it_is_an_ordinary_cell() -> None:
    from docx import Document

    document = Document()
    document.add_paragraph("Tekst")
    document.add_table(rows=1, cols=2).cell(0, 0).text = "Lahter"
    buffer = io.BytesIO()
    document.save(buffer)
    content = _edited(
        buffer.getvalue(),
        "word/document.xml",
        lambda data: data.replace(b"<w:tcPr>", b"<w:tcPr><w:vMerge/>", 1),
    )
    paragraphs, table = _fragments(DOCX, content)
    assert (paragraphs.text, table.text) == ("Tekst", "Lahter")

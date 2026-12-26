"""Damage or distance beside a file's own text does not cost the text."""

from __future__ import annotations

import io
import re

import pytest

from app.documents.extraction import parsers  # noqa: F401  (registers every parser)
from app.documents.extraction.base import SourceFile, registry
from app.documents.extraction.errors import ExtractionFailed
from tests.test_docx_text_everywhere import DOCX, _docx, _p, _run
from tests.test_office_shapes_and_sheets import (
    PPTX,
    XLSX,
    _edited,
    _slide_with_table_and_group,
)


def _read(mime_type: str, content: bytes):
    parser = registry.for_mime_type(mime_type)
    assert parser is not None
    source = SourceFile(content=content, filename="fail", mime_type=mime_type)
    [payload] = parser.parse(source).derivatives
    return "\n".join(fragment.text for fragment in payload.fragments), payload.metadata


# --------------------------------------------------------------------- sheets


def _sheet(record: str, cells: dict[str, str]) -> bytes:
    import openpyxl

    workbook = openpyxl.Workbook()
    for place, text in cells.items():
        workbook.active[place] = text
    buffer = io.BytesIO()
    workbook.save(buffer)
    return _edited(
        buffer.getvalue(),
        "xl/worksheets/sheet1.xml",
        lambda data: re.sub(
            rb'<dimension ref="[^"]*"', f'<dimension ref="{record}"'.encode(), data
        ),
    )


def test_a_stray_cell_far_below_the_recorded_size_is_read() -> None:
    text, metadata = _read(
        XLSX, _sheet("A1:GR2", {"A1": "Tere", "B2": "Tabel", "A1000000": "Kaugel"})
    )
    assert text == "1: Tere\n2: Tabel\n1000000: Kaugel"
    assert "read_to" not in metadata


def test_a_limit_met_past_the_recorded_size_keeps_the_recorded_part(settings) -> None:
    settings.EXTRACTION_MAX_TABLE_CELL_CHARACTERS = 5
    cells = {"A1": "Tere", "B2": "Tabel", "A5000": "Kaugemal"}
    text, metadata = _read(XLSX, _sheet("A1:B2", cells))
    assert text == "1: Tere\n2: Tabel"
    assert metadata["read_to"] == "recorded-size"


def test_too_much_past_the_recorded_size_keeps_the_recorded_part(monkeypatch) -> None:
    from app.documents.extraction import office

    monkeypatch.setattr(office._PastRecord, "LIMIT", 1_000)
    text, metadata = _read(XLSX, _sheet("A1:B2", {"A1": "Tere", "A5000": "Kaugel"}))
    assert text == "1: Tere"
    assert metadata["read_to"] == "recorded-size"


def test_a_limit_met_within_the_recorded_size_is_still_a_refusal(settings) -> None:
    settings.EXTRACTION_MAX_TABLE_CELL_CHARACTERS = 3
    with pytest.raises(ExtractionFailed) as refused:
        _read(XLSX, _sheet("A1:B2", {"A1": "Tere"}))
    assert refused.value.code == "cell_character_limit"


# ---------------------------------------------------------------------- Word

NOTED = _p(_run("Keha") + '<w:r><w:footnoteReference w:id="2"/></w:r>') + _p(_run("Lõpp"))
BROKEN_TABLE = (
    '<w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="palju"/></w:tcPr>'
    f"{_p(_run('Katki'))}</w:tc></w:tr></w:tbl>"
)


@pytest.mark.parametrize("kind", ["footnote", "endnote"])
def test_damaged_notes_do_not_cost_the_body(kind) -> None:
    content = _docx(NOTED, notes={kind: "<w:katki"})
    assert _read(DOCX, content)[0] == "Keha\nLõpp"
    assert _read(DOCX, content)[1]["unread_parts"] == [f"{kind}s"]


def test_a_damaged_table_in_a_note_costs_that_note_only() -> None:
    notes = {"footnote": f'<w:footnote w:id="2">{BROKEN_TABLE}{_p(_run("Märkus"))}</w:footnote>'}
    text, metadata = _read(DOCX, _docx(NOTED, notes=notes))
    assert text == "Keha\nMärkus\nLõpp"
    assert metadata["unread_parts"] == ["table"]


def test_a_damaged_table_in_a_text_box_or_a_cell_costs_that_table_only() -> None:
    inside = f"{_p(_run('Kast'))}{BROKEN_TABLE}"
    box = f"<w:r><w:pict><w:txbxContent>{inside}</w:txbxContent></w:pict></w:r>"
    cell = f"<w:tbl><w:tr><w:tc>{_p(_run('Lahter'))}{BROKEN_TABLE}{_p('')}</w:tc></w:tr></w:tbl>"
    text, metadata = _read(DOCX, _docx(_p(_run("Keha") + box) + cell))
    assert text == "Keha\nKast\nLahter"
    assert metadata["unread_parts"] == ["table"]


def test_a_first_page_header_that_is_not_there_costs_nothing_else() -> None:
    def build(document) -> None:
        section = document.sections[0]
        section.header.paragraphs[0].text = "Tavaline päis"
        section.different_first_page_header_footer = True
        section.first_page_header.paragraphs[0].text = "Esimese lehe päis"

    whole = _docx(_p(_run("Keha")), build=build)
    assert "Esimese lehe päis" in _read(DOCX, whole)[0]
    content = _edited(
        whole,
        "word/document.xml",
        lambda data: re.sub(rb'(w:type="first" r:id=")[^"]*', rb"\1rId999", data),
    )
    text, metadata = _read(DOCX, content)
    assert text == "Keha\nTavaline päis"
    assert metadata["unread_parts"] == ["header or footer"]


def test_settings_of_an_unknown_kind_do_not_cost_the_body() -> None:
    content = _edited(
        _docx(_p(_run("Keha"))),
        "[Content_Types].xml",
        lambda data: data.replace(b"wordprocessingml.settings+xml", b"wordprocessingml.muu+xml"),
    )
    assert _read(DOCX, content)[0] == "Keha"


# -------------------------------------------------------------------- slides


def test_a_damaged_slide_table_costs_that_table_only() -> None:
    content = _edited(
        _slide_with_table_and_group(),
        "ppt/slides/slide1.xml",
        lambda data: data.replace(b"<a:tbl>", b"<a:muu>").replace(b"</a:tbl>", b"</a:muu>"),
    )
    text, metadata = _read(PPTX, content)
    assert text.splitlines() == ["Pealkiri", "", "Rühmas", "Rühma rühmas", "Lõpp"]
    assert metadata["unread_parts"] == ["table"]

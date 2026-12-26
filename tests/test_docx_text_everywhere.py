"""A Word file is read wherever its words are, once each, and without what was deleted."""

from __future__ import annotations

import io
import zipfile

import pytest

from app.documents.enums import LocatorKind
from app.documents.extraction import parsers  # noqa: F401  (registers every parser)
from app.documents.extraction.base import SourceFile, registry
from app.documents.extraction.errors import ExtractionFailed

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
BODY_MARK = "KEHA"


def _run(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def _p(inner: str) -> str:
    return f"<w:p>{inner}</w:p>"


def _docx(body: str, *, notes: dict[str, str] | None = None, build=None) -> bytes:
    """A real package whose body is ``body``; ``notes`` maps footnote/endnote to its XML."""
    from docx import Document

    document = Document()
    document.add_paragraph(BODY_MARK)
    if build is not None:
        build(document)
    buffer = io.BytesIO()
    document.save(buffer)
    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    out = io.BytesIO()
    mark = f"<w:p><w:r><w:t>{BODY_MARK}</w:t></w:r></w:p>".encode()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "word/document.xml":
                assert mark in data
                data = data.replace(mark, body.encode())
            for kind in notes or {}:
                if info.filename == "[Content_Types].xml":
                    data = data.replace(
                        b"</Types>",
                        f'<Override PartName="/word/{kind}s.xml" ContentType="application/vnd.'
                        f'openxmlformats-officedocument.wordprocessingml.{kind}s+xml"/>'
                        "</Types>".encode(),
                    )
                if info.filename == "word/_rels/document.xml.rels":
                    data = data.replace(
                        b"</Relationships>",
                        f'<Relationship Id="rId{kind}" Type="http://schemas.openxmlformats.org/'
                        f'officeDocument/2006/relationships/{kind}s" Target="{kind}s.xml"/>'
                        "</Relationships>".encode(),
                    )
            target.writestr(info.filename, data)
        for kind, xml in (notes or {}).items():
            target.writestr(
                f"word/{kind}s.xml", f'<w:{kind}s xmlns:w="{W}">{xml}</w:{kind}s>'.encode()
            )
    return out.getvalue()


def _fragments(content: bytes):
    parser = registry.for_mime_type(DOCX)
    assert parser is not None
    result = parser.parse(SourceFile(content=content, filename="fail.docx", mime_type=DOCX))
    return result.derivatives[0].fragments


def _text(content: bytes) -> str:
    return "\n".join(fragment.text for fragment in _fragments(content))


def test_tracked_insertions_are_read_and_deletions_are_not() -> None:
    body = _p(
        _run("Tähtaeg on ")
        + f"<w:ins>{_run('kolm kuud')}</w:ins>"
        + "<w:del><w:r><w:delText>üks kuu</w:delText></w:r></w:del>"
        + f"<w:moveFrom>{_run(' vanas kohas')}</w:moveFrom>"
        + f"<w:moveTo>{_run(' uues kohas')}</w:moveTo>"
        + f"<w:ins><w:del>{_run(' ära võetud')}</w:del></w:ins>"
        + _run(".")
    )
    assert _text(_docx(body)) == "Tähtaeg on kolm kuud uues kohas."


def test_content_controls_and_simple_fields_are_read_in_place() -> None:
    body = (
        _p(_run("Esimene"))
        + f"<w:sdt><w:sdtPr/><w:sdtContent>{_p(_run('Teine'))}</w:sdtContent></w:sdt>"
        + _p(
            _run("Number ")
            + f"<w:sdt><w:sdtContent>{_run('1-2/34')}</w:sdtContent></w:sdt>"
            + f'<w:fldSimple w:instr=" DATE ">{_run(" 5. mai")}</w:fldSimple>'
        )
    )
    [fragment] = _fragments(_docx(body))
    assert fragment.text == "Esimene\nTeine\nNumber 1-2/34 5. mai"
    assert fragment.locator == {"paragraph_from": 1, "paragraph_to": 3}


def test_a_text_box_is_read_once_after_its_paragraph() -> None:
    box = f"<w:txbxContent>{_p(_run('Kasti sisu'))}</w:txbxContent>"
    body = _p(
        _run("Algus ") + '<w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/'
        'markup-compatibility/2006"><mc:Choice Requires="wps"><w:drawing>'
        f"{box}</w:drawing></mc:Choice><mc:Fallback><w:pict>{box}</w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r>" + _run("lõpp")
    ) + _p(_run("Järgmine"))
    assert _text(_docx(body)) == "Algus lõpp\nKasti sisu\nJärgmine"


def test_the_older_alternative_is_read_when_the_newer_one_has_no_words() -> None:
    body = _p(
        '<w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/'
        'markup-compatibility/2006"><mc:Choice Requires="wpc"><w:drawing/></mc:Choice>'
        f"<mc:Fallback><w:pict><w:txbxContent>{_p(_run('Vana kuju'))}</w:txbxContent></w:pict>"
        "</mc:Fallback></mc:AlternateContent></w:r>"
    )
    assert _text(_docx(body)) == "Vana kuju"


def test_notes_follow_the_text_that_refers_to_them() -> None:
    def reference(kind: str, number: int) -> str:
        return f'<w:r><w:{kind}Reference w:id="{number}"/></w:r>'

    notes = {
        "footnote": f'<w:footnote w:type="separator" w:id="0">{_p(_run("eraldaja"))}</w:footnote>'
        f'<w:footnote w:id="2">{_p(_run("Joonealune kaks"))}</w:footnote>'
        f'<w:footnote w:id="3">{_p(_run("Tabeli märkus"))}</w:footnote>'
        f'<w:footnote w:id="4">{_p(_run("Kustutatud viite märkus"))}</w:footnote>',
        "endnote": f'<w:endnote w:id="2">{_p(_run("Lõpumärkus"))}</w:endnote>',
    }
    body = (
        _p(_run("Väide") + reference("footnote", 2) + _run(" ja teine.") + reference("endnote", 2))
        + _p(_run("Kordus") + reference("footnote", 2))
        + _p(_run("Lõpp") + f"<w:del>{reference('footnote', 4)}</w:del>")
        + "<w:tbl><w:tr><w:tc>"
        + _p(_run("Lahter") + reference("footnote", 3))
        + "</w:tc></w:tr></w:tbl>"
    )
    first, table = _fragments(_docx(body, notes=notes))
    assert first.text == "Väide ja teine.\nJoonealune kaks\nLõpumärkus\nKordus\nLõpp"
    assert table.text == "Lahter\nTabeli märkus"
    assert table.locator_kind == LocatorKind.SECTION and table.locator == {"table": 1}


def test_tables_in_controls_and_in_cells_are_read_and_deleted_rows_are_not() -> None:
    inner = f"<w:tbl><w:tr><w:tc>{_p(_run('sisemine'))}</w:tc></w:tr></w:tbl>"
    body = (
        _p(_run("Tekst"))
        + "<w:sdt><w:sdtContent><w:tbl>"
        + f"<w:tr><w:tc>{_p(_run('väline'))}{inner}{_p('')}</w:tc><w:sdt><w:sdtContent>"
        + f"<w:tc>{_p(_run('juhtelement'))}</w:tc></w:sdtContent></w:sdt></w:tr>"
        + f"<w:tr><w:trPr><w:del/></w:trPr><w:tc>{_p(_run('vana rida'))}</w:tc></w:tr>"
        + "</w:tbl></w:sdtContent></w:sdt>"
    )
    _, table = _fragments(_docx(body))
    assert table.text == "väline\nsisemine | juhtelement"
    assert table.locator_label == "tabel 1"


def test_every_header_a_reader_sees_is_read() -> None:
    from docx.shared import Inches

    def build(document) -> None:
        document.settings.odd_and_even_pages_header_footer = True
        section = document.sections[0]
        section.different_first_page_header_footer = True
        table = section.first_page_header.add_table(1, 1, Inches(2))
        table.cell(0, 0).text = "Meie viide 7-1/99"
        section.header.paragraphs[0].text = "Tavaline"
        section.even_page_header.paragraphs[0].text = "Paaris"
        section.footer.paragraphs[0].text = "Jalus"
        section.even_page_footer.paragraphs[0].text = "Jalus"

    found = {f.locator_label: f.text for f in _fragments(_docx(_p(_run("Sisu")), build=build))}
    assert found["päis (osa 1)"] == "Meie viide 7-1/99\nTavaline\nPaaris"
    assert found["jalus (osa 1)"] == "Jalus"


def test_a_first_page_header_the_section_does_not_show_is_not_read() -> None:
    def build(document) -> None:
        section = document.sections[0]
        section.different_first_page_header_footer = True
        section.first_page_header.paragraphs[0].text = "Peidetud"
        section.header.paragraphs[0].text = "Tavaline"
        section.different_first_page_header_footer = False

    found = {f.locator_label: f.text for f in _fragments(_docx(_p(_run("Sisu")), build=build))}
    assert found["päis (osa 1)"] == "Tavaline"


def test_paragraphs_in_controls_and_words_in_notes_count_towards_the_limits(settings) -> None:
    controls = f"<w:sdt><w:sdtContent>{_p(_run('x')) * 20}</w:sdtContent></w:sdt>"
    settings.EXTRACTION_MAX_DOCX_PARAGRAPHS = 10
    with pytest.raises(ExtractionFailed) as refused:
        _fragments(_docx(controls))
    assert refused.value.code == "docx_paragraph_limit"

    settings.EXTRACTION_MAX_DOCX_PARAGRAPHS = 1000
    settings.EXTRACTION_MAX_CHARACTERS = 100
    note = f'<w:footnote w:id="2">{_p(_run("y" * 200))}</w:footnote>'
    body = _p(_run("Väide") + '<w:r><w:footnoteReference w:id="2"/></w:r>')
    with pytest.raises(ExtractionFailed) as refused:
        _fragments(_docx(body, notes={"footnote": note}))
    assert refused.value.code == "character_limit"


def test_a_table_inside_a_cell_counts_towards_the_table_budget(settings) -> None:
    settings.EXTRACTION_MAX_TABLE_CELLS = 5
    inner = "<w:tbl>" + f"<w:tr><w:tc>{_p('')}</w:tc></w:tr>" * 10 + "</w:tbl>"
    body = _p(_run("a")) + f"<w:tbl><w:tr><w:tc>{inner}{_p('')}</w:tc></w:tr></w:tbl>"
    with pytest.raises(ExtractionFailed) as refused:
        _fragments(_docx(body))
    assert refused.value.code == "table_cell_limit"

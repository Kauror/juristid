"""PDF native text: PDFium reads first, pypdf is the fallback (code QA W4-03).

PDFium is compiled and about ten times faster than pypdf on real ministry PDFs.
These tests pin three things: PDFium is the reader actually used, pypdf still
reads any page PDFium cannot, and the fragments a healthy PDF produces are the
ones pypdf alone produced before the switch — same pages, same normalised text.
"""

from __future__ import annotations

import io

import pypdf
import pypdfium2
import pytest

from app.documents.extraction import pdf as pdf_module
from app.documents.extraction.base import SourceFile, normalise, registry
from app.documents.extraction.errors import ExtractionFailed
from tests import synthetic_corpus as corpus

PDF = "application/pdf"


def parse(content: bytes):
    parser = registry.for_mime_type(PDF)
    assert parser is not None
    return parser.parse(SourceFile(content=content, filename="kiri.pdf", mime_type=PDF))


def page_texts(result) -> dict[int, str]:
    return {
        fragment.locator["page"]: fragment.text
        for payload in result.derivatives
        for fragment in payload.fragments
    }


def pypdf_only_texts(content: bytes) -> dict[int, str]:
    """What the parser produced before the switch: pypdf alone, normalised."""
    reader = pypdf.PdfReader(io.BytesIO(content))
    texts = {
        number: normalise(page.extract_text() or "")
        for number, page in enumerate(reader.pages, start=1)
    }
    return {number: text for number, text in texts.items() if text}


@pytest.fixture
def pypdf_cannot_read(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("pypdf was asked for page text")

    monkeypatch.setattr(pypdf.PageObject, "extract_text", refuse)


@pytest.fixture
def ocr_off(settings):
    settings.EXTRACTION_OCR_ENABLED = False


def test_native_text_is_read_by_pdfium_not_pypdf(pypdf_cannot_read, ocr_off) -> None:
    """On the old code every page went through pypdf and this PDF read as empty."""
    result = parse(corpus.government_pdf())

    texts = page_texts(result)
    assert sorted(texts) == [1, 2, 3, 4, 5, 6]
    assert corpus.ONLY_ON_PDF_PAGE_4 in texts[4]
    assert result.derivatives[0].metadata["pages_from_ocr"] == 0


def test_the_text_is_the_same_as_pypdf_alone_produced() -> None:
    content = corpus.government_pdf()
    assert page_texts(parse(content)) == pypdf_only_texts(content)


def test_a_page_pdfium_cannot_read_falls_back_to_pypdf(monkeypatch, ocr_off) -> None:
    content = corpus.government_pdf()

    def broken(self, *args, **kwargs):
        raise pypdfium2.PdfiumError("damaged text page")

    monkeypatch.setattr(pypdfium2.PdfTextPage, "get_text_range", broken)

    assert page_texts(parse(content)) == pypdf_only_texts(content)


def test_a_file_pdfium_cannot_open_falls_back_to_pypdf(monkeypatch, ocr_off) -> None:
    content = corpus.government_pdf()

    def refuse(*args, **kwargs):
        raise pypdfium2.PdfiumError("Failed to load document")

    monkeypatch.setattr(pdf_module, "_open_pdfium_document", refuse)

    assert page_texts(parse(content)) == pypdf_only_texts(content)


def test_a_page_pdfium_finds_empty_is_asked_of_pypdf(monkeypatch, ocr_off) -> None:
    content = corpus.government_pdf()
    monkeypatch.setattr(pypdfium2.PdfTextPage, "get_text_range", lambda self, *a, **k: "")

    assert page_texts(parse(content)) == pypdf_only_texts(content)


def test_the_page_limit_still_refuses_before_any_text_is_read(
    settings, pypdf_cannot_read, monkeypatch
) -> None:
    settings.EXTRACTION_MAX_PDF_PAGES = 3
    monkeypatch.setattr(
        pdf_module,
        "_pdfium_text_per_page",
        lambda *a, **k: pytest.fail("text was read past the page limit"),
    )
    with pytest.raises(ExtractionFailed) as error:
        parse(corpus.government_pdf())
    assert error.value.code == "page_limit"


def test_a_locked_pdf_is_still_refused_without_guessing() -> None:
    with pytest.raises(ExtractionFailed) as error:
        parse(corpus.encrypted_pdf())
    assert error.value.code == "encrypted_pdf"


def test_a_hyphen_at_a_line_end_reads_as_pypdf_read_it(ocr_off) -> None:
    """PDFium writes a marker for a line-end hyphen and drops the line break."""
    content = corpus.text_pdf(["Seaduse ette-\nvalmistamine ja korra-\nldamine\n" + corpus._BODY])
    texts = page_texts(parse(content))

    assert texts == pypdf_only_texts(content)
    assert "ette-\nvalmistamine" in texts[1]
    assert "\ufffe" not in texts[1]


def test_pdfium_line_ends_and_hyphen_marks_are_made_plain() -> None:
    raw = "ette\ufffevalmistamine\r\nkorra\x02\r\nldamine\rlõpp"
    assert pdf_module._clean_pdfium_text(raw) == "ette-\nvalmistamine\nkorra-\nldamine\nlõpp"


def test_a_letter_spaced_pdfium_page_is_read_by_pypdf(monkeypatch, ocr_off) -> None:
    """`n i m i` cannot be found by a search for `nimi`; pypdf keeps the words."""
    content = corpus.government_pdf()
    monkeypatch.setattr(
        pypdfium2.PdfTextPage,
        "get_text_range",
        lambda self, *a, **k: " ".join("Eelnõuga täpsustatakse tähtaegu " * 10),
    )

    assert page_texts(parse(content)) == pypdf_only_texts(content)


def test_ordinary_prose_is_not_letter_spaced() -> None:
    assert not pdf_module._letter_spaced(corpus._BODY * 3)
    assert pdf_module._letter_spaced(" ".join(corpus._BODY))


def pdfium_only_text(content: bytes) -> str:
    document = pypdfium2.PdfDocument(content)
    try:
        return " ".join(document[0].get_textpage().get_text_range().split())
    finally:
        document.close()


def test_a_split_superscript_number_reads_as_pypdf_read_it(ocr_off) -> None:
    """PDFium writes `(4¹)` as `(4 1 )`; a search for `(41)` must still match."""
    content = corpus.superscript_pdf()
    assert "(4 1 )" in pdfium_only_text(content)  # the fixture reproduces the case
    assert "uuringuga5 ." in pdfium_only_text(content)

    texts = page_texts(parse(content))

    assert texts == pypdf_only_texts(content)
    assert "(41)" in texts[1]
    assert "uuringuga5." in texts[1]


def test_a_glyph_per_object_page_with_an_overlapping_label_reads_as_pypdf_read_it(
    ocr_off,
) -> None:
    """PDFium threads the label into the line (`Jah37%75%`); pypdf keeps the words."""
    content = corpus.glyph_per_object_pdf()
    assert "Jah37%75%" in pdfium_only_text(content)  # the fixture reproduces the case

    texts = page_texts(parse(content))

    assert texts == pypdf_only_texts(content)
    assert "Jah 75%" in texts[1]


def test_a_split_number_signal_ignores_ordinary_numbers() -> None:
    ordinary = "Seaduse § 12 lõige 4 punkt 3. Tähtaeg on 15.01.2027 (kolm kuud)."
    assert not pdf_module.SPLIT_NUMBER.search(ordinary)
    assert pdf_module.SPLIT_NUMBER.search("lõige (4 1 ) muudetakse")
    assert pdf_module.SPLIT_NUMBER.search("uuringuga5 . Järgmine")


def test_an_accent_pdfium_returns_as_a_combining_mark_is_composed() -> None:
    assert pdf_module._clean_pdfium_text("Pe\u0301an Franc\u0327ois") == "Péan François"

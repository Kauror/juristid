"""A page the OCR engine cannot read costs that page, not the whole PDF."""

from __future__ import annotations

import pytest

from app.documents.extraction import pdf as pdf_module
from app.documents.extraction.base import SourceFile
from app.documents.extraction.errors import ExtractionFailed
from tests import synthetic_corpus as corpus

PDF = "application/pdf"
DETAIL = "OCR ei suutnud seda pilti lugeda."


@pytest.fixture
def engine(monkeypatch):
    """An OCR engine that answers each page with the next item of a list."""

    def install(*answers) -> list[int]:
        calls: list[int] = []

        def recognise(image):
            answer = answers[len(calls)]
            calls.append(1)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(pdf_module, "ocr_is_available", lambda: True)
        monkeypatch.setattr(pdf_module, "ocr_engine_version", lambda: "test")
        monkeypatch.setattr(pdf_module, "recognise_pil_image", recognise)
        return calls

    return install


def _parse(pages: list[str]):
    source = SourceFile(content=corpus.text_pdf(pages), filename="kiri.pdf", mime_type=PDF)
    return pdf_module.PdfParser().parse(source)


LONG = "Kaaskiri, milles on piisavalt teksti, et seda ei peaks pildina lugema. " * 3


def test_the_other_pages_are_still_read_and_the_result_says_so(engine) -> None:
    engine(ExtractionFailed("ocr_failed", DETAIL), "Tuvastatud lisa")
    result = _parse([LONG, "", ""])
    payload = result.derivatives[0]
    assert [f.locator["page"] for f in payload.fragments] == [1, 3]
    assert payload.fragments[1].text == "Tuvastatud lisa"
    assert payload.metadata["pages_ocr_failed"] == [2]
    assert DETAIL in result.note


def test_a_file_with_nothing_else_to_read_fails_for_the_engine_s_reason(engine) -> None:
    engine(ExtractionFailed("ocr_failed", DETAIL))
    with pytest.raises(ExtractionFailed) as error:
        _parse([""])
    assert error.value.code == "ocr_failed"


def test_page_after_page_out_of_time_still_refuses_the_file(engine) -> None:
    calls = engine(*[ExtractionFailed("ocr_timeout", "aeg")] * 6)
    with pytest.raises(ExtractionFailed) as error:
        _parse([LONG] + [""] * 6)
    assert error.value.code == "ocr_timeout"
    assert len(calls) == pdf_module.MAX_TIMED_OUT_PAGES

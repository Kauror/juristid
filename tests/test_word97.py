"""Old Word documents (`.doc`) are read from their piece table (9.12.2026).

The fixture was written by Word itself (Save As «Word 97-2003 Document») from
synthetic text, with personal information removed; it has Estonian letters, a
hyperlink field and a table, which are the three things a piece-table reader
gets wrong first.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.documents.enums import ExtractionState
from app.documents.extraction.base import SourceFile
from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.word97 import Word97Parser, _clean, read_word97_text
from app.legacy_import.historical_materials import is_extractable
from app.search.models import SearchDocument

FIXTURE = Path(__file__).parent / "fixtures" / "word97" / "arvamus.doc"


def parse(content: bytes):
    return Word97Parser().parse(
        SourceFile(content=content, filename="arvamus.doc", mime_type="application/msword")
    )


def test_the_text_of_a_word_97_document_is_read():
    text = read_word97_text(FIXTURE.read_bytes(), max_characters=100_000)

    assert "Eesti Kaubandus-Tööstuskoja arvamus eelnõule" in text
    assert "šokolaad, žürii, õun, äri, öö, üle" in text
    # The link's shown text stays; its instruction does not.
    assert "Eelnõu link" in text
    assert "HYPERLINK" not in text
    assert "example.invalid" not in text
    # Table cells are lines of their own.
    assert "Säte\nEttepanek" in text
    assert "Kreeka α" in text


def test_fragments_are_paragraph_ranges_not_pages():
    result = parse(FIXTURE.read_bytes())

    (derivative,) = result.derivatives
    first = derivative.fragments[0]
    assert first.locator_label.startswith("lõigud 1–")
    assert "lk" not in first.locator_label
    assert derivative.metadata["format"] == "Word 97-2003"


def test_field_instructions_are_dropped_and_results_kept():
    assert _clean('a\x13 HYPERLINK "x" \x14link\x15b\r') == "alinkb\n"
    assert _clean("\x13 PAGE \x153") == "3"
    assert _clean("x\x13 IF \x13 PAGE \x14 1\x15 \x14tulemus\x15y") == "xtulemusy"


@pytest.mark.parametrize(
    "content",
    [b"", b"not an ole file", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600],
)
def test_what_is_not_a_word_97_document_is_refused_in_words(content):
    with pytest.raises(ExtractionFailed, match="Wordi"):
        parse(content)


def test_a_text_over_the_budget_is_refused():
    with pytest.raises(ExtractionFailed, match="märgi piiri"):
        read_word97_text(FIXTURE.read_bytes(), max_characters=20)


@pytest.mark.django_db
def test_an_uploaded_doc_is_read_and_searchable(normal_matter, capture_evidence, extract):
    version = capture_evidence(
        normal_matter, FIXTURE.read_bytes(), "arvamus.doc", "application/msword"
    )

    assert extract(version).state == ExtractionState.DONE
    assert SearchDocument.objects.filter(
        document_version=version, body_text__contains="žürii"
    ).exists()


def test_imports_queue_doc_files_for_reading():
    assert is_extractable(".doc")


def test_a_docx_under_a_doc_name_is_read_as_docx():
    """Five of production's 82 `.doc` files are DOCX bytes."""
    import io

    from docx import Document as DocxDocument

    sink = io.BytesIO()
    document = DocxDocument()
    document.add_paragraph("Tegelikult DOCX, nimi on .doc")
    document.save(sink)

    result = parse(sink.getvalue())

    assert "Tegelikult DOCX" in result.derivatives[0].fragments[0].text
    assert "DOCX-fail" in result.note

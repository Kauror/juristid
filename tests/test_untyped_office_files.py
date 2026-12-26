"""Files that reach the evidence store without a type (DA-15, 22.12.2026).

Some have a name that says what they are. Others came with a name cut short at
120 characters, extension and all (26.12.2026), and only their bytes can say it.
"""

from __future__ import annotations

import io
import zipfile

import pytest
from django.core.management import call_command
from django.urls import reverse

from app.core.http import content_disposition
from app.documents.containers import _EXTENSION_TOLD_BY_BYTES, parsing_mime_type, served_file
from app.documents.enums import ExtractionState
from app.documents.file_door import OOXML_MIME_TYPES
from app.documents.inline import file_link
from app.documents.models import DocumentVersion
from app.documents.services import evidence_storage
from app.documents.uploads import EXTENSION_MIME_TYPES

pytestmark = pytest.mark.django_db

UNTYPED = "application/octet-stream"
DOCX = EXTENSION_MIME_TYPES[".docx"]
XLSX = EXTENSION_MIME_TYPES[".xlsx"]
ZIP = b"PK\x03\x04 office file"
PDF = b"%PDF-1.7 a letter"
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 old office file"

#: A name cut at 120 characters: once in the middle of a word, once in its extension.
CUT = "Arvamus seaduse muutmise eelnõu kohta " * 3 + "ja kav"
CUT_IN_EXTENSION = CUT[:-2] + ".p"


def package(*names: str) -> bytes:
    """A real ZIP holding ``names``: what an Office file is, told by its parts.

    The same bytes every time (`ZipInfo`'s own date, never the clock): they name
    the parametrised tests, and CI's shards need those names to hold still.
    """
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name in names:
            archive.writestr(zipfile.ZipInfo(name), SIGNED if name == "mimetype" else "<x/>")
    return out.getvalue()


SIGNED = EXTENSION_MIME_TYPES[".asice"]
WORD = package("[Content_Types].xml", "word/document.xml")
SHEET = package("[Content_Types].xml", "xl/workbook.xml")
SLIDES = package("[Content_Types].xml", "ppt/presentation.xml")
CONTAINER = package("mimetype", "arvamus.docx", "META-INF/manifest.xml")


@pytest.mark.parametrize(
    ("name", "content", "stored"),
    [
        ("Arvamus.docx", ZIP, DOCX),
        ("Tabel.XLSX", ZIP, XLSX),
        ("Vana.doc", OLE, "application/msword"),
        ("Vana.xls", OLE, "application/vnd.ms-excel"),
        # The name is a claim; the bytes have to agree with it.
        ("Arvamus.docx", b"not a zip", UNTYPED),
        ("andmed.bin", ZIP, UNTYPED),
        ("laiendita", ZIP, UNTYPED),
        # A name that says nothing: the bytes do, where they settle it.
        (CUT, PDF, "application/pdf"),
        (CUT_IN_EXTENSION, PDF, "application/pdf"),
        (CUT, WORD, DOCX),
        (CUT, SHEET, XLSX),
        (CUT, CONTAINER, SIGNED),
        # Several formats begin like this one, so it stays untyped.
        (CUT, OLE, UNTYPED),
        ("esitlus.ppt", OLE, UNTYPED),
        (CUT, package("lisa.txt"), UNTYPED),
        (CUT, WORD[:40], UNTYPED),
        (CUT, b"BEGIN:VCALENDAR", UNTYPED),
    ],
)
def test_an_untyped_file_is_stored_as_what_its_name_and_bytes_say(
    normal_matter, capture_evidence, name, content, stored
):
    assert capture_evidence(normal_matter, content, name, UNTYPED).mime_type == stored


def test_a_stated_type_is_never_corrected(normal_matter, capture_evidence):
    assert capture_evidence(normal_matter, ZIP, "a.docx", "application/zip").mime_type == (
        "application/zip"
    )


@pytest.fixture
def stored_untyped(normal_matter, capture_evidence, monkeypatch):
    """A file as an import left it before anything looked at its name or its bytes.

    The column is immutable, so the row cannot be made untyped afterwards.
    """
    monkeypatch.setattr(
        "app.documents.services.recorded_mime_type", lambda *, mime_type, **_: mime_type
    )

    def store(name, content):
        version = capture_evidence(normal_matter, content, name, UNTYPED)
        DocumentVersion.objects.filter(pk=version.pk).update(
            extraction_state=ExtractionState.NOT_APPLICABLE
        )
        version.refresh_from_db()
        assert version.mime_type == UNTYPED
        return version

    return store


def queue(*, apply: bool = True) -> str:
    out = io.StringIO()
    call_command("queue_newly_readable_files", stdout=out)
    if apply:
        digest = out.getvalue().split("nimekirja sha256")[1].split()[0]
        call_command("queue_newly_readable_files", "--apply", "--expect-sha256", digest, stdout=out)
    return out.getvalue()


def test_a_file_already_stored_untyped_is_read_by_its_name_and_queued(stored_untyped):
    word = stored_untyped("a.docx", ZIP + b"a")
    sheet = stored_untyped("b.xlsx", ZIP + b"b")
    unknown = stored_untyped("c.xltm", ZIP + b"c")
    assert parsing_mime_type(word) == DOCX
    assert parsing_mime_type(sheet) == XLSX
    assert parsing_mime_type(unknown) == UNTYPED

    out = queue()
    assert "faile                        2" in out
    assert "ümbrikke (.asice/.bdoc)      0" in out
    for version, state in (
        (word, ExtractionState.PENDING),
        (sheet, ExtractionState.PENDING),
        (unknown, ExtractionState.NOT_APPLICABLE),
    ):
        version.refresh_from_db()
        assert version.extraction_state == state


def test_a_file_with_a_cut_name_is_read_by_its_bytes_and_queued(stored_untyped):
    letter = stored_untyped(CUT, PDF)
    word = stored_untyped(CUT_IN_EXTENSION, WORD)
    slides = stored_untyped("esitlus.ppt", OLE)
    assert parsing_mime_type(letter) == "application/pdf"
    assert parsing_mime_type(word) == DOCX
    assert parsing_mime_type(slides) == UNTYPED

    assert "tüübita (octet-stream)       2" in queue()
    for version, state in (
        (letter, ExtractionState.PENDING),
        (word, ExtractionState.PENDING),
        (slides, ExtractionState.NOT_APPLICABLE),
    ):
        version.refresh_from_db()
        assert version.extraction_state == state
        assert version.mime_type == UNTYPED  # only the reading differs


def test_the_text_of_a_file_with_a_cut_name_is_extracted(stored_untyped):
    from docx import Document as WordDocument

    from app.documents.extraction.orchestrator import claim_version, extract_document_version

    out = io.BytesIO()
    written = WordDocument()
    written.add_paragraph("Koda toetab eelnõu.")
    written.save(out)
    version = stored_untyped(CUT, out.getvalue())
    queue()

    extract_document_version(claim_version(version.pk))

    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.DONE
    assert version.mime_type == UNTYPED
    fragments = [f.text for d in version.derivatives.all() for f in d.fragments.all()]
    assert any("Koda toetab eelnõu." in text for text in fragments)


def test_a_file_whose_bytes_are_gone_stays_untyped(stored_untyped):
    version = stored_untyped(CUT, PDF)
    evidence_storage().delete(version.storage_key)
    assert parsing_mime_type(version) == UNTYPED
    assert "faile                        0" in queue(apply=False)


@pytest.mark.parametrize(
    ("name", "content", "extension"),
    [
        (CUT, PDF, ".pdf"),
        (CUT_IN_EXTENSION, PDF, ".pdf"),
        (CUT, WORD, ".docx"),
        (CUT, SHEET, ".xlsx"),
        (CUT, SLIDES, ".pptx"),
        (CUT, CONTAINER, ".asice"),
        # Nothing to add: the bytes don't say, or the name has an extension.
        (CUT, OLE, ""),
        ("esitlus.ppt", OLE, ""),
        ("mall.xltm", SHEET, ""),
        ("leht.html", PDF, ""),
        ("Arvamus.docx", WORD, ""),
    ],
)
@pytest.mark.parametrize("method", ["get", "head"])
def test_a_cut_name_is_downloaded_with_its_extension(
    client, specialist, stored_untyped, name, content, extension, method
):
    version = stored_untyped(name, content)
    client.force_login(specialist)
    response = getattr(client, method)(reverse("documents:download", args=[version.pk]))
    assert response.status_code == 200
    assert response["Content-Disposition"] == content_disposition("attachment", name + extension)
    version.refresh_from_db()
    assert version.original_filename == name


def test_a_pdf_with_a_cut_name_opens_in_the_browser(client, specialist, stored_untyped):
    version = stored_untyped(CUT, PDF)
    assert file_link(version).opens_inline
    client.force_login(specialist)
    response = client.get(reverse("documents:open", args=[version.pk]))
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].startswith("inline")
    assert response["Content-Security-Policy"]
    assert b"".join(response.streaming_content) == PDF


@pytest.mark.parametrize(("name", "content"), [(CUT, WORD), (CUT, OLE), ("leht.html", PDF)])
def test_any_other_untyped_file_still_downloads(client, specialist, stored_untyped, name, content):
    version = stored_untyped(name, content)
    assert not file_link(version).opens_inline
    client.force_login(specialist)
    response = client.get(reverse("documents:open", args=[version.pk]))
    assert response["Location"] == reverse("documents:download", args=[version.pk])


def test_a_new_file_with_a_cut_name_opens_too(normal_matter, capture_evidence):
    assert file_link(capture_evidence(normal_matter, PDF, CUT, UNTYPED)).opens_inline


def test_a_stored_type_the_bytes_do_not_confirm_opens_nothing(normal_matter, capture_evidence):
    version = capture_evidence(normal_matter, b"<html>", CUT, "application/pdf")
    assert served_file(version) == (version.original_filename, "application/pdf")
    assert not file_link(version).opens_inline


def test_a_file_whose_name_has_an_extension_is_not_opened_to_link_to_it(
    normal_matter, capture_evidence, monkeypatch
):
    versions = [
        capture_evidence(normal_matter, PDF, "a.pdf", "application/pdf"),
        capture_evidence(normal_matter, OLE, "a.ppt", UNTYPED),
    ]

    def refuse(key):
        raise AssertionError(key)

    monkeypatch.setattr("app.documents.containers._type_in_store", refuse)
    assert [file_link(version).opens_inline for version in versions] == [True, False]


def test_a_link_to_a_file_whose_bytes_are_gone_is_a_download(stored_untyped):
    version = stored_untyped(CUT, PDF)
    evidence_storage().delete(version.storage_key)
    assert not file_link(version).opens_inline


def test_every_type_the_bytes_can_tell_has_an_extension():
    """`served_file` looks the extension up while a page is being built."""
    assert {"application/pdf", SIGNED} | OOXML_MIME_TYPES == set(_EXTENSION_TOLD_BY_BYTES)

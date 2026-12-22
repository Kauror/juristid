"""Word and Excel files that reach the evidence store without a type (DA-15, 22.12.2026)."""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command

from app.documents.containers import parsing_mime_type
from app.documents.enums import ExtractionState
from app.documents.models import DocumentVersion
from app.documents.uploads import EXTENSION_MIME_TYPES

pytestmark = pytest.mark.django_db

UNTYPED = "application/octet-stream"
DOCX = EXTENSION_MIME_TYPES[".docx"]
XLSX = EXTENSION_MIME_TYPES[".xlsx"]
ZIP = b"PK\x03\x04 office file"
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 old office file"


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


def test_a_file_already_stored_untyped_is_read_by_its_name_and_queued(
    normal_matter, capture_evidence, monkeypatch
):
    # As the eight were stored: before anything looked at the name. The column
    # is immutable, so the row cannot be made untyped afterwards.
    monkeypatch.setattr(
        "app.documents.services.recorded_mime_type", lambda *, mime_type, **_: mime_type
    )

    def settled(name):
        version = capture_evidence(normal_matter, ZIP + name.encode(), name, UNTYPED)
        DocumentVersion.objects.filter(pk=version.pk).update(
            extraction_state=ExtractionState.NOT_APPLICABLE
        )
        version.refresh_from_db()
        return version

    word, sheet, unknown = settled("a.docx"), settled("b.xlsx"), settled("c.xltm")
    assert parsing_mime_type(word) == DOCX
    assert parsing_mime_type(sheet) == XLSX
    assert parsing_mime_type(unknown) == UNTYPED

    out = io.StringIO()
    call_command("queue_newly_readable_files", stdout=out)
    assert "faile                        2" in out.getvalue()
    assert "ümbrikke (.asice/.bdoc)      0" in out.getvalue()
    digest = out.getvalue().split("nimekirja sha256")[1].split()[0]
    call_command("queue_newly_readable_files", "--apply", "--expect-sha256", digest, stdout=out)
    for version, state in (
        (word, ExtractionState.PENDING),
        (sheet, ExtractionState.PENDING),
        (unknown, ExtractionState.NOT_APPLICABLE),
    ):
        version.refresh_from_db()
        assert version.extraction_state == state

"""How many files one added file may bring to a Teema, whatever is inside what."""

from __future__ import annotations

import zipfile

import pytest

from app.documents import email_intake
from app.documents.enums import ExtractionState
from app.documents.management.commands import nightly_read_documents
from app.documents.models import Document, DocumentVersion
from tests import synthetic_corpus as corpus
from tests.test_left_out_attachments import ASICE, EML, left_out, message, package

pytestmark = pytest.mark.django_db

NESTED = "liiga palju kirju üksteise sees"


def container(files: dict[str, bytes]) -> bytes:
    return package({"mimetype": ASICE.encode(), **files}, method=zipfile.ZIP_STORED)


def pdf(name: str) -> bytes:
    """A different PDF per name: the same bytes would be stored once."""
    return corpus.government_pdf() + f"\n%{name}\n".encode()


def _read_everything() -> None:
    counts = nightly_read_documents.run(limit=200)
    assert counts["pending_left"] == 0
    assert counts["failed_files"] == 0


def _left_out_names() -> list[str]:
    named: dict[str, str] = {}
    for version in DocumentVersion.objects.filter(extraction_state=ExtractionState.DONE):
        named.update(left_out(version))
    assert set(named.values()) <= {NESTED}
    return sorted(named)


def test_containers_inside_containers_stop_at_the_depth_limit(
    normal_matter, capture_evidence, settings
) -> None:
    settings.EXTRACTION_MAX_EMAIL_DEPTH = 3
    content = container({"kõige-sees.pdf": pdf("kõige-sees")})
    for level in range(8):
        content = container(
            {f"ümbrik-{level}.asice": content, f"kiri-{level}.pdf": pdf(str(level))}
        )
    capture_evidence(normal_matter, content, "ümbrik.asice", ASICE)

    _read_everything()

    # The added container, three inside each other, and the PDF beside each of the four.
    assert Document.objects.filter(matter=normal_matter).count() == 8
    assert _left_out_names() == ["ümbrik-4.asice"]


def test_a_container_in_the_innermost_message_is_still_opened(
    normal_matter, capture_evidence, settings
) -> None:
    settings.EXTRACTION_MAX_EMAIL_DEPTH = 1
    letter = container({"kiri.pdf": pdf("kiri")})
    inner = message({"kiri.asice": letter})
    capture_evidence(normal_matter, message({"edastatud.eml": inner}), "kiri.eml", EML)

    _read_everything()

    assert Document.objects.filter(matter=normal_matter, title="kiri.pdf").exists()
    assert _left_out_names() == []


def test_one_message_brings_a_limited_number_of_files_in_all(
    normal_matter, capture_evidence, settings, monkeypatch
) -> None:
    settings.EXTRACTION_MAX_EMAIL_ATTACHMENTS = 5
    monkeypatch.setattr(email_intake, "MAX_FILES_PER_INCOMING_FILE", 8)
    outer = message(
        {
            f"kiri-{m}.eml": message({f"lisa-{m}-{n}.pdf": pdf(f"{m}-{n}") for n in range(4)})
            for m in range(4)
        }
    )
    first = capture_evidence(normal_matter, outer, "kiri.eml", EML)

    _read_everything()

    # The added message, its four messages and four of their sixteen files.
    assert Document.objects.filter(matter=normal_matter).count() == 1 + 8
    assert len(_left_out_names()) == 12

    # Another message is counted on its own.
    capture_evidence(normal_matter, message({"uus.pdf": pdf("uus")}), "teine.eml", EML)
    _read_everything()
    assert Document.objects.filter(matter=normal_matter, title="uus.pdf").exists()
    assert left_out(first) == {}

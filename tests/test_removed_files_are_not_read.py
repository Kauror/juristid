"""A file taken off its Teema is not read, so what it carried does not arrive there later."""

from __future__ import annotations

import pytest

from app.documents.enums import ExtractionState
from app.documents.extraction import orchestrator
from app.documents.extraction.orchestrator import pending_versions
from app.documents.management.commands import nightly_read_documents
from app.documents.models import Document
from app.documents.processing_health import collect
from app.documents.services import remove_document
from tests import synthetic_corpus as corpus
from tests.test_left_out_attachments import ASICE, EML, message, package

pytestmark = pytest.mark.django_db


def _mail() -> bytes:
    return message({"eelnõu.pdf": corpus.government_pdf()})


def _container() -> bytes:
    import zipfile

    return package(
        {"mimetype": ASICE.encode(), "kiri.pdf": corpus.government_pdf()},
        method=zipfile.ZIP_STORED,
    )


def _live(matter) -> list[str]:
    return list(
        Document.objects.filter(matter=matter, removed_at__isnull=True).values_list(
            "title", flat=True
        )
    )


@pytest.mark.parametrize(
    ("content", "name", "mime_type"),
    [(_mail, "kiri.eml", EML), (_container, "kiri.asice", ASICE)],
)
def test_the_night_leaves_a_removed_file_alone(
    content, name, mime_type, normal_matter, capture_evidence, specialist
) -> None:
    version = capture_evidence(normal_matter, content(), name, mime_type)
    remove_document(document=version.document, actor=specialist)

    counts = nightly_read_documents.run(limit=10)

    assert counts["pending_before"] == 0
    assert _live(normal_matter) == []
    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.PENDING
    health = collect()
    assert health.counts["PENDING"] == 0
    assert health.oldest_waiting_age is None


def test_a_file_put_back_is_read(normal_matter, capture_evidence, specialist) -> None:
    version = capture_evidence(normal_matter, _mail(), "kiri.eml", EML)
    remove_document(document=version.document, actor=specialist)
    Document.objects.filter(pk=version.document_id).update(removed_at=None, removed_by=None)

    assert version.pk in {row.pk for row in pending_versions()}


def test_a_file_removed_while_it_is_read_adds_nothing(
    normal_matter, capture_evidence, specialist, monkeypatch
) -> None:
    version = capture_evidence(normal_matter, _mail(), "kiri.eml", EML)
    read = orchestrator.parse_source

    def removed_meanwhile(**kwargs):
        outcome = read(**kwargs)
        remove_document(document=version.document, actor=specialist)
        return outcome

    monkeypatch.setattr(orchestrator, "parse_source", removed_meanwhile)

    nightly_read_documents.run(limit=10)

    assert _live(normal_matter) == []
    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.PENDING

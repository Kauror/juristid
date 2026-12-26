"""A stored file the disk cannot hand over fails alone; the files behind it are read."""

from __future__ import annotations

import pytest
from django.core.files.storage import FileSystemStorage

from app.documents.enums import ExtractionState
from app.documents.extraction import isolation, orchestrator
from app.documents.management.commands import nightly_read_documents
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

PDF = "application/pdf"


def test_a_disk_error_is_that_files_failure(normal_matter, capture_evidence, monkeypatch) -> None:
    broken = capture_evidence(normal_matter, corpus.government_pdf(), "katki.pdf", PDF)
    sound = capture_evidence(normal_matter, corpus.government_pdf() + b"\n%2\n", "terve.pdf", PDF)
    read = orchestrator._read_evidence

    def disk(version):
        if version.pk == broken.pk:
            raise OSError(5, "Input/output error")
        return read(version)

    monkeypatch.setattr(orchestrator, "_read_evidence", disk)

    counts = nightly_read_documents.run(limit=10)

    assert counts["status"] == "ok"
    assert (counts["done"], counts["failed_files"]) == (1, 1)
    broken.refresh_from_db()
    sound.refresh_from_db()
    assert broken.extraction_state == ExtractionState.FAILED
    assert broken.derivatives.get().error_code == "evidence_unreadable"
    assert sound.extraction_state == ExtractionState.DONE


@pytest.mark.parametrize("error", [OSError(107, "not connected"), FileNotFoundError(2, "gone")])
def test_a_store_that_is_down_stops_the_run_and_fails_no_file(
    normal_matter, capture_evidence, monkeypatch, error
) -> None:
    versions = [
        capture_evidence(normal_matter, corpus.government_pdf() + tail, f"{at}.pdf", PDF)
        for at, tail in enumerate((b"\n%1\n", b"\n%2\n", b"\n%3\n"))
    ]

    def down(self, *args, **kwargs):
        raise error

    monkeypatch.setattr(FileSystemStorage, "_open", down)

    counts = nightly_read_documents.run(limit=10)

    assert (counts["status"], counts["read"], counts["failed_files"]) == ("failed", 0, 0)
    assert counts["pending_left"] == len(versions)
    for version in versions:
        version.refresh_from_db()
        assert version.extraction_state == ExtractionState.PENDING
        assert not version.derivatives.exists()


def test_an_error_that_is_not_the_stores_is_not_recorded_on_the_file(
    normal_matter, capture_evidence, monkeypatch
) -> None:
    version = capture_evidence(normal_matter, corpus.government_pdf(), "kiri.pdf", PDF)

    def reader(*args, **kwargs):
        raise isolation.ParserUnavailable("could not start a parser child") from OSError(12, "mem")

    monkeypatch.setattr(orchestrator, "parse_isolated", reader)

    counts = nightly_read_documents.run(limit=10)

    assert (counts["stopped"], counts["failed_files"]) == ("parser_unavailable", 0)
    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.PENDING

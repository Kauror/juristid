"""A stored file the disk cannot hand over fails alone; the files behind it are read."""

from __future__ import annotations

import pytest

from app.documents.enums import ExtractionState
from app.documents.extraction import orchestrator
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

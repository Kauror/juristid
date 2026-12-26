"""A rebuild stops at once when the file reader is unavailable, and queues nothing."""

from __future__ import annotations

import io

import pytest
from django.core.management import CommandError, call_command

from app.documents.enums import DerivativeStatus, ExtractionState
from app.documents.extraction import orchestrator
from app.documents.extraction.isolation import ParserUnavailable
from app.documents.extraction.orchestrator import pending_versions
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

PDF = "application/pdf"


@pytest.fixture
def read_versions(normal_matter, capture_evidence):
    versions = [
        capture_evidence(normal_matter, corpus.government_pdf(), f"kiri-{i}.pdf", PDF)
        for i in range(3)
    ]
    for version in versions:
        claimed = orchestrator.claim_version(version.pk)
        assert claimed is not None
        orchestrator.extract_document_version(claimed)
        version.refresh_from_db()
        assert version.extraction_state == ExtractionState.DONE
    return versions


def test_the_run_stops_and_every_version_keeps_its_state(read_versions, monkeypatch) -> None:
    calls = []

    def down(*args, **kwargs):
        calls.append(1)
        raise ParserUnavailable("parser service did not answer")

    monkeypatch.setattr(orchestrator, "parse_isolated", down)
    kept = read_versions[0]
    type(kept).objects.update(extraction_note="varasem märkus")

    with pytest.raises(CommandError, match="not available"):
        call_command("rebuild_document_derivatives", "--all", stdout=io.StringIO())

    assert len(calls) == 1
    assert not pending_versions().exists()
    for version in read_versions:
        version.refresh_from_db()
        assert version.extraction_state == ExtractionState.DONE
        assert version.extraction_note == "varasem märkus"
        assert version.extraction_claimed_at is None
        assert version.derivatives.filter(status=DerivativeStatus.ACTIVE).exists()

"""The nightly reader takes small files before large ones, so a long scan holds nobody up."""

from __future__ import annotations

import pytest

from app.documents.extraction import orchestrator
from app.documents.management.commands import nightly_read_documents as step
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

PDF = "application/pdf"


def test_an_older_large_file_waits_for_the_smaller_ones(
    normal_matter, capture_evidence, monkeypatch
) -> None:
    # The first is the oldest and the largest: a longer text makes a larger file.
    versions = [
        capture_evidence(
            normal_matter, corpus.text_pdf(["Tekst " * words]), f"kiri-{words}.pdf", PDF
        )
        for words in (900, 300, 30)
    ]
    assert versions[0].size_bytes > versions[1].size_bytes > versions[2].size_bytes
    order = []
    read = orchestrator.extract_document_version

    def recorded(version, **limits):
        order.append(version.pk)
        return read(version, **limits)

    monkeypatch.setattr(orchestrator, "extract_document_version", recorded)
    counts = step.run(limit=0)
    assert counts["stopped"] == step.EMPTY
    mine = [version.pk for version in versions]
    assert [pk for pk in order if pk in mine] == mine[::-1]

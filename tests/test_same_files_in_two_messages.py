"""Two messages carrying the same files wait for each other in one order."""

from __future__ import annotations

import pytest

from app.documents import email_intake
from app.documents.extraction.base import ParsedAttachment
from tests import synthetic_corpus as corpus
from tests.test_left_out_attachments import EML

pytestmark = pytest.mark.django_db


def test_the_locks_are_taken_in_one_order(normal_matter, capture_evidence, monkeypatch) -> None:
    files = tuple(
        ParsedAttachment(
            content=corpus.government_pdf() + f"\n%{n}\n".encode(),
            filename=f"lisa-{n}.pdf",
            mime_type="application/pdf",
        )
        for n in range(5)
    )
    taken: list[list[str]] = []
    take = email_intake._serialise_same_bytes

    def recorded(*, matter_id, sha256):
        taken[-1].append(sha256)
        take(matter_id=matter_id, sha256=sha256)

    monkeypatch.setattr(email_intake, "_serialise_same_bytes", recorded)

    for name, attachments in (("a.eml", files), ("b.eml", files[::-1])):
        parent = capture_evidence(normal_matter, corpus.consultation_eml(), name, EML)
        taken.append([])
        email_intake.register_email_attachments(parent_version=parent, attachments=attachments)

    first, second = taken
    assert len(first) == 5
    assert first == second

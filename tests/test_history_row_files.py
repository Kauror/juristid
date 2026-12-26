"""Which files a history row lists: every sent file, and each file once."""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from app.documents.models import Document
from app.documents.services import add_version_on_open_matter
from app.matters.removal import remove_matter_record
from app.matters.timeline import OPINION_SENT_FILE, matter_timeline
from app.matters.workspace import (
    add_matter_koda_opinion,
    add_matter_other,
    add_procedural_development,
)
from tests import factories

pytestmark = pytest.mark.django_db


def _pdf(name: str) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, f"%PDF-1.4 {name}".encode(), content_type="application/pdf")


@pytest.fixture
def matter(specialist):
    return factories.MatterFactory(owner=specialist, stage=None)


def _rows(matter, user):
    return matter_timeline(matter=matter, user=user)[0]


def test_an_opinion_sent_as_several_files_lists_them_all_on_its_row(
    matter, specialist, organisation
):
    add_matter_koda_opinion(
        matter=matter,
        author=specialist,
        uploads=[_pdf("Arvamus.pdf"), _pdf("Lisa 1.pdf"), _pdf("Lisa 2.pdf")],
        recipients=[organisation],
        sent_on=timezone.localdate(),
    )

    rows = _rows(matter, specialist)

    (sent,) = [row for row in rows if row.submission is not None]
    assert [file.label for file in sent.files] == ["Arvamus.pdf", "Lisa 1.pdf", "Lisa 2.pdf"]
    assert {file.kind for file in sent.files} == {OPINION_SENT_FILE}
    # And on no other row: one act, one line.
    assert not [row for row in rows if row is not sent and row.files]


def test_a_removed_notes_file_still_says_when_it_arrived(matter, specialist):
    development = add_procedural_development(
        matter=matter, author=specialist, title="Koosolek", uploads=[_pdf("Protokoll.pdf")]
    ).record
    remove_matter_record(
        matter_id=matter.pk, kind_key="marge", record_id=development.pk, actor=specialist
    )

    rows = _rows(matter, specialist)

    assert [file.label for row in rows for file in row.files] == ["Protokoll.pdf"]


@pytest.mark.parametrize("kind", ["muu", "marge"])
def test_a_notes_file_with_a_new_version_is_listed_once(matter, specialist, kind):
    if kind == "muu":
        add_matter_other(
            matter=matter,
            author=specialist,
            description="Mustand tuli.",
            occurred_on=timezone.localdate(),
            uploads=[_pdf("Mustand.pdf")],
        )
    else:
        add_procedural_development(
            matter=matter, author=specialist, title="Mustand", uploads=[_pdf("Mustand.pdf")]
        )
    document = Document.objects.get(matter=matter)
    add_version_on_open_matter(
        document=document,
        content=b"%PDF-1.4 teine",
        original_filename="Mustand.pdf",
        mime_type="application/pdf",
        uploaded_by=specialist,
    )
    document.refresh_from_db()

    rows = _rows(matter, specialist)
    (row,) = [row for row in rows if row.entry or row.record]

    assert [file.label for file in row.files] == ["Mustand.pdf"]
    assert str(document.current_version_id) in row.files[0].url

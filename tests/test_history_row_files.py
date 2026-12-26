"""Which files a history row lists: every sent file, and each file once."""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from app.matters.timeline import OPINION_SENT_FILE, matter_timeline
from app.matters.workspace import add_matter_koda_opinion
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

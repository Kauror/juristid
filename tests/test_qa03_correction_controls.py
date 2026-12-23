"""QA-03 / R10-01, R22-06: the corrections that exist, where the record is seen.

- A Töövõit row in Tegevused links the page that already corrects one
  (`intelligence:edit_work_victory`), beside copy and ✕.
- A deleted opinion is not on the «Koja arvamus» card, on its file's «Seotud
  kirje» line, in «Saadetud arvamused» or in search (KO 22.12.2026); its file stays.

Every record is synthetic.
"""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from app.documents.models import Document
from app.intelligence.models import WorkVictoryStatus
from app.matters.recent_activity import build_recent_activity
from app.matters.website_overview_services import plan_website_overview
from app.related_materials.selectors import background_materials
from app.related_materials.services import add_background_submission
from app.search.indexing import rebuild_all
from app.search.models import SearchSourceKind
from app.search.services import search
from app.submissions.links import linked_submissions_by_overview
from app.submissions.opinions import opinion_rail
from app.submissions.services import (
    set_submission_website_overviews,
    void_mistaken_registration,
)
from app.submissions.workspace import SentFilters, sent_queryset
from tests import factories
from tests.test_arvamused_under_teemad import sent_submission

pytestmark = pytest.mark.django_db


def test_a_toovoit_row_offers_its_existing_correction(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    record = factories.WorkVictoryFactory(
        matter=matter,
        status=WorkVictoryStatus.CONFIRMED,
        confirmed_at=timezone.now(),
        period_date=timezone.localdate(),
        period_end=timezone.localdate(),
    )
    client.force_login(specialist)

    html = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()

    edit = reverse(
        "intelligence:edit_work_victory", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )
    assert f'href="{edit}"' in html
    assert 'aria-label="Muuda töövõitu:' in html


def test_a_deleted_opinion_is_named_nowhere(specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist)
    evidence = capture_evidence(
        matter,
        b"%PDF-1.4 synthetic",
        "kiri.pdf",
        "application/pdf",
        role="KODA_SUBMISSION_FINAL",
    )
    opinion = sent_submission(matter, evidence=evidence, title="Kustutatav arvamus")

    rebuild_all()

    def found():
        return [
            row
            for row in search(query="Kustutatav", user=specialist)
            if row.source_kind == SearchSourceKind.SUBMISSION
        ]

    everything = SentFilters(status="KOIK")
    assert len(opinion_rail(matter, viewer=specialist)) == 1
    assert found()
    assert list(sent_queryset(specialist, everything)) == [opinion]

    void_mistaken_registration(submission=opinion, actor=specialist)

    assert opinion_rail(matter, viewer=specialist) == []
    assert not found()
    assert list(sent_queryset(specialist, everything)) == []
    assert Document.objects.visible_to(specialist).filter(pk=evidence.document_id).exists()


def test_a_deleted_opinion_leaves_tegevused_and_viimased_tegevused(
    client, specialist, capture_evidence
):
    """Neither list falls back to the send's own event and shows it as sent."""
    matter = factories.MatterFactory(owner=specialist)
    evidence = capture_evidence(matter, b"%PDF-1.4 synthetic", "kiri.pdf", "application/pdf")
    opinion = sent_submission(matter, evidence=evidence, title="Kustutatav arvamus")
    client.force_login(specialist)

    def tegevused():
        page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
        return f'id="koja-arvamus-{opinion.pk}' in page.content.decode()

    def viimased():
        rows = build_recent_activity(specialist, specialist).rows
        return [row for row in rows if "Kustutatav arvamus" in row.detail]

    assert tegevused()
    assert viimased()

    void_mistaken_registration(submission=opinion, actor=specialist)

    assert not tegevused()
    assert not viimased()


def test_a_deleted_opinion_leaves_write_ups_and_background(specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist)
    other = factories.MatterFactory(owner=specialist)
    evidence = capture_evidence(matter, b"%PDF-1.4 synthetic", "kiri.pdf", "application/pdf")
    opinion = sent_submission(matter, evidence=evidence, title="Kustutatav arvamus")
    overview = plan_website_overview(matter=matter, actor=specialist)
    set_submission_website_overviews(submission=opinion, overviews=[overview], actor=specialist)
    add_background_submission(matter=other, submission=opinion, actor=specialist)
    assert linked_submissions_by_overview(matter, user=specialist)
    assert background_materials(other, viewer=specialist)

    void_mistaken_registration(submission=opinion, actor=specialist)

    assert not linked_submissions_by_overview(matter, user=specialist)
    assert not background_materials(other, viewer=specialist)


def test_a_standing_opinion_is_on_the_card(specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist)
    evidence = capture_evidence(matter, b"%PDF-1.4 synthetic", "arvamus.pdf", "application/pdf")
    sent_submission(matter, evidence=evidence, title="Arvamus")

    (line,) = opinion_rail(matter, viewer=specialist)
    assert line.sent_on is not None

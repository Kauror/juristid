"""QA-03 / R10-01, R22-06: the corrections that exist, where the record is seen.

- A Töövõit row in Tegevused links the page that already corrects one
  (`intelligence:edit_work_victory`), beside copy and ✕.
- The evidence of an opinion marked «Registreeriti ekslikult» stays under
  «Koja arvamus» — evidence is immutable — and its line says it never went,
  instead of standing bare. Withdrawn and voided stay distinct.

Every record is synthetic.
"""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from app.intelligence.models import WorkVictoryStatus
from app.submissions.opinions import opinion_rail
from app.submissions.services import void_mistaken_registration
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


def test_a_voided_opinions_file_says_it_never_went(specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist)
    evidence = capture_evidence(
        matter,
        b"%PDF-1.4 synthetic",
        "ekslik.pdf",
        "application/pdf",
        role="KODA_SUBMISSION_FINAL",
    )
    opinion = sent_submission(matter, evidence=evidence, title="Ekslik arvamus")

    void_mistaken_registration(submission=opinion, actor=specialist, reason="Vale teema.")

    lines = opinion_rail(matter, viewer=specialist)
    assert [(line.document.pk, line.in_error, line.sent_on) for line in lines] == [
        (evidence.document_id, True, None)
    ]


def test_a_standing_opinion_is_not_marked(specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist)
    evidence = capture_evidence(matter, b"%PDF-1.4 synthetic", "arvamus.pdf", "application/pdf")
    sent_submission(matter, evidence=evidence, title="Arvamus")

    (line,) = opinion_rail(matter, viewer=specialist)
    assert line.in_error is False and line.sent_on is not None

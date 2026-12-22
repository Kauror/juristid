"""The right column follows what was just saved, and says the Menetlusliik.

Owner, 22.12.2026 (UI test P3-017, P1-037).
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.submissions.services import sent_opinion_revision
from app.workflow.enums import Track
from tests import factories

pytestmark = pytest.mark.django_db


def test_an_edited_opinion_moves_the_card_and_the_header_with_its_row(
    client, normal_matter, specialist, organisation, capture_evidence
):
    from tests.test_correction_round_polish import _sent

    submission = _sent(normal_matter, specialist, organisation, capture_evidence)
    client.force_login(specialist)
    day = timezone.localdate(submission.sent_at) - dt.timedelta(days=1)

    response = client.post(
        reverse(
            "matters:update_sent_opinion",
            kwargs={"pk": normal_matter.pk, "submission_id": submission.pk},
        ),
        {
            "sent_on": f"{day.day}.{day.month}.{day.year}",
            "kind": submission.kind,
            "summary": submission.summary,
            "recipients": [str(organisation.pk)],
            "revision": sent_opinion_revision(submission),
        },
        HTTP_HX_REQUEST="true",
    )

    body = response.content.decode()
    assert response.status_code == 200, body
    card = body.split('id="koja-arvamus" hx-swap-oob="true"')[1].split("</div>\n")[0]
    assert f'datetime="{day.isoformat()}"' in card
    assert 'id="teema-pais" hx-swap-oob="true"' in body


def test_the_right_column_says_the_menetlusliik_when_there_is_one(client, specialist):
    client.force_login(specialist)
    filled = factories.MatterFactory(owner=specialist, track=Track.EU_INITIATIVE)
    empty = factories.MatterFactory(owner=specialist, track="")

    def rail(matter):
        page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
        return page.content.decode().split('id="teema-andmed"')[1].split("</aside>")[0]

    assert "ELi algatus" in rail(filled)
    assert "Menetlusliik" not in rail(empty)

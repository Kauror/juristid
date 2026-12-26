"""One rule for a wrong date, whichever form it is typed into."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.dates import format_estonian_date
from app.matters.date_order import DEADLINE_TOO_FAR, RECEIVED_IN_FUTURE
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.matter_create_forms import IncomingIntakeForm
from app.matters.matter_edit_services import matter_revision_token
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import deadline_revision, request_response_deadline
from tests import factories

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


@pytest.fixture
def matter(specialist):
    return factories.MatterFactory(owner=specialist, title="Kuupäevade proov", track="")


def _tomorrow() -> str:
    return format_estonian_date(timezone.localdate() + timedelta(days=1))


def _requested(matter, actor) -> date:
    day = timezone.localdate() + timedelta(days=5)
    request_response_deadline(matter=matter, deadline=day, actor=actor)
    matter.refresh_from_db()
    return day


def _edit(matter, **answers):
    return {
        "revision": matter_revision_token(matter),
        "title": matter.title,
        "brief_summary": "",
        "owner": str(matter.owner_id),
        "received_date": "",
        "response_deadline": "",
        "policy_area_other": "",
        "legal_instrument_other": "",
        "sender_name": "",
        "menetlus-url": "",
        "menetlus-label": "",
        "menetlus-revision": "",
        **answers,
    }


def test_an_impossible_answer_day_on_the_edit_page_is_refused(signed_in, matter, specialist):
    day = _requested(matter, specialist)
    url = reverse("matters:matter_edit", kwargs={"pk": matter.pk})
    answers = _edit(
        matter,
        response_deadline=format_estonian_date(day + timedelta(days=10)),
        change=ResponseDeadlineChange.REPLACED.value,
        previous_outcome=ResponseDeadlineOutcome.ANSWERED.value,
        previous_answer_kind=ResponseAnswerKind.ORAL.value,
        previous_note="Koosolekul.",
        previous_answered_on="31.02.2026",
    )

    refused = signed_in.post(url, answers)

    assert refused.status_code == 400
    matter.refresh_from_db()
    assert matter.response_deadline == day
    assert not MatterResponseDeadline.objects.filter(
        matter=matter, answered_on__isnull=False
    ).exists()

    # An empty box still means today, as its label says.
    assert signed_in.post(url, {**answers, "previous_answered_on": ""}).status_code == 302
    ended = MatterResponseDeadline.objects.get(matter=matter, answered_on__isnull=False)
    assert ended.answered_on == timezone.localdate()


def test_the_header_refuses_an_arrival_still_to_come(signed_in, matter):
    response = signed_in.post(
        reverse("matters:update_field", kwargs={"pk": matter.pk, "field": "received_date"}),
        {"received_date": _tomorrow()},
        headers=HTMX,
    )

    assert response.status_code == 400
    assert RECEIVED_IN_FUTURE in response.content.decode()
    matter.refresh_from_db()
    assert matter.received_date is None


def test_the_header_refuses_a_deadline_decades_away(signed_in, matter):
    response = signed_in.post(
        reverse("matters:response_deadline", kwargs={"pk": matter.pk}),
        {
            "tegevus": "muuda",
            "revision": deadline_revision(matter),
            "response_deadline": "01.06.2099",
        },
        headers=HTMX,
    )

    assert response.status_code == 400
    assert DEADLINE_TOO_FAR in response.content.decode()
    matter.refresh_from_db()
    assert matter.response_deadline is None


def test_the_add_panel_refuses_a_deadline_decades_away(signed_in, matter):
    response = signed_in.post(
        reverse("matters:add_response_deadline", kwargs={"pk": matter.pk}),
        {"revision": deadline_revision(matter), "response_deadline_date": "01.06.2099"},
        headers=HTMX,
    )

    assert response.status_code == 400
    assert DEADLINE_TOO_FAR in response.content.decode()
    matter.refresh_from_db()
    assert matter.response_deadline is None


def test_the_arrivals_form_refuses_both(specialist):
    form = IncomingIntakeForm(
        {"received_date": _tomorrow(), "response_deadline": "01.06.2099"}, viewer=specialist
    )

    assert not form.is_valid()
    assert form.errors["received_date"] == [RECEIVED_IN_FUTURE]
    assert form.errors["response_deadline"] == [DEADLINE_TOO_FAR]

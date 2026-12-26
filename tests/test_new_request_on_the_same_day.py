"""«Uus arvamuse küsimine» that falls due on the day already recorded is still a new request."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.enums import ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import change_response_deadline, deadline_revision
from tests import factories

pytestmark = pytest.mark.django_db


def _change(matter, actor, **choice):
    return change_response_deadline(
        matter=matter,
        deadline=matter.response_deadline,
        actor=actor,
        expected_revision=deadline_revision(matter),
        **choice,
    )


def test_the_new_request_is_recorded_and_the_old_one_ended(specialist) -> None:
    day = timezone.localdate() + timedelta(days=9)
    asked = timezone.now() - timedelta(days=20)
    matter = factories.MatterFactory(
        owner=specialist, response_deadline=day, response_requested_at=asked
    )

    _change(
        matter,
        specialist,
        change=ResponseDeadlineChange.REPLACED,
        previous_outcome=ResponseDeadlineOutcome.SUPERSEDED,
    )

    matter.refresh_from_db()
    assert matter.response_deadline == day
    assert matter.response_requested_at > asked
    ended = MatterResponseDeadline.objects.get(matter=matter)
    assert ended.outcome == ResponseDeadlineOutcome.SUPERSEDED
    assert ended.next_deadline == day


@pytest.mark.parametrize("change", ["", ResponseDeadlineChange.MOVED])
def test_the_same_date_without_a_new_request_changes_nothing(specialist, change) -> None:
    asked = timezone.now() - timedelta(days=20)
    matter = factories.MatterFactory(
        owner=specialist,
        response_deadline=timezone.localdate() + timedelta(days=9),
        response_requested_at=asked,
    )

    _change(matter, specialist, change=change)

    matter.refresh_from_db()
    assert matter.response_requested_at == asked
    assert not MatterResponseDeadline.objects.filter(matter=matter).exists()

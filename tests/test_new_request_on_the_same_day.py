"""«Uus arvamuse küsimine» that falls due on the day already recorded is still a new request."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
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


def _requested(owner):
    return factories.MatterFactory(
        owner=owner,
        response_deadline=timezone.localdate() + timedelta(days=9),
        response_requested_at=timezone.now() - timedelta(days=20),
    )


def _typed(day) -> str:
    return f"{day.day}.{day.month}.{day.year}"


def test_the_same_form_sent_twice_records_one_request(client, specialist) -> None:
    """A double press, or a second tab opened before the first save."""
    matter = _requested(specialist)
    client.force_login(specialist)
    form = {
        "tegevus": "muuda",
        "revision": deadline_revision(matter),
        "response_deadline": _typed(matter.response_deadline),
        "change": ResponseDeadlineChange.REPLACED,
        "previous_outcome": ResponseDeadlineOutcome.SUPERSEDED,
    }
    url = reverse("matters:response_deadline", kwargs={"pk": matter.pk})

    assert client.post(url, form).status_code == 200
    matter.refresh_from_db()
    recorded = matter.response_requested_at
    assert client.post(url, form).status_code == 400

    matter.refresh_from_db()
    assert matter.response_requested_at == recorded
    assert MatterResponseDeadline.objects.filter(matter=matter).count() == 1


def test_an_untouched_form_never_asks_for_a_new_request(client, specialist) -> None:
    matter = _requested(specialist)
    client.force_login(specialist)
    for name in ("matters:matter_detail", "matters:matter_edit"):
        body = client.get(reverse(name, kwargs={"pk": matter.pk})).content.decode()
        choices = [
            tag.split(">")[0]
            for tag in body.split("<input")
            if 'value="REPLACED"' in tag.split(">")[0]
        ]
        assert choices, name
        assert not any("checked" in tag for tag in choices), name


def test_the_edit_page_sent_twice_records_one_request(client, specialist) -> None:
    from tests.test_edit_two_people import _opened

    matter = _requested(specialist)
    client.force_login(specialist)
    page = {
        **_opened(client, matter),
        "change": ResponseDeadlineChange.REPLACED,
        "previous_outcome": ResponseDeadlineOutcome.SUPERSEDED,
    }
    url = reverse("matters:matter_edit", kwargs={"pk": matter.pk})

    assert client.post(url, page).status_code == 302
    assert MatterResponseDeadline.objects.filter(matter=matter).count() == 1
    assert client.post(url, page).status_code == 302

    assert MatterResponseDeadline.objects.filter(matter=matter).count() == 1


def test_a_date_moved_on_a_page_opened_before_the_new_request_is_asked_about(
    client, specialist
) -> None:
    from tests.test_edit_two_people import _opened

    matter = _requested(specialist)
    client.force_login(specialist)
    page = _opened(client, matter)
    _change(
        matter,
        specialist,
        change=ResponseDeadlineChange.REPLACED,
        previous_outcome=ResponseDeadlineOutcome.SUPERSEDED,
    )
    day = matter.response_deadline
    page |= {
        "response_deadline": _typed(day + timedelta(days=5)),
        "change": ResponseDeadlineChange.MOVED,
    }

    assert (
        client.post(reverse("matters:matter_edit", kwargs={"pk": matter.pk}), page).status_code
        == 409
    )

    matter.refresh_from_db()
    assert matter.response_deadline == day

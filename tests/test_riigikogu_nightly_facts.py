"""What a night could not read is not taken for a fact (ADR 0224–0228)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.register_watch.sources.http import FetchError
from app.riigikogu import agendas, amendments, invitations, responses
from app.riigikogu.enums import AgendaState, DeadlineKind, FactState, ResponseCheck
from app.riigikogu.models import CommitteeAgendaItem, ExternalDeadline, Invitation
from tests.test_riigikogu_programme import (
    AGENDA_ITEM,
    BILL,
    KODA_AMONG,
    LETTER_HTML,
    _agenda,
    api,  # noqa: F401  (the fixture)
    bill_row,
    discover,
    with_letter,
)

pytestmark = pytest.mark.django_db

TODAY = dt.date(2026, 11, 24)


def _search(*rows: dict) -> dict:
    return {"_embedded": {"content": list(rows)}, "page": {"totalPages": 1}}


@pytest.mark.parametrize("moved_to", ["2027-02-10T17:15:00", None])
def test_an_amendment_date_that_left_the_window_is_read_again(api, moved_to):  # noqa: F811
    api.json["/api/volumes/drafts"] = _search(bill_row(amendmentsDeadline="2026-12-02T17:15:00"))
    amendments.read_window(today=TODAY)
    api.json["/api/volumes/drafts"] = _search()
    api.json[f"/api/volumes/drafts/{BILL}"] = bill_row(amendmentsDeadline=moved_to)

    assert amendments.read_window(today=TODAY).deadlines_moved == 1

    active = ExternalDeadline.objects.filter(kind=DeadlineKind.AMENDMENTS, state=FactState.ACTIVE)
    days = [dt.date(2027, 2, 10)] if moved_to else []
    assert list(active.values_list("due_on", flat=True)) == days


def test_an_answer_is_not_doubted_when_the_bill_could_not_be_read(api):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    discover()
    api.fail[f"/api/volumes/drafts/{BILL}"] = FetchError("vastas 503", status=503)

    counts = responses.check(today=dt.date(2026, 12, 1))

    assert (counts.checked, len(counts.errors)) == (0, 1)
    assert Invitation.objects.get().response != ResponseCheck.NEEDS_CHECK


def test_an_empty_calendar_cancels_no_sitting(api):  # noqa: F811
    now = timezone.make_aware(dt.datetime(2026, 11, 24, 3, 0))
    window = {"start": TODAY, "end": dt.date(2026, 12, 8), "now": now}
    api.json["/api/events"] = []
    agendas.read_window(**window)  # nothing expected: a recess
    _agenda(api, "2026-11-26T10:00:00")
    agendas.read_window(**window)
    api.json["/api/events"] = []
    for _night in range(2):
        with pytest.raises(FetchError):
            agendas.read_window(**window)

    item = CommitteeAgendaItem.objects.get(uuid=AGENDA_ITEM)
    assert item.state != AgendaState.CANCELLED


def test_a_confirmed_date_stands_until_the_letters_text_changes(api, specialist):  # noqa: F811
    vague = LETTER_HTML.replace(b"24.11.26", b"reedeks")
    with_letter(api, parties=KODA_AMONG, html=vague)
    discover()
    day = dt.date(2026, 11, 27)
    invitations.confirm_date(Invitation.objects.get(), actor=specialist, day=day)

    with_letter(api, parties=f"{KODA_AMONG}, Notarite Koda", html=vague)
    discover()
    assert invitations.current_opinion_date(Invitation.objects.get()).due_on == day

    with_letter(api, parties=KODA_AMONG, html=LETTER_HTML)
    discover()
    current = invitations.current_opinion_date(Invitation.objects.get())
    assert current.due_on == dt.date(2026, 11, 24)

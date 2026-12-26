"""What a night could not read is not taken for a fact (ADR 0224–0228)."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from django.utils import timezone

from app.register_watch.sources.http import FetchError
from app.riigikogu import agendas, amendments, cycle, invitations, responses
from app.riigikogu.enums import (
    AgendaState,
    DeadlineKind,
    FactState,
    ResponseCheck,
    RunStatus,
    Stage,
)
from app.riigikogu.models import Bill, CommitteeAgendaItem, ExternalDeadline, Invitation, StageRun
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


def test_only_so_many_stored_amendment_dates_are_asked_about(api, monkeypatch):  # noqa: F811
    bills = [
        Bill.objects.create(
            uuid=uuid.UUID(int=n),
            mark=n,
            type_code="SE",
            membership=15,
            title="X",
            fetched_at=timezone.now() - dt.timedelta(days=n),
        )
        for n in range(1, 6)
    ]
    far = TODAY + dt.timedelta(days=amendments.AHEAD_DAYS + 1)
    for bill in bills:
        due = far if bill.mark == 5 else TODAY + dt.timedelta(days=3)
        ExternalDeadline.objects.create(
            bill=bill, kind=DeadlineKind.AMENDMENTS, due_on=due, extraction="STRUCTURED"
        )
    asked: list[int] = []

    def read(key, budget=None):
        asked.append(uuid.UUID(str(key)).int)
        raise FetchError("vastas 503")

    monkeypatch.setattr(amendments, "REREAD_MOST", 2)
    monkeypatch.setattr(amendments.bills, "read", read)
    api.json["/api/volumes/drafts"] = _search()
    amendments.read_window(today=TODAY)
    # The fifth's date is past the window; of the rest, the longest unread first.
    assert asked == [4, 3]


def _agenda_night(day: int) -> StageRun:
    """The agenda stage as the nightly cycle runs and records it."""
    now = timezone.make_aware(dt.datetime(2026, 11, day, 3, 0))
    today = now.date()
    step = cycle.Step(
        Stage.AGENDAS,
        (today, today + dt.timedelta(days=14)),
        lambda budget: agendas.read_window(
            start=today, end=today + dt.timedelta(days=14), budget=budget, now=now
        ),
    )
    run = cycle._run_step(uuid.uuid4(), step)
    StageRun.objects.filter(pk=run.pk).update(started_at=now)
    return run


def test_an_empty_calendar_is_believed_only_night_after_night(api):  # noqa: F811
    def state():
        return CommitteeAgendaItem.objects.get(uuid=AGENDA_ITEM).state

    api.json["/api/events"] = []
    assert _agenda_night(20).status == RunStatus.SUCCEEDED  # nothing expected: a recess
    _agenda(api, "2026-11-30T10:00:00")
    _agenda_night(21)
    api.json["/api/events"] = []
    # Twice in one night is one night.
    assert [_agenda_night(day).status for day in (22, 22, 23)] == [RunStatus.FAILED] * 3
    assert state() != AgendaState.CANCELLED

    assert _agenda_night(24).status == RunStatus.SUCCEEDED
    assert state() == AgendaState.CANCELLED
    assert _agenda_night(25).status == RunStatus.SUCCEEDED

    _agenda(api, "2026-11-30T10:00:00")
    _agenda_night(26)
    assert state() == AgendaState.SCHEDULED
    api.json["/api/events"] = []
    assert _agenda_night(27).status == RunStatus.FAILED  # counted from the start again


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

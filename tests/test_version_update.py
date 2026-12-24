"""An offered version, a request for it, and what the updater may do to them (docs/adr/0275)."""

from __future__ import annotations

import datetime as dt
import io
import json
import re
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.core.errors import DomainError
from app.core.nightly_schedule import TALLINN
from app.version_update import reports, requests
from app.version_update.models import NEXT, State, UpdateRequest, UpdaterReport
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

FINGERPRINT = "a" * 64


def offered(**change: Any) -> dict[str, Any]:
    return {
        "sequence": 7,
        "fingerprint": FINGERPRINT,
        "version": "r201",
        "published_at": "2026-12-24T09:32:00Z",
        "urgent": False,
        "is_return": False,
        "night_allowed": True,
        "needs_host_files": False,
        "changes": ["Otsing leiab ka lühendi järgi."],
        **change,
    }


def report(offer: dict[str, Any] | None = None, **change: Any) -> dict[str, Any]:
    return {
        "running": {"version": "r200", "installed_at": "2026-12-20T02:41:00+02:00"},
        "contact_at": "2026-12-24T09:45:00Z",
        "night_from": "02:30",
        "night_until": "05:00",
        "offer": offer,
        **change,
    }


def command(*args: str) -> str:
    out = io.StringIO()
    call_command("version_update", *args, stdout=out)
    return out.getvalue().strip()


def ask(when: str = "NOW", sequence: int = 7, fingerprint: str = FINGERPRINT) -> Any:
    return requests.ask(actor=UserFactory(), sequence=sequence, fingerprint=fingerprint, when=when)


@pytest.fixture
def offer():
    reports.receive(report(offered()))


def in_state(state: str) -> UpdateRequest:
    """A request that came to ``state`` by the allowed steps."""
    item = ask()
    assert item is not None
    for step in {
        State.PENDING: [],
        State.INSTALLED: [State.STARTED, State.WATCHING, State.INSTALLED],
        State.WENT_BACK: [State.STARTED, State.WENT_BACK],
        State.FAILED: [State.STARTED, State.FAILED],
        State.WATCHING: [State.STARTED, State.WATCHING],
    }.get(state, [state]):
        UpdateRequest.objects.filter(pk=item.pk).update(state=step)
    item.refresh_from_db()
    assert item.state == state
    return item


# -- the report --------------------------------------------------------------------------


def test_the_updater_reports_through_its_command(monkeypatch):
    assert reports.latest() is None
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(report(offered()))))
    command("report")
    found = reports.latest()
    assert found and found.offer and found.offer.version == "r201" and not found.silent
    # The next one takes its place.
    reports.receive(report())
    found = reports.latest()
    assert found and found.offer is None and UpdaterReport.objects.count() == 1


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {},
        {**report(), "extra": 1},
        report(running={"version": "r200"}),
        report(running={"version": "../r200", "installed_at": None}),
        report(contact_at="2026-12-24T09:45:00"),
        report(night_from="24:00"),
        report({}),
        report(offered(image="juristid:x")),
        report(offered(sequence=0)),
        report(offered(sequence=True)),
        report(offered(sequence="7")),
        report(offered(fingerprint="A" * 64)),
        report(offered(version="r1\n")),
        report(offered(urgent="yes")),
        report(offered(changes="text")),
        report(offered(changes=[1])),
    ],
)
def test_a_report_in_another_form_changes_nothing(raw):
    reports.receive(report(offered()))
    with pytest.raises(DomainError, match="cannot be read"):
        reports.receive(raw)
    found = reports.latest()
    assert found and found.offer and found.offer.sequence == 7


def test_a_report_that_is_not_json_is_refused(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("{"))
    with pytest.raises(CommandError):
        command("report")


# -- asking ------------------------------------------------------------------------------


def test_a_request_says_who_which_and_when(offer):
    before = timezone.now()
    item = ask()
    assert (item.sequence, item.fingerprint, item.version) == (7, FINGERPRINT, "r201")
    assert item.not_before - before >= dt.timedelta(minutes=10)
    assert item.not_after > item.not_before
    event = SecurityAuditEvent.objects.get(event_type=SecurityEventType.VERSION_UPDATE_REQUESTED)
    assert event.actor == item.requested_by and event.detail["version"] == "r201"
    # One at a time, in the database too.
    assert ask() is None and UpdateRequest.objects.count() == 1
    with pytest.raises(IntegrityError), transaction.atomic():
        UpdateRequest.objects.create(
            requested_by=item.requested_by,
            requested_at=before,
            sequence=8,
            fingerprint=FINGERPRINT,
            version="r202",
            when="NOW",
            not_before=before,
            not_after=before,
        )


@pytest.mark.parametrize(
    ("change", "asked"),
    [
        ({}, {"sequence": 8}),
        ({}, {"fingerprint": "b" * 64}),
        ({}, {"when": "LATER"}),
        ({"night_allowed": False}, {"when": "NIGHT"}),
        ({"needs_host_files": True}, {}),
    ],
)
def test_only_what_is_offered_can_be_asked_for(change, asked):
    reports.receive(report(offered(**change)))
    assert ask(**asked) is None
    assert not UpdateRequest.objects.exists()


def test_nothing_is_asked_of_a_silent_updater(offer):
    assert ask() is not None
    UpdateRequest.objects.update(state=State.CANCELLED)
    UpdaterReport.objects.update(received_at=timezone.now() - dt.timedelta(hours=25))
    assert ask() is None


@pytest.mark.parametrize(
    ("state", "again"),
    [
        (State.CANCELLED, True),
        (State.NOT_STARTED, True),
        (State.WENT_BACK, False),
        (State.FAILED, False),
    ],
)
def test_a_version_that_failed_here_is_not_tried_again(offer, state, again):
    in_state(state)
    assert (ask() is not None) is again


@pytest.mark.parametrize(
    ("now", "start", "begins", "ends"),
    [
        ("2026-12-24 14:00", "02:30", "2026-12-25 02:30", "2026-12-25 05:00"),
        ("2026-12-24 01:00", "02:30", "2026-12-24 02:30", "2026-12-24 05:00"),
        # During the night: ten minutes from now, unless the night is over by then.
        ("2026-12-24 03:00", "02:30", "2026-12-24 03:10", "2026-12-24 05:00"),
        ("2026-12-24 04:55", "02:30", "2026-12-25 02:30", "2026-12-25 05:00"),
        # Over midnight, and over both changes of the clock.
        ("2026-12-24 23:30", "23:00", "2026-12-24 23:40", "2026-12-25 05:00"),
        ("2026-12-24 04:00", "23:00", "2026-12-24 04:10", "2026-12-24 05:00"),
        ("2027-03-27 20:00", "02:30", "2027-03-28 02:30", "2027-03-28 05:00"),
        ("2027-10-30 20:00", "02:30", "2027-10-31 02:30", "2027-10-31 05:00"),
    ],
)
def test_the_night_is_the_one_that_comes(now, start, begins, ends):
    def moment(text: str) -> dt.datetime:
        return dt.datetime.fromisoformat(text).replace(tzinfo=TALLINN)

    found = requests.next_night(moment(now), dt.time.fromisoformat(start), dt.time(5))
    assert found == (
        moment(begins).astimezone(dt.UTC),
        moment(ends).astimezone(dt.UTC),
    )


def test_a_request_is_cancelled_until_it_has_started(offer):
    item = ask()
    assert requests.cancel(item, actor=item.requested_by)
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityEventType.VERSION_UPDATE_CANCELLED
    ).exists()
    item.refresh_from_db()
    assert item.state == State.CANCELLED and item.finished_at
    with pytest.raises(CommandError):
        command("start", str(item.pk))
    item = ask()
    command("start", str(item.pk))
    assert not requests.cancel(item, actor=item.requested_by)


# -- the updater's side ------------------------------------------------------------------


def test_a_request_is_due_in_its_time_and_ends_after_it(offer):
    item = ask()
    assert command("due") == "NOTHING"
    assert requests.due(item.not_before) == item
    assert requests.due(item.not_after) is None
    item.refresh_from_db()
    assert (item.state, item.reason) == (State.NOT_STARTED, "LATE")


def test_a_request_that_waited_to_the_end_says_for_what(offer, monkeypatch):
    item = ask()
    monkeypatch.setattr("app.version_update.requests.timezone.now", lambda: item.not_before)
    assert command("due", "--waiting", "BUSY").startswith(str(item.pk))
    monkeypatch.setattr("app.version_update.requests.timezone.now", lambda: item.not_after)
    assert command("due", "--waiting", "BUSY") == "NOTHING"
    item.refresh_from_db()
    assert (item.state, item.reason) == (State.NOT_STARTED, "BUSY")


def test_the_updater_reads_takes_and_ends_a_request(offer, monkeypatch):
    item = ask()
    later = item.not_before
    monkeypatch.setattr("app.version_update.requests.timezone.now", lambda: later)
    assert command("due") == f"{item.pk} 7 {FINGERPRINT}"
    command("start", str(item.pk))
    assert command("due") == "NOTHING"
    with pytest.raises(CommandError) as refused:  # taken once
        command("start", str(item.pk))
    assert refused.value.returncode == 3
    command("result", str(item.pk), "WATCHING", "--at", "2026-12-24T14:38:00+02:00")
    for _ in range(2):  # repeated until the app has it
        command("result", str(item.pk), "INSTALLED", "--at", "2026-12-24T15:08:00+02:00")
    item.refresh_from_db()
    assert item.state == State.INSTALLED
    assert item.opened_at == dt.datetime(2026, 12, 24, 12, 38, tzinfo=dt.UTC)
    assert item.finished_at == dt.datetime(2026, 12, 24, 13, 8, tzinfo=dt.UTC)
    with pytest.raises(CommandError):
        command("result", str(item.pk), "WENT_BACK")


def test_a_refused_request_says_why(offer):
    item = ask()
    command("result", str(item.pk), "NOT_STARTED", "--reason", "SPACE")
    item.refresh_from_db()
    assert item.get_reason_display() == "Serveris ei ole piisavalt vaba ruumi"


# -- what the database refuses -----------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"requested_at": timezone.now()},
        {"sequence": 8},
        {"fingerprint": "b" * 64},
        {"version": "r1"},
        {"when": "NIGHT"},
        {"not_before": timezone.now()},
        {"not_after": timezone.now()},
        # Together with a step that is allowed.
        {"state": State.STARTED, "sequence": 8},
    ],
)
def test_the_database_keeps_what_was_asked(offer, change):
    item = ask()
    with pytest.raises(DatabaseError), transaction.atomic():
        UpdateRequest.objects.filter(pk=item.pk).update(**change)
    with pytest.raises(DatabaseError), transaction.atomic():
        UpdateRequest.objects.filter(pk=item.pk).update(requested_by=UserFactory())
    with pytest.raises(DatabaseError), transaction.atomic():
        UpdateRequest.objects.filter(pk=item.pk)._raw_delete("default")
    with pytest.raises(TypeError):
        item.delete()


@pytest.mark.parametrize("state", State.values)
def test_the_database_allows_the_same_steps_as_the_code(offer, state):
    item = in_state(state)
    for other in State.values:
        allowed = other in NEXT.get(state, frozenset())
        try:
            with transaction.atomic():
                UpdateRequest.objects.filter(pk=item.pk).update(state=other)
                done = True
                transaction.set_rollback(True)
        except DatabaseError:
            done = False
        assert done is allowed, f"{state} to {other}"


def test_the_trigger_names_every_step_once():
    path = Path(__file__).parents[1] / "app/version_update/migrations/0001_offered_and_asked_for.py"
    steps = re.findall(r"'([A-Z_]+)>([A-Z_]+)'", path.read_text(encoding="utf-8"))
    assert sorted(steps) == sorted((old, new) for old, all_new in NEXT.items() for new in all_new)

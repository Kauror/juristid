"""The long-running workers survive a PostgreSQL restart (r103, backup interference §4).

On Monday 30.11 the weekly Unraid appdata backup stopped `juristid-main-db` for
26 s at 01:10Z. The database came back; the `intake-sweeper` did not. It kept
the connection the restart had killed and failed every fifteen-minute turn for
two and a half hours with ``OperationalError: the connection is closed`` —
eleven tracebacks, 33 error lines, the 04:05Z monitor WARN — because a
management command that loops for ever never gets the `close_old_connections`
a web request gets (`_worklogs/r103/backup-interference/BACKUP-INTERFERENCE.md`,
evidence 15–17). Every release's database swap does the same.

The rule each loop now keeps (`app.core.db_health.recycle_broken_connections`):
the turn that meets the dead connection fails and says so once; the next turn
starts on a fresh connection and does its work. Nothing is retried — a write
that may have committed is never sent twice; the failed turn is simply over.

Both ways a connection dies are exercised with a real connection rather than a
mocked cure: the client-side socket closed under Django (exactly the production
message), and the server terminating the backend (`pg_terminate_backend`, what
a `fast shutdown` does to every session).

`searchindex` already did this (`app.search.freshness.worker_pass`,
`tests/test_search_freshness.py`); it now shares the helper.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from django.db import connection
from django.utils import timezone

from app.intelligence.enums import EffectiveDateKind, FactStatus
from app.matters.management.commands import prune_intake_staging as sweeper
from app.matters.staging import MatterIntakeSession
from app.notifications.management.commands import generate_commencement_reminders as notifier
from app.notifications.models import CommencementReminder
from app.workflow.enums import DatePrecision
from tests import factories

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@pytest.fixture(autouse=True)
def _no_dead_connection_outlives_the_test():
    """A test that leaves the socket dead must not take the next test's teardown with it."""
    yield
    connection.close()


SWEEP_FAILED = "intake staging sweep failed"
REMINDER_FAILED = "commencement reminder reconcile failed"


def _fresh_connection() -> None:
    """Start from a connection inside `CONN_MAX_AGE`, as a worker mid-life holds.

    Otherwise a slow test setup leaves the connection past its age, the turn's
    hygiene retires it for that reason alone, and the dead socket is never met.
    """
    connection.close()
    connection.ensure_connection()


def _lose_the_socket() -> None:
    """What the database restart left behind: Django's wrapper, a dead socket."""
    _fresh_connection()
    connection.connection.close()


def _terminate_the_backend() -> None:
    """What PostgreSQL's `fast shutdown` does to every session: kill it server-side."""
    _fresh_connection()
    victim = connection.connection.info.backend_pid
    params = connection.get_connection_params()
    params.pop("cursor_factory", None)
    params.pop("context", None)
    with psycopg.connect(**params, autocommit=True) as other:
        terminated = other.execute("SELECT pg_terminate_backend(%s)", [victim]).fetchone()
    assert terminated == (True,)


def _failures(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.levelno >= logging.ERROR and record.getMessage() == message
    ]


def _expired_session() -> MatterIntakeSession:
    return MatterIntakeSession.objects.create(
        owner=factories.UserFactory(),
        expires_at=timezone.now() - timedelta(hours=1),
    )


def _run_sweeper_turns(monkeypatch: pytest.MonkeyPatch, turns: int, between) -> None:
    """Run the real `--loop` body for ``turns`` turns, calling ``between`` after each."""
    stopping = {"now": False}
    done = {"turns": 0}

    def held_sweep_then_count() -> int:
        done["turns"] += 1
        between(done["turns"])
        if done["turns"] >= turns:
            stopping["now"] = True
        return 0

    monkeypatch.setattr(sweeper, "_sweep_held", held_sweep_then_count)
    options: dict[str, Any] = {"limit": None, "max_bytes": None}
    sweeper.Command()._turns(options, 0.0, stopping)
    assert done["turns"] == turns


# ---------------------------------------------------------------------------
# intake-sweeper (`prune_intake_staging --loop`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_sweeper_turn_after_a_database_restart_sweeps(monkeypatch, caplog, kill):
    """The production failure: turn one meets the dead connection, turn two works."""
    abandoned = _expired_session()
    kill()

    with caplog.at_level(logging.INFO):
        _run_sweeper_turns(monkeypatch, 2, lambda turn: None)

    assert len(_failures(caplog, SWEEP_FAILED)) == 1
    assert not MatterIntakeSession.objects.filter(pk=abandoned.pk).exists()


def test_the_sweeper_does_not_stay_wedged_for_hours(monkeypatch, caplog):
    """Ten turns after one restart: one failure, not ten (30.11 had eleven)."""
    abandoned_before = _expired_session()
    _lose_the_socket()

    later: list[MatterIntakeSession] = []

    def abandon_another(turn: int) -> None:
        if turn == 5:
            later.append(_expired_session())

    with caplog.at_level(logging.INFO):
        _run_sweeper_turns(monkeypatch, 10, abandon_another)

    assert len(_failures(caplog, SWEEP_FAILED)) == 1
    assert not MatterIntakeSession.objects.filter(
        pk__in=[abandoned_before.pk, later[0].pk]
    ).exists()


def test_a_healthy_sweeper_turn_keeps_its_connection(monkeypatch, caplog):
    """The hygiene is free in the ordinary case: no reconnect per turn."""
    _fresh_connection()
    before = connection.connection

    with caplog.at_level(logging.INFO):
        _run_sweeper_turns(monkeypatch, 3, lambda turn: None)

    assert connection.connection is before
    assert _failures(caplog, SWEEP_FAILED) == []


# ---------------------------------------------------------------------------
# notifications (`generate_commencement_reminders --loop`)
# ---------------------------------------------------------------------------


def _due_today():
    today = timezone.localdate()
    return factories.EffectiveDateFactory(
        matter=factories.MatterFactory(owner=factories.UserFactory()),
        kind=EffectiveDateKind.KNOWN_DATE,
        date_value=today,
        period_end=today,
        date_precision=DatePrecision.EXACT,
        status=FactStatus.ACTIVE,
        description="Põhiosa jõustub",
    )


@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_notifications_turn_after_a_database_restart_asks(monkeypatch, caplog, kill):
    """Turn one fails once and says so; turn two creates the due prompt."""
    from app.reporting.selectors import snapshots

    # The daily photograph is not this test's subject; keep it off the clock.
    monkeypatch.setattr(snapshots, "capture_daily_if_missing", lambda: False)
    commencement = _due_today()
    kill()

    with caplog.at_level(logging.INFO):
        first = notifier._each_turn()
        second = notifier._each_turn()

    assert len(_failures(caplog, REMINDER_FAILED)) == 1
    assert _failures(caplog, "deadline notification reconcile failed") == []
    assert len(first) == 2  # the deadline reconcile and the snapshot still ran
    assert len(second) == 3
    assert CommencementReminder.objects.filter(effective_date=commencement).exists()


def test_each_notification_step_starts_on_a_live_connection(monkeypatch, caplog):
    """A step that dies outside a transaction must not take the next step with it.

    `reconcile_commencement_reminders` runs in `transaction.atomic`, whose failed
    rollback happens to close the connection. A step that fails on a plain
    query has no such luck — the next step heals because the turn does it.
    """
    from django.db import DatabaseError

    from app.notifications import services
    from app.reporting.selectors import snapshots

    monkeypatch.setattr(snapshots, "capture_daily_if_missing", lambda: False)
    commencement = _due_today()

    def dies_on_a_plain_query(*args: Any, **kwargs: Any) -> Any:
        _lose_the_socket()
        with pytest.raises(DatabaseError) as died:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        raise died.value

    real = services.reconcile_commencement_reminders
    monkeypatch.setattr(services, "reconcile_commencement_reminders", dies_on_a_plain_query)
    with caplog.at_level(logging.INFO):
        first = notifier._each_turn()
    monkeypatch.setattr(services, "reconcile_commencement_reminders", real)
    with caplog.at_level(logging.INFO):
        second = notifier._each_turn()

    assert len(_failures(caplog, REMINDER_FAILED)) == 1
    assert _failures(caplog, "deadline notification reconcile failed") == []
    assert len(first) == 2
    assert len(second) == 3
    assert CommencementReminder.objects.filter(effective_date=commencement).exists()

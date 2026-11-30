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

r104: with `CONN_HEALTH_CHECKS` (config/settings.py) the turn after a restart no
longer fails at all. The per-turn hygiene resets Django's "health checked"
mark, so the turn's first query is preceded by a `SELECT 1` on the kept
connection; a dead one is replaced before the query is sent. Each test below
runs both ways: with the production setting the restart costs **zero** failed
turns, and without it — what r103 shipped — exactly the one the assertions
above describe, which is what kept the daily monitor's `errors` WARN firing
every Monday.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from django.db import connection, connections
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


#: (CONN_HEALTH_CHECKS, failed turns a restart costs). True is the production setting.
HEALTH_CHECKS = [
    pytest.param((True, 0), id="health-checks"),
    pytest.param((False, 1), id="no-health-checks-r103"),
]


@pytest.fixture
def health_checks(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> int:
    """Run under ``CONN_HEALTH_CHECKS`` on or off; returns the failures that costs.

    Read by Django when it connects, so `_fresh_connection` (which every kill
    starts with) picks the value up.
    """
    enabled, failures = request.param
    monkeypatch.setitem(connection.settings_dict, "CONN_HEALTH_CHECKS", enabled)
    return failures


def test_production_runs_with_health_checks():
    """The setting the tests below prove is the one production gets, with no env to set."""
    from django.conf import settings

    assert settings.DATABASES["default"]["CONN_HEALTH_CHECKS"] is True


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


@pytest.mark.parametrize("health_checks", HEALTH_CHECKS, indirect=True)
@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_sweeper_turn_after_a_database_restart_sweeps(monkeypatch, caplog, kill, health_checks):
    """The production failure: without health checks turn one meets the dead
    connection and turn two works; with them turn one already works."""
    abandoned = _expired_session()
    kill()

    with caplog.at_level(logging.INFO):
        _run_sweeper_turns(monkeypatch, 2, lambda turn: None)

    assert len(_failures(caplog, SWEEP_FAILED)) == health_checks
    assert not MatterIntakeSession.objects.filter(pk=abandoned.pk).exists()


@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_first_sweeper_turn_after_a_restart_sweeps(monkeypatch, caplog, kill):
    """r104, production settings: one turn, and it sweeps — no failure to log."""
    abandoned = _expired_session()
    kill()

    with caplog.at_level(logging.INFO):
        _run_sweeper_turns(monkeypatch, 1, lambda turn: None)

    assert _failures(caplog, SWEEP_FAILED) == []
    assert not MatterIntakeSession.objects.filter(pk=abandoned.pk).exists()


@pytest.mark.parametrize("health_checks", HEALTH_CHECKS, indirect=True)
def test_the_sweeper_does_not_stay_wedged_for_hours(monkeypatch, caplog, health_checks):
    """Ten turns after one restart: at most one failure, not ten (30.11 had eleven)."""
    abandoned_before = _expired_session()
    _lose_the_socket()

    later: list[MatterIntakeSession] = []

    def abandon_another(turn: int) -> None:
        if turn == 5:
            later.append(_expired_session())

    with caplog.at_level(logging.INFO):
        _run_sweeper_turns(monkeypatch, 10, abandon_another)

    assert len(_failures(caplog, SWEEP_FAILED)) == health_checks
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


@pytest.mark.parametrize("health_checks", HEALTH_CHECKS, indirect=True)
@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_notifications_turn_after_a_database_restart_asks(
    monkeypatch, caplog, kill, health_checks
):
    """Without health checks turn one fails once and says so and turn two
    creates the due prompt; with them turn one creates it."""
    from app.reporting.selectors import snapshots

    # The daily photograph is not this test's subject; keep it off the clock.
    monkeypatch.setattr(snapshots, "capture_daily_if_missing", lambda: False)
    commencement = _due_today()
    kill()

    with caplog.at_level(logging.INFO):
        first = notifier._each_turn()
        second = notifier._each_turn()

    assert len(_failures(caplog, REMINDER_FAILED)) == health_checks
    assert _failures(caplog, "deadline notification reconcile failed") == []
    # The deadline reconcile and the snapshot run either way; the commencement
    # reconcile too when the health check replaced the dead connection first.
    assert len(first) == 3 - health_checks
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


# ---------------------------------------------------------------------------
# searchindex (`run_search_refresh_worker`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_first_search_pass_after_a_restart_pays_the_debt(kill):
    """r104: the pass after a restart rebuilds instead of raising (r103: it raised once)."""
    from app.search import freshness
    from app.search.freshness import SearchRebuildReason

    freshness.mark_rebuild_owed(SearchRebuildReason.TAG_RENAMED)
    kill()

    outcome = freshness.worker_pass()

    assert outcome.rebuilt
    assert outcome.cleared == 1
    assert freshness.outstanding().count() == 0


# ---------------------------------------------------------------------------
# intake-reader (`run_intake_reader`)
# ---------------------------------------------------------------------------

READER_FIRST_FAILURE = "intake reader turn failed; waiting for the database"


class _StopReader(Exception):
    """Ends the reader's endless loop from inside a test, where SIGTERM cannot."""


def _run_reader_turns(
    monkeypatch: pytest.MonkeyPatch, turns: int, before_turn
) -> tuple[list[float], str]:
    """Run the real reader loop for ``turns`` turns on an empty queue.

    ``before_turn(n)`` runs where the heartbeat is written, at the top of turn n.
    The loop sleeps at the end of every turn on an empty queue (and after a
    failed one), so the ``turns``-th sleep ends it. Returns the sleeps asked for
    and what the command printed.
    """
    from io import StringIO

    from django.core.management import call_command

    from app.documents.extraction.heartbeat import INTAKE_READER
    from app.matters.management.commands import run_intake_reader as reader

    started = {"turn": 0}
    sleeps: list[float] = []

    def touch_then_hook(*args: Any, **kwargs: Any) -> None:
        started["turn"] += 1
        before_turn(started["turn"])

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= turns:
            raise _StopReader

    # A frozen dataclass: patched on its class, which only the reader's mark uses here.
    monkeypatch.setattr(type(INTAKE_READER), "touch_periodically", touch_then_hook)
    monkeypatch.setattr(reader.time, "sleep", sleep)
    out = StringIO()
    with pytest.raises(_StopReader):
        call_command("run_intake_reader", "--idle-seconds", "0.5", stdout=out)
    return sleeps, out.getvalue()


@pytest.mark.parametrize("health_checks", HEALTH_CHECKS, indirect=True)
@pytest.mark.parametrize("kill", [_lose_the_socket, _terminate_the_backend])
def test_the_reader_survives_a_database_restart_mid_loop(monkeypatch, caplog, kill, health_checks):
    """r103 exited on the first database error and waited for Docker to restart it.

    Now it stays up: with health checks the restart costs no turn at all;
    without them, one logged failure, a back-off, and the next turn reads.
    """
    _fresh_connection()

    def restart_before_turn_two(turn: int) -> None:
        if turn == 2:
            kill()

    with caplog.at_level(logging.INFO):
        sleeps, _ = _run_reader_turns(monkeypatch, 4, restart_before_turn_two)

    assert len(_failures(caplog, READER_FIRST_FAILURE)) == health_checks
    assert len(sleeps) == 4  # four turns ran: the process did not exit
    # And the connection the loop ends on answers.
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)


def test_the_reader_waits_out_a_database_outage_without_flooding_the_log(monkeypatch, caplog):
    """While the database stays away: one ERROR with its traceback, then one
    WARNING line per back-off, and a line when it reads again."""
    from django.db import OperationalError

    from app.matters import intake_extraction
    from app.matters.management.commands import run_intake_reader as reader

    real_drain = intake_extraction.drain
    calls = {"n": 0}

    def database_away_for_three_turns(*, limit: int = 25):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise OperationalError("failed to resolve host 'db'")
        return real_drain(limit=limit)

    monkeypatch.setattr(intake_extraction, "drain", database_away_for_three_turns)
    with caplog.at_level(logging.INFO):
        sleeps, _ = _run_reader_turns(monkeypatch, 5, lambda turn: None)

    reader_records = [r for r in caplog.records if r.name == reader.__name__]
    errors = [r for r in reader_records if r.levelno >= logging.ERROR]
    warnings = [r for r in reader_records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in errors] == [READER_FIRST_FAILURE]
    assert errors[0].exc_info is not None
    assert len(warnings) == 2
    assert all(r.exc_info is None for r in warnings)
    assert "reads again after 3 failed turns" in " ".join(r.getMessage() for r in reader_records)
    backoff = reader.DATABASE_UNAVAILABLE_BACKOFF_SECONDS
    assert sleeps == [backoff, backoff, backoff, 0.5, 0.5]


def test_a_one_shot_reader_still_fails_on_a_database_error(monkeypatch):
    """`--once` is an operator's command: it reports the failure by failing,
    rather than waiting for a database that may not come back."""
    from django.core.management import call_command
    from django.db import OperationalError

    from app.matters import intake_extraction

    def database_away(*, limit: int = 25):
        raise OperationalError("failed to resolve host 'db'")

    monkeypatch.setattr(intake_extraction, "drain", database_away)
    with pytest.raises(OperationalError, match="failed to resolve host"):
        call_command("run_intake_reader", "--once")


# ---------------------------------------------------------------------------
# web: the probe is free for query budgets and runs only on a reused connection
# ---------------------------------------------------------------------------


def test_the_health_check_is_not_counted_by_query_budgets(monkeypatch):
    """`assertNumQueries` / `CaptureQueriesContext` see the request's queries only.

    Django's probe runs on the raw psycopg cursor (postgresql backend
    `is_usable`), so the page budgets in test_work_pages_at_scale,
    test_scope_query_cost and test_ux_pass are unchanged by the setting.
    """
    from django.db import close_old_connections
    from django.test.utils import CaptureQueriesContext

    _fresh_connection()
    probes = {"n": 0}
    real = type(connections["default"]).is_usable

    def counted(self: Any) -> bool:
        probes["n"] += 1
        return real(self)

    monkeypatch.setattr(type(connections["default"]), "is_usable", counted)

    close_old_connections()  # what `request_started` does in production
    with CaptureQueriesContext(connection) as captured:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 2")
            cursor.execute("SELECT 3")

    assert probes["n"] == 1  # one probe per reuse, not per query
    assert [q["sql"] for q in captured.captured_queries] == ["SELECT 2", "SELECT 3"]


def test_a_new_connection_is_not_probed(monkeypatch):
    """The probe is for kept connections: a request that has to connect anyway pays nothing."""
    probes = {"n": 0}
    real = type(connections["default"]).is_usable

    def counted(self: Any) -> bool:
        probes["n"] += 1
        return real(self)

    monkeypatch.setattr(type(connections["default"]), "is_usable", counted)
    connection.close()

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")

    assert probes["n"] == 0

# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""INTA-06 (audit r99, J-11): a synchronisation run whose process was killed stays RUNNING.

What is proved, synthetic world only: a RUNNING row is declared lost **only** with independent
proof that no live process owns it — the engine's run lock is free (read from `pg_locks`,
never by taking it) — and never merely because it is old; a later run, which holds the lock,
marks it FAILED (RUN_LOST); `sync_health` names it until then; a live run (lock held) is never
reaped or reported, however old its row; the probe never takes the lock itself.
"""

from __future__ import annotations

import datetime as dt
from contextlib import contextmanager

import pytest
from django.db import connection

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import LovableSyncRun, SyncRunStatus, SyncTrigger
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures

pytestmark = pytest.mark.django_db


@contextmanager
def _lock_held():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_lock(%s, %s)", [lovable_sync.LOCK_NAMESPACE, lovable_sync.LOCK_KEY]
        )
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_unlock(%s, %s)",
                [lovable_sync.LOCK_NAMESPACE, lovable_sync.LOCK_KEY],
            )


def _orphan(started_at: dt.datetime, key: str = "2026-10-01") -> LovableSyncRun:
    return LovableSyncRun.objects.create(
        run_key=key,
        trigger=SyncTrigger.SCHEDULED,
        mode="APPLY",
        started_at=started_at,
        mapping_version="lovable-sync/1",
        status=SyncRunStatus.RUNNING,
    )


def test_the_lock_probe_reads_pg_locks_and_never_takes_the_lock():
    assert lovable_sync.run_lock_held() is False
    with _lock_held():
        assert lovable_sync.run_lock_held() is True
    assert lovable_sync.run_lock_held() is False
    # The probe left nothing behind: the lock is still free to take.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_try_advisory_lock(%s, %s)",
            [lovable_sync.LOCK_NAMESPACE, lovable_sync.LOCK_KEY],
        )
        assert cursor.fetchone()[0] is True
        cursor.execute(
            "SELECT pg_advisory_unlock(%s, %s)",
            [lovable_sync.LOCK_NAMESPACE, lovable_sync.LOCK_KEY],
        )


def test_an_old_running_row_is_not_lost_while_the_lock_is_held(world):
    """Age is never the proof: a live session holding the run lock owns the row."""
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    orphan = _orphan(run.started_at - dt.timedelta(days=3))
    with _lock_held():
        assert lovable_sync.orphaned_runs(now=run.started_at) == []
        assert "left RUNNING" not in lovable_sync.sync_health(now=run.started_at).detail
    orphan.refresh_from_db()
    assert orphan.status == SyncRunStatus.RUNNING


def test_a_young_running_row_is_not_lost_even_with_the_lock_free(world):
    """A run killed an hour ago is left for the next night: the age rule is an extra guard."""
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    _orphan(run.started_at - dt.timedelta(hours=1), key="recent")
    assert lovable_sync.orphaned_runs(now=run.started_at) == []


def test_health_names_an_orphan_hidden_behind_a_newer_successful_night(world):
    first = world.run(trigger=SyncTrigger.SCHEDULED)
    orphan = _orphan(first.started_at - dt.timedelta(days=40))
    health = lovable_sync.sync_health(now=first.started_at + dt.timedelta(hours=1))
    assert not health.ok
    assert "1 run(s) left RUNNING" in health.detail and orphan.run_key in health.detail


def test_the_next_run_holding_the_lock_marks_the_orphan_run_lost(world):
    first = world.run(trigger=SyncTrigger.SCHEDULED)
    orphan = _orphan(first.started_at - dt.timedelta(days=40))
    nxt = world.run(trigger=SyncTrigger.SCHEDULED, at=first.started_at + dt.timedelta(days=1))
    assert nxt.status == SyncRunStatus.SUCCEEDED, nxt.error
    orphan.refresh_from_db()
    assert orphan.status == SyncRunStatus.FAILED
    assert orphan.error.startswith("RUN_LOST:") and orphan.finished_at is not None
    # The newer, finished runs are untouched, and health is green again.
    first.refresh_from_db()
    assert first.status == SyncRunStatus.SUCCEEDED
    assert lovable_sync.sync_health(now=nxt.started_at + dt.timedelta(hours=1)).ok


def test_a_reap_never_touches_a_finished_run(world):
    first = world.run(trigger=SyncTrigger.SCHEDULED)
    assert lovable_sync.reap_orphaned_runs(now=first.started_at + dt.timedelta(days=30)) == 0
    first.refresh_from_db()
    assert first.status == SyncRunStatus.SUCCEEDED and first.error == ""

# ruff: noqa: F811 - pytest fixtures imported from the sync suites are used as arguments
"""One Teema never costs the whole nightly update.

Everything runs on the invented worlds of the sync suites; nothing leaves the process.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync import CONTINUATION, FieldDecision
from app.legacy_import.lovable_sync_models import (
    LovableSyncDecision,
    LovableSyncState,
    SyncOutcome,
    SyncRunStatus,
    SyncTrigger,
)
from app.matters.deletion import delete_matter
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_lovable_sync import NIGHT, _matter, _run, cohort  # noqa: F401
from tests.test_ls_b_engine import _at, register  # noqa: F401
from tests.test_same_run_successor import _successor_for_240

# -- a Teema deleted while the run is going ----------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_teema_deleted_during_the_run_does_not_end_it(cohort, monkeypatch, moment):
    cohort["source"].edit("2026_501", teema="Näidisteema 501 parandatud")
    cohort["source"].edit("2026_505", teema="Näidisteema 505 parandatud")
    real = lovable_sync.apply_matter

    def apply(plan: Any, **kwargs: Any) -> Any:
        gone = plan.state.reference == "2026_501"
        if gone and moment == "before":
            delete_matter(matter=_matter("2026_501"), actor=None)
        done = real(plan, **kwargs)
        if gone:
            delete_matter(matter=_matter("2026_501"), actor=None)
        return done

    monkeypatch.setattr(lovable_sync, "apply_matter", apply)
    run = _run(cohort)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert _matter("2026_505").title == "Näidisteema 505 parandatud"
    assert not LovableSyncState.objects.filter(reference="2026_501").exists()


# -- the report names the right Teema ----------------------------------------------------------


@pytest.mark.django_db
def test_a_failure_before_the_second_plan_is_told_of_its_own_teema(register, monkeypatch):
    _successor_for_240(register)
    run = _successor_run_with_broken_replan(register, monkeypatch)
    assert run.status == SyncRunStatus.FAILED and run.error.startswith(lovable_sync.PARTIAL)
    failed = LovableSyncDecision.objects.filter(run=run, field="*", outcome=SyncOutcome.FAILED)
    assert [row.state.reference for row in failed] == ["2026_240"]


def _successor_run_with_broken_replan(register: Any, monkeypatch: Any) -> Any:
    """The first plan of 2026_240 succeeds, the second (after the creation) raises."""
    real = lovable_sync.plan_matter
    seen = []

    def plan(state: Any, *a: Any, **k: Any) -> Any:
        if state.reference == "2026_240":
            seen.append(state)
            if len(seen) > 1:
                raise RuntimeError("replan")
        return real(state, *a, **k)

    monkeypatch.setattr(lovable_sync, "plan_matter", plan)
    return _run(register, at=_at(0))


# -- one write per run for a link that comes back ----------------------------------------------


@pytest.mark.django_db
def test_a_stage_link_that_comes_back_is_a_write_of_its_own(cohort):
    first, second = _run(cohort), _run(cohort, at=NIGHT + dt.timedelta(hours=1))
    state = LovableSyncState.objects.get(reference="2026_501")
    link = FieldDecision(CONTINUATION, SyncOutcome.ELIGIBLE, source=["b"], baseline=[])
    keys = {lovable_sync.idempotency_key(state, link, 7, run) for run in (first, second)}
    assert len(keys) == 2


# -- «Kontrolli muudatusi» ---------------------------------------------------------------------


@pytest.mark.django_db
def test_a_check_asks_no_more_for_more_teemad(cohort, monkeypatch):
    _run(cohort)
    planned = []
    real = lovable_sync.plan_matter

    def plan(state: Any, *a: Any, **k: Any) -> Any:
        with CaptureQueriesContext(connection) as asked:
            done = real(state, *a, **k)
        planned.append(len(asked))
        return done

    monkeypatch.setattr(lovable_sync, "plan_matter", plan)
    run = _run(cohort, SyncTrigger.CHECK, at=NIGHT + dt.timedelta(hours=1))
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert len(planned) == 4 and max(planned) <= 1

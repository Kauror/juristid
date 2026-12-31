"""r101 J-10/J-11 (audit r99): the application's health views agree with the cycle's verdict.

* OPS-09 — `production_status` has the nightly cycle's own verdict: a PARTIAL, failed or
  missing night is a FAIL row, not green; a failed retention (prune) or observation inside
  the Lovable step makes that step PARTIAL instead of SUCCEEDED.
* OPS-08 — a step skipped on purpose for three recorded nights or more is a warning in Haldus
  (Öised tsüklid, the overview) and a failing `production_status` row (the host monitor's
  daily WARN); nothing is paused or resumed.
* INV-01/OPS-06 — a step skipped on purpose right after it ran is said at once; a step the host
  stopped running (no record: a cron line without ``--with-riigikogu``) is «Kirje puudub», so
  the night is PARTIAL.
* INTA-11/OPS-15 — a night that used ≥ 80 % of a Teemad breaker says so (reason, summary,
  health detail) without being a problem; the 100/150 limits are unchanged.

Synthetic records only.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from app.core import integration_status, nightly_outcome, nightly_schedule
from app.core import production_status as status_module
from app.core.models import NightlyStepRecord
from app.haldus import overview
from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableSyncControl,
    LovableSyncRun,
    SyncMode,
    SyncRunStatus,
    SyncTrigger,
)
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db

OK_ALL = dict.fromkeys(nightly_outcome.STEPS, nightly_outcome.SUCCEEDED)


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


@pytest.fixture(autouse=True)
def _outside_the_cycle_window(monkeypatch):
    """Read every night at 12:00 UTC today, after the cycle's window has closed.

    Between the cycle's start and its completion deadline the newest night is
    «running» by design, so these outcome tests read RUNNING when the suite ran in
    those hours (CI at ~03:00 UTC on 1.12.2026). The rule under test is the state of
    a closed night; the clock is pinned, not the rule."""
    real = timezone.now()
    noon = real.replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(timezone, "now", lambda: noon)


def _due_days(count: int) -> list[dt.date]:
    """The newest ``count`` Tallinn days whose cycle has started, oldest first."""
    now = timezone.now()
    today = now.astimezone(nightly_schedule.TALLINN).date()
    days = [today - dt.timedelta(days=n) for n in range(count + 2)]
    return list(reversed([d for d in days if nightly_schedule.cycle_start_on(d) <= now][:count]))


def _night(day: dt.date, outcomes: dict[str, str], reasons: dict[str, str] | None = None) -> None:
    start = nightly_schedule.cycle_start_on(day)
    for step, outcome in outcomes.items():
        NightlyStepRecord.objects.create(
            cycle_start=start,
            step=step,
            outcome=outcome,
            reason=(reasons or {}).get(step, ""),
            recorded_at=start + dt.timedelta(minutes=10),
        )


def _nights(*per_night: dict[str, str], reasons: dict[str, str] | None = None) -> None:
    for day, outcomes in zip(_due_days(len(per_night)), per_night, strict=True):
        _night(day, outcomes, reasons)


def _row() -> status_module.CheckResult:
    return status_module._nightly_cycle()


# -- OPS-09: production_status carries the cycle's verdict ------------------------------------


def test_no_recorded_night_is_green_and_says_so():
    row = _row()
    assert (row.key, row.ok, row.detail) == ("nightly_cycle", True, "no record yet")


def test_a_completed_night_passes():
    _nights(OK_ALL, OK_ALL)
    row = _row()
    assert row.ok and "completed" in row.detail


def test_a_partial_night_fails_the_roll_up():
    """OPS-09: 26.11 agenda PARTIAL left `production_status` green; now it is a FAIL row."""
    _nights(OK_ALL, {**OK_ALL, "government-agenda": nightly_outcome.PARTIAL})
    row = _row()
    assert not row.ok and "partial: 1 step need attention" in row.detail
    assert not status_module.production_status().ok


def test_a_step_the_host_stopped_running_is_a_missing_record_and_a_partial_night():
    """INV-01: a reinstalled cron line without --with-riigikogu leaves no riigikogu record
    (the host records NOT_INSTALLED only in its own file): never a green night."""
    without = {s: o for s, o in OK_ALL.items() if s != "riigikogu"}
    _nights(OK_ALL, without)
    newest = integration_status.history(3).nights[0]
    assert newest.state == integration_status.PARTIAL
    assert [s.step for s in newest.steps if s.missing] == ["riigikogu"]
    assert not _row().ok


# -- OPS-08 / INV-01: deliberate skips that last or are new -----------------------------------

OFF = nightly_outcome.SKIPPED_DELIBERATE


def test_a_step_off_for_three_nights_is_a_warning_and_fails_the_status_row():
    off = {**OK_ALL, "register-sweep": OFF}
    _nights(off, off, off, reasons={"register-sweep": "the sweep is off"})
    skips = integration_status.deliberate_skips(integration_status.history(30))
    assert [(s.step, s.nights, s.long, s.ran_before) for s in skips] == [
        ("register-sweep", 3, True, False)
    ]
    assert "3 ööd järjest" in skips[0].line and "the sweep is off" in skips[0].line
    row = _row()
    assert not row.ok and "register-sweep skipped on purpose 3 night(s)" in row.detail
    signal = overview._nightly(RequestFactory().get("/haldus/"))
    assert signal.state == overview.UNKNOWN and "Uute eelnõude otsing" in signal.text


def test_a_step_off_for_two_nights_that_never_ran_is_not_yet_a_warning():
    off = {**OK_ALL, "register-sweep": OFF}
    _nights(off, off)
    assert integration_status.deliberate_skips(integration_status.history(30)) == []
    assert _row().ok
    assert overview._nightly(RequestFactory().get("/haldus/")).state == overview.OK


def test_a_step_newly_skipped_after_it_ran_is_said_at_once_without_failing_the_row():
    """INV-01: a switch turned off (or a flag dropped) reads «on purpose» to the cycle."""
    _nights(OK_ALL, {**OK_ALL, "riigikogu": OFF}, reasons={"riigikogu": "the cycle is off"})
    [skip] = integration_status.deliberate_skips(integration_status.history(30))
    assert (skip.step, skip.nights, skip.long, skip.ran_before) == ("riigikogu", 1, False, True)
    assert "eelmisel ööl samm veel käis" in skip.line
    row = _row()
    assert row.ok and "riigikogu skipped on purpose 1 night(s)" in row.detail
    assert overview._nightly(RequestFactory().get("/haldus/")).state == overview.UNKNOWN


def test_a_step_already_done_tonight_is_not_a_switch_turned_off():
    done = {**OK_ALL, "lovable": OFF}
    _nights(OK_ALL, done, done, done, reasons={"lovable": "already ran for 2026-11-29"})
    assert integration_status.deliberate_skips(integration_status.history(30)) == []


def test_the_nightly_page_lists_what_is_off_on_purpose(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    off = {**OK_ALL, "register-watch": OFF}
    _nights(off, off, off, reasons={"register-watch": "reading is off"})
    shown = client.get(reverse("haldus:nightly_history")).content.decode()
    assert "Tahtlikult välja lülitatud" in shown
    assert "Registrite jälgimine: tahtlikult vahele jäetud 3 ööd järjest" in shown


# -- OPS-09: the Lovable step's side steps ------------------------------------------------------


@pytest.fixture
def since() -> dt.datetime:
    return timezone.now() - dt.timedelta(minutes=5)


def _sync_run(since: dt.datetime, **counts: int) -> LovableSyncRun:
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": SyncMode.APPLY})
    return LovableSyncRun.objects.create(
        run_key="k-r101",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        status=SyncRunStatus.SUCCEEDED,
        started_at=since + dt.timedelta(seconds=30),
        finished_at=since + dt.timedelta(minutes=3),
        mapping_version="test",
        counts=counts,
    )


def test_a_failed_prune_makes_the_lovable_step_partial(since):
    from tests.lovable_observability_support import retention_run

    _sync_run(since, updated=2)
    retention_run(since + dt.timedelta(seconds=10), status="FAILED", error="DB: x")
    result = nightly_outcome.classify("lovable", since=since, rc=0)
    assert result.outcome == nightly_outcome.PARTIAL and result.reason == "retention failed"


def test_a_failed_or_unfinished_observation_makes_the_lovable_step_partial(since):
    from app.legacy_import.lovable_observation_models import ObservationRunStatus
    from tests.lovable_observability_support import observation_run

    _sync_run(since, updated=2)
    observation_run(since + dt.timedelta(minutes=4), status=ObservationRunStatus.FAILED)
    result = nightly_outcome.classify("lovable", since=since, rc=0)
    assert result.outcome == nightly_outcome.PARTIAL and result.reason == "observation failed"


def test_side_steps_from_an_earlier_night_do_not_count(since):
    from tests.lovable_observability_support import retention_run

    _sync_run(since, updated=2)
    retention_run(since - dt.timedelta(days=1), status="FAILED", error="DB: x")
    assert nightly_outcome.classify("lovable", since=since, rc=0).outcome == (
        nightly_outcome.SUCCEEDED
    )


# -- INTA-11 / OPS-15: headroom before a breaker trips ------------------------------------------


def test_a_near_limit_night_says_so_without_being_a_problem(since):
    run = _sync_run(since, updated=89, changed_source=89, breaker_limit=100)
    result = nightly_outcome.classify("lovable", since=since, rc=0)
    assert result.outcome == nightly_outcome.SUCCEEDED
    assert result.outcome not in nightly_outcome.PROBLEMS
    assert result.reason == "near limit: changed 89/100"
    assert (result.counts["changed_source"], result.counts["breaker_limit"]) == (89, 100)
    assert any(
        "89/100 — kasutatud vähemalt 80% piirist" in line
        for line in (lovable_sync.summary_lines(run))
    )
    health = lovable_sync.sync_health(now=run.started_at + dt.timedelta(hours=1))
    assert health.ok and "near limit: changed 89/100" in health.detail


def test_a_night_below_the_share_and_the_limits_themselves_are_unchanged(since):
    run = _sync_run(
        since,
        updated=79,
        changed_source=79,
        breaker_limit=100,
        changed_handovers=120,
        handover_limit=150,
    )
    assert lovable_sync.near_limits(run.counts) == [("handovers", 120, 150)]
    assert nightly_outcome.classify("lovable", since=since, rc=0).reason == (
        "near limit: handovers 120/150"
    )
    assert (lovable_sync.MAX_CHANGED_MATTERS, lovable_sync.MAX_HANDOVER_MATTERS) == (100, 150)
    assert lovable_sync.near_limits({"changed_source": 95}) == []  # no recorded limit: unknown
    # over the limit the night was held and says so itself: not «near»
    assert lovable_sync.near_limits({"changed_source": 101, "breaker_limit": 100}) == []


# -- ADR 0213 §18: topics the night left out ------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "state"),
    [
        ("left out: 12 undecided, 3 new", overview.UNKNOWN),
        ("left out: not known", overview.UNKNOWN),
        ("left out: 0 undecided, 1 new", overview.OK),
    ],
)
def test_a_night_that_left_topics_out_is_completed_and_not_green(reason, state):
    _nights(OK_ALL, reasons={"lovable": reason})
    night = integration_status.history(3).nights[0]
    assert night.state == integration_status.COMPLETED
    assert overview._nightly(RequestFactory().get("/haldus/")).state == state
    assert _row().ok

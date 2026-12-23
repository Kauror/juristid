# ruff: noqa: F811 - pytest fixtures imported from the sync suites are used as arguments
"""r103 PK-07: ops health and lateness rules, app side (audit r99).

* OPS-09 — `production_status` has a backup-set row: the newest set the
  application saw proven to level 2, and its age.
* CODE-07 — «Vaata erinevusi» says «Tähtaeg möödas» / «Kuupäev möödas» by the
  work lists' own lateness rule (`app.workflow.lateness`).
* CODE-10 — the closure hold's «üle 14 päeva» switches on the same day in Haldus
  and in the bell: one predicate.

CODE-16's remaining outcome tests are in `tests/test_code16_rule_outcomes.py`.

Every title and name is invented.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.core import production_status as status_module
from app.legacy_import import lovable_sync, sync_admin
from app.legacy_import.lovable_sync_models import (
    LovableSyncControl,
    LovableSyncRun,
    SyncMode,
    SyncRunStatus,
    SyncTrigger,
)
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics
from app.workflow.lateness import overdue_q
from app.workflow.models import NextAction
from tests import factories

pytestmark = pytest.mark.django_db

UTC = dt.UTC


# ---------------------------------------------------------------------------
# OPS-09 — the newest verified backup set in production_status
# ---------------------------------------------------------------------------

NOW = dt.datetime(2026, 11, 30, 5, 0, tzinfo=UTC)


def _writing(mode: str = SyncMode.APPLY, *, cut_over: bool = False) -> None:
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": mode, "cut_over": cut_over})


def _apply_run(started: dt.datetime, backup_set: str = "", error: str = "") -> LovableSyncRun:
    return LovableSyncRun.objects.create(
        run_key=f"test-{started.isoformat()}",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        status=SyncRunStatus.REVIEW_ONLY if error else SyncRunStatus.SUCCEEDED,
        started_at=started,
        finished_at=started + dt.timedelta(minutes=5),
        mapping_version="test",
        backup_set=backup_set,
        error=error,
    )


def test_a_fresh_verified_set_passes_with_its_age():
    _writing()
    _apply_run(dt.datetime(2026, 11, 29, 22, 15, tzinfo=UTC), backup_set="sets/20261129T220500Z")
    row = status_module._backup_set(NOW)
    assert (row.key, row.ok) == ("backup_set", True)
    assert row.detail == "newest verified set 6 h old"


def test_an_old_set_fails_the_row_and_the_roll_up(monkeypatch):
    """A night without a new verified set: red, with its age and the limit."""
    _writing()
    _apply_run(dt.datetime(2026, 11, 28, 15, 10, tzinfo=UTC), backup_set="sets/20261128T150000Z")
    row = status_module._backup_set(NOW)
    assert not row.ok
    assert row.detail == "newest verified set 38 h old (max 36 h)"
    monkeypatch.setattr(status_module, "CHECKS", (lambda: row,))
    assert not status_module.production_status().ok


def test_the_set_limit_is_the_integration_pages_daily_rule():
    _writing()
    _apply_run(dt.datetime(2026, 11, 29, 0, 10, tzinfo=UTC), backup_set="sets/20261129T000000Z")
    on_the_limit = dt.datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert status_module._backup_set(on_the_limit).ok  # exactly 36 h
    assert not status_module._backup_set(on_the_limit + dt.timedelta(minutes=1)).ok


def test_a_run_that_refused_its_unverified_set_fails_the_row_by_name():
    """The newest APPLY run had no proven set (no VERIFIED-L2): red, even though an
    older verified set is still young."""
    _writing()
    _apply_run(dt.datetime(2026, 11, 29, 2, 0, tzinfo=UTC), backup_set="sets/20261129T015500Z")
    _apply_run(
        dt.datetime(2026, 11, 29, 22, 15, tzinfo=UTC),
        error=f"{lovable_sync.NO_BACKUP}: PROOF_MISSING",
    )
    row = status_module._backup_set(NOW)
    assert not row.ok
    assert row.detail == "2026-11-30 run had no verified set (NO_VERIFIED_BACKUP: PROOF_MISSING)"


def test_a_run_without_any_set_is_named_unverified_too():
    _writing()
    _apply_run(dt.datetime(2026, 11, 29, 22, 15, tzinfo=UTC), error="PARTIAL_FAILURE: 1 Teema(d)")
    row = status_module._backup_set(NOW)
    assert not row.ok and row.detail.endswith("(NO_VERIFIED_BACKUP)")


@pytest.mark.parametrize(
    ("mode", "cut_over"), [(SyncMode.COMPARE, False), (SyncMode.OFF, False), (SyncMode.OFF, True)]
)
def test_no_set_is_owed_while_the_sync_does_not_write(mode, cut_over):
    """Only APPLY takes a set; an old APPLY run does not turn the row red in COMPARE."""
    _writing(mode, cut_over=cut_over)
    _apply_run(dt.datetime(2026, 11, 1, 22, 15, tzinfo=UTC), backup_set="sets/20261101T220500Z")
    row = status_module._backup_set(NOW)
    assert row.ok and row.detail == "not taken here: the sync does not write"


def test_no_control_row_and_no_run_are_green_and_create_nothing():
    row = status_module._backup_set(NOW)
    assert row.ok and not LovableSyncControl.objects.exists()
    _writing()
    assert status_module._backup_set(NOW).detail == "no record yet"


def test_a_compare_check_run_is_not_an_apply_night():
    _writing()
    _apply_run(dt.datetime(2026, 11, 29, 22, 15, tzinfo=UTC), backup_set="sets/20261129T220500Z")
    LovableSyncRun.objects.create(
        run_key="check",
        trigger=SyncTrigger.CHECK,
        mode=SyncMode.COMPARE,
        status=SyncRunStatus.SUCCEEDED,
        started_at=dt.datetime(2026, 11, 30, 4, 0, tzinfo=UTC),
        mapping_version="test",
    )
    assert status_module._backup_set(NOW).ok


# ---------------------------------------------------------------------------
# CODE-07 — «Vaata erinevusi» reads the work lists' lateness rule
# ---------------------------------------------------------------------------

TODAY = dt.date(2026, 11, 20)


def _step(kind: str, semantics: str, precision: str, day: dt.date) -> NextAction:
    return factories.NextActionFactory(
        matter=factories.MatterFactory(),
        kind=kind,
        date_semantics=semantics,
        date_precision=precision,
        target_date=day,
    )


def _shown(action: NextAction) -> sync_admin.StepView:
    return sync_admin._open_steps([action.matter_id], TODAY)[action.matter_id]


def test_a_wait_three_days_past_is_not_tahtaeg_moodas():
    """Regression: CODE-07. A WAIT with a DEADLINE three days ago is due for a look,
    not missed: no red «Tähtaeg möödas», still «Kuupäev möödas»."""
    action = _step(
        ActionKind.WAIT, DateSemantics.DEADLINE, DatePrecision.EXACT, dt.date(2026, 11, 17)
    )
    shown = _shown(action)
    assert shown.past and not shown.missed


def test_a_do_planned_for_this_month_is_neither_missed_nor_past():
    """Regression: CODE-07. «november 2026» on 20 November is the lawyer's whole month."""
    action = _step(ActionKind.DO, DateSemantics.DEADLINE, DatePrecision.MONTH, dt.date(2026, 11, 1))
    shown = _shown(action)
    assert not shown.past and not shown.missed


def test_a_do_whose_month_has_ended_is_missed():
    action = _step(ActionKind.DO, DateSemantics.DEADLINE, DatePrecision.MONTH, dt.date(2026, 10, 1))
    shown = _shown(action)
    assert shown.past and shown.missed


@pytest.mark.parametrize("kind", [ActionKind.DO, ActionKind.WAIT, ActionKind.MONITOR])
@pytest.mark.parametrize("semantics", list(DateSemantics))
@pytest.mark.parametrize(
    ("precision", "day"),
    [
        (DatePrecision.EXACT, dt.date(2026, 11, 19)),
        (DatePrecision.EXACT, TODAY),
        (DatePrecision.MONTH, dt.date(2026, 11, 1)),
        (DatePrecision.MONTH, dt.date(2026, 10, 1)),
        (DatePrecision.QUARTER, dt.date(2026, 10, 1)),
        (DatePrecision.QUARTER, dt.date(2026, 7, 1)),
        (DatePrecision.YEAR, dt.date(2026, 1, 1)),
        (DatePrecision.YEAR, dt.date(2025, 1, 1)),
    ],
)
def test_the_chip_agrees_with_the_overdue_population(kind, semantics, precision, day):
    """CODE-07 acceptance: «Tähtaeg möödas» on this page iff the step is in
    `overdue_q` — the population the work lists count as late."""
    action = _step(kind, semantics, precision, day)
    late = NextAction.objects.filter(pk=action.pk).filter(overdue_q(TODAY)).exists()
    assert _shown(action).missed is late


# ---------------------------------------------------------------------------
# CODE-10 — one escalation day for Haldus and the bell
# ---------------------------------------------------------------------------


from tests.lovable_contract.fixtures import pilot_on, world  # noqa: E402, F401
from tests.lovable_contract.world import AVA, ref  # noqa: E402


def test_haldus_and_the_bell_say_ule_14_paeva_on_the_same_day(world):
    """Regression: CODE-10. On the escalation day (day 14) neither surface says
    «üle 14 päeva»; on day 15 both do."""
    from app.legacy_import.lovable_closure_hold import standing_holds
    from app.matters.website_overview_services import plan_website_overview
    from app.notifications.categories import _closure_hold_overdue

    plan_website_overview(matter=world.matter(ref(1)), actor=world.person(AVA))
    world.lovable.edit(ref(1), hetkeseis="jõustunud", jargmiseks="", tegevuse_tahtaeg=None)
    world.run()
    (hold,) = standing_holds()
    day = hold.escalates_on
    assert day is not None and (day - hold.since).days == 14
    reader = world.person(AVA)
    for today, over in (
        (day - dt.timedelta(days=1), False),
        (day, False),
        (day + dt.timedelta(days=1), True),
    ):
        in_bell = _closure_hold_overdue(reader, today).filter(pk=hold.matter_id).exists()
        assert (hold.escalated(today), in_bell) == (over, over), today

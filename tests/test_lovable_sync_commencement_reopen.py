# ruff: noqa: F811 - pytest fixtures imported from the end-to-end suite are used as arguments
"""A Teema Lovable reopens gets its commencements in the same run (docs/adr/0213 §10).

The defect (28–29.11.2026, Teemad 2026_13, 2025_205, 2026_105): the commencement
decision was planned against the Teema's state **before tonight** (closed), and
written **before** the reopening. The date services refuse a closed file, so a
reopened Teema's commencements were parked as REVIEW_REQUIRED / MATTER_CLOSED
for one night and written only on the next.

The rule these tests pin, by the Teema's state at the moment of the write:

* closed before, open after (a reopening tonight) → written, after `stage:open`;
* open before, closing tonight → written, before `stage:close`;
* closed before and after (also: a closure Lovable asks for that is held) → as
  before — held while closed, written while the Teema stays open.

The world is the end-to-end suite's: a real version-2 package, a real
enrolment, the real nightly run reading a fake Lovable through the real GET-only
transport. ESTIMATE (2026_532) is the Teema: open, one estimated commencement.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.audit.models import ChangeEvent
from app.intelligence.models import MatterImportantDate
from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableSyncRun,
    LovableSyncState,
    SyncMode,
    SyncOutcome,
    SyncRunStatus,
    SyncTrigger,
)
from tests.test_lovable_operational_end_to_end import (  # noqa: F401
    DAY,
    ESTIMATE,
    HOUR,
    NIGHT,
    _commencement_row,
    _night,
    e2e,
    enrolled,
    first_night,
    imported,
)
from tests.test_lovable_operational_import import _sid
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_lovable_sync import _decisions, _matter, cohort  # noqa: F401

pytestmark = pytest.mark.django_db

MATTER_CLOSED = lovable_sync.MATTER_CLOSED
UNREADABLE = lovable_sync.COMMENCEMENT_UNREADABLE


# ---------------------------------------------------------------------------
# The world
# ---------------------------------------------------------------------------


def _source_commencements(world: dict[str, Any]) -> list[dict[str, Any]]:
    return world["source"].commencements


def _estimate_rows(world: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in _source_commencements(world) if c["topic_id"] == _sid(ESTIMATE)]


def _fixed_row(world: dict[str, Any], day: str = "2099-04-01", position: int = 1) -> dict[str, Any]:
    base = _commencement_row(ESTIMATE)
    return {
        **base,
        "id": f"00000000-0000-0000-0c02-{int(ESTIMATE[5:]):012d}",
        "liik": "Kindla kuupäevaga jõustumine",
        "kuupaev": day,
        "position": position,
    }


def _apply_night(world: dict[str, Any], at: Any) -> Any:
    lovable_sync.set_mode(SyncMode.APPLY, reason="test")
    return _night(world, at, SyncTrigger.MANUAL)


@pytest.fixture
def closed_estimate(first_night):
    """ESTIMATE closed by the synchronisation itself («jõustunud», one APPLY night)."""
    world = first_night
    world["source"].edit(ESTIMATE, hetkeseis="jõustunud")
    _night(world, NIGHT + 2 * DAY)  # COMPARE: the closure is planned
    run = _apply_night(world, NIGHT + 2 * DAY + HOUR)
    assert run.verified
    matter = _matter(ESTIMATE)
    assert not matter.is_open
    return {**world, "closing_run": run}


def _dates(reference: str) -> list[str]:
    """The days of the commencements Lovable states and Juristid holds."""
    return sorted(
        str(day)
        for _model, _kind, day, _note in lovable_sync.lovable_commencements(_matter(reference).pk)
    )


def _reopen(world: dict[str, Any], *, rows: list[dict[str, Any]] | None, label: str) -> Any:
    """Lovable reopens ESTIMATE and states `rows` as its commencements."""
    kept = [c for c in _source_commencements(world) if c not in _estimate_rows(world)]
    world["source"].commencements[:] = kept + [copy.deepcopy(r) for r in (rows or [])]
    world["source"].edit(ESTIMATE, hetkeseis=label)
    return _apply_night(world, NIGHT + 3 * DAY)


# ---------------------------------------------------------------------------
# 1–2. Closed → reopened
# ---------------------------------------------------------------------------


def test_a_reopened_teema_gets_its_new_commencement_in_the_same_run(closed_estimate):
    """The 2025_205 / 2026_105 shape: «jõustunud» → «jõustumise ootel» and a stated day."""
    old = _estimate_rows(closed_estimate)
    run = _reopen(
        closed_estimate, rows=[*old, _fixed_row(closed_estimate)], label="jõustumise ootel"
    )
    assert run.verified, run.error
    found = _decisions(run, ESTIMATE)
    assert found["stage"].outcome == SyncOutcome.APPLIED
    assert (found["commencements"].outcome, found["commencements"].reason) == (
        SyncOutcome.APPLIED,
        "",
    )
    assert _matter(ESTIMATE).is_open
    assert _dates(ESTIMATE) == ["2099-03-01", "2099-04-01"]
    assert not run.decisions.filter(
        state__reference=ESTIMATE, outcome=SyncOutcome.REVIEW_REQUIRED
    ).exists()


def test_a_reopened_teema_converges_on_a_single_successful_apply_run(closed_estimate):
    """No second night: the next run finds nothing left to write for this Teema."""
    old = _estimate_rows(closed_estimate)
    first = _reopen(
        closed_estimate, rows=[*old, _fixed_row(closed_estimate)], label="jõustumise ootel"
    )
    assert first.verified
    again = _night(closed_estimate, NIGHT + 4 * DAY, SyncTrigger.MANUAL)
    states = {
        d.field: d.outcome
        for d in again.decisions.filter(state__reference=ESTIMATE)
        if d.field != "*"
    }
    assert set(states.values()) <= {SyncOutcome.UNCHANGED, SyncOutcome.ALREADY_CONVERGED}
    assert again.counts["updated"] == 0


def test_a_reopening_with_an_amended_commencement_cancels_and_adds(closed_estimate):
    """The estimate became a fixed day: the old estimate is cancelled, the new one added."""
    run = _reopen(
        closed_estimate,
        rows=[_fixed_row(closed_estimate, "2099-05-01", 0)],
        label="jõustumise ootel",
    )
    assert run.verified, run.error
    assert _decisions(run, ESTIMATE)["commencements"].outcome == SyncOutcome.APPLIED
    assert _dates(ESTIMATE) == ["2099-05-01"]
    cancelled = MatterImportantDate.objects.filter(
        matter=_matter(ESTIMATE), kind="ESTIMATED_COMMENCEMENT"
    ).exclude(status="ACTIVE")
    assert cancelled.count() == 1  # kept as it was, with its own audited event


def test_a_reopening_with_a_removed_commencement_cancels_it(closed_estimate):
    run = _reopen(closed_estimate, rows=[], label="idee")
    assert run.verified, run.error
    assert _decisions(run, ESTIMATE)["commencements"].outcome == SyncOutcome.APPLIED
    assert _dates(ESTIMATE) == []
    assert _matter(ESTIMATE).is_open


# ---------------------------------------------------------------------------
# 3–5. The other transitions
# ---------------------------------------------------------------------------


def test_a_teema_closing_tonight_still_gets_its_commencement_change_first(first_night):
    """Open → closed with a commencement change in the same run: written before the closure."""
    world = first_night
    world["source"].edit(ESTIMATE, hetkeseis="jõustunud")
    world["source"].commencements.append(_fixed_row(world))
    _night(world, NIGHT + 2 * DAY)
    run = _apply_night(world, NIGHT + 2 * DAY + HOUR)
    assert run.verified, run.error
    found = _decisions(run, ESTIMATE)
    assert found["stage"].outcome == SyncOutcome.APPLIED
    assert found["commencements"].outcome == SyncOutcome.APPLIED
    assert not _matter(ESTIMATE).is_open
    assert "2099-04-01" in _dates(ESTIMATE)
    order = list(
        ChangeEvent.objects.filter(matter=_matter(ESTIMATE))
        .order_by("created_at", "pk")
        .values_list("event_type", flat=True)
    )
    closing = max(i for i, t in enumerate(order) if "CLOS" in t or "STAGE" in t)
    dated = max(i for i, t in enumerate(order) if "DATE" in t)
    assert dated < closing


def test_a_closure_held_for_juristid_only_work_leaves_the_commencements_writable(first_night):
    """The closure is held (TL-02), the Teema stays open: its commencement change is written."""
    import datetime as dt

    from app.workflow.services import add_planned_action

    world = first_night
    matter = _matter(ESTIMATE)
    add_planned_action(
        matter=matter, text="Eelnõude töölaua oma töö", target_date=dt.date(2099, 4, 1)
    )  # a planned Tegevus: Juristid-only work
    world["source"].edit(ESTIMATE, hetkeseis="jõustunud")
    world["source"].commencements.append(_fixed_row(world))
    _night(world, NIGHT + 2 * DAY)
    run = _apply_night(world, NIGHT + 2 * DAY + HOUR)
    found = _decisions(run, ESTIMATE)
    assert found["stage"].outcome == SyncOutcome.REVIEW_REQUIRED
    assert found["stage"].reason == lovable_sync.LOCAL_WORK_AT_CLOSURE
    assert _matter(ESTIMATE).is_open
    assert found["commencements"].outcome == SyncOutcome.APPLIED


def test_a_teema_that_stays_closed_still_holds_its_commencement_change(closed_estimate):
    """Closed before and after: unchanged rule — MATTER_CLOSED, nothing written."""
    world = closed_estimate
    world["source"].commencements.append(_fixed_row(world))
    world["source"].edit(ESTIMATE, hetkeseis="jõustunud")  # still the closing label
    before = _dates(ESTIMATE)
    run = _apply_night(world, NIGHT + 3 * DAY)
    found = _decisions(run, ESTIMATE)
    assert (found["commencements"].outcome, found["commencements"].reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        MATTER_CLOSED,
    )
    assert not _matter(ESTIMATE).is_open
    assert _dates(ESTIMATE) == before


# ---------------------------------------------------------------------------
# 6. Repeated synchronisation (a Teema reopened by a person, nothing new in the source)
# ---------------------------------------------------------------------------


def test_a_second_night_after_a_reopening_changes_nothing(closed_estimate):
    old = _estimate_rows(closed_estimate)
    first = _reopen(
        closed_estimate, rows=[*old, _fixed_row(closed_estimate)], label="jõustumise ootel"
    )
    assert first.verified
    writes = ChangeEvent.objects.filter(matter=_matter(ESTIMATE)).count()
    third = _night(closed_estimate, NIGHT + 4 * DAY, SyncTrigger.MANUAL)
    assert ChangeEvent.objects.filter(matter=_matter(ESTIMATE)).count() == writes
    assert third.counts["updated"] == 0
    assert not third.decisions.filter(
        state__reference=ESTIMATE, outcome=SyncOutcome.REVIEW_REQUIRED
    ).exists()


# ---------------------------------------------------------------------------
# 7. Unreadable commencement data
# ---------------------------------------------------------------------------


def test_an_unreadable_commencement_row_is_held_but_the_reopening_still_happens(closed_estimate):
    bad = {**_fixed_row(closed_estimate), "liik": "Tundmatu liik", "kuupaev": "kolmapäeval"}
    old = _estimate_rows(closed_estimate)
    run = _reopen(closed_estimate, rows=[*old, bad], label="jõustumise ootel")
    found = _decisions(run, ESTIMATE)
    assert found["stage"].outcome == SyncOutcome.APPLIED
    assert _matter(ESTIMATE).is_open
    assert (found["commencements"].outcome, found["commencements"].reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        UNREADABLE,
    )
    assert _dates(ESTIMATE) == ["2099-03-01"]


# ---------------------------------------------------------------------------
# 8. Manually recorded Juristid dates
# ---------------------------------------------------------------------------


def test_a_date_a_person_recorded_in_juristid_survives_the_reopening(closed_estimate):
    from tests import factories

    matter = _matter(ESTIMATE)
    own = factories.ImportantDateFactory(matter=matter)
    old = _estimate_rows(closed_estimate)
    run = _reopen(
        closed_estimate, rows=[*old, _fixed_row(closed_estimate)], label="jõustumise ootel"
    )
    assert run.verified, run.error
    own.refresh_from_db()
    assert own.status == "ACTIVE"  # the person's own date is neither cancelled nor rewritten


# ---------------------------------------------------------------------------
# 9. Read-back failure, transaction, baseline
# ---------------------------------------------------------------------------


def test_a_failed_read_back_keeps_the_written_reopening_and_advances_no_further(
    closed_estimate, monkeypatch
):
    old = _estimate_rows(closed_estimate)
    state = LovableSyncState.objects.get(reference=ESTIMATE)
    baseline_before = copy.deepcopy(state.applied)
    monkeypatch.setattr(lovable_sync, "verify_matter", lambda plan: False)
    closed_estimate["source"].commencements.append(_fixed_row(closed_estimate))
    closed_estimate["source"].edit(ESTIMATE, hetkeseis="jõustumise ootel")
    lovable_sync.set_mode(SyncMode.APPLY, reason="test")
    with pytest.raises(AssertionError):  # `_night` refuses a FAILED run, as it should
        _night(closed_estimate, NIGHT + 3 * DAY, SyncTrigger.MANUAL)
    run = LovableSyncRun.objects.latest("started_at")
    assert not run.verified and run.error.startswith("VERIFY:")
    assert old  # the world had its estimate
    # The Teema's write was one transaction: the reopening and the date landed together.
    assert _matter(ESTIMATE).is_open
    assert "2099-04-01" in _dates(ESTIMATE)
    # And the baseline moved with that write, as for every written Teema: the failed
    # run's own reading is not the next night's baseline (comparable snapshots), the
    # applied record is.
    state.refresh_from_db()
    assert state.applied != baseline_before


def test_an_error_in_a_later_write_rolls_the_whole_teema_back(closed_estimate, monkeypatch):
    """Reopening + commencement + the step are one transaction: nothing half-written."""
    old = _estimate_rows(closed_estimate)
    state = LovableSyncState.objects.get(reference=ESTIMATE)
    baseline_before = copy.deepcopy(state.applied)
    real = lovable_sync._apply_authoritative
    seen: list[str] = []

    def failing(decision: Any, **kw: Any) -> Any:
        seen.append(decision.field)
        if decision.field == "commencements":
            raise RuntimeError("boom after the reopening")
        return real(decision, **kw)

    monkeypatch.setattr(lovable_sync, "_apply_authoritative", failing)
    closed_estimate["source"].commencements[:] = [
        *[c for c in _source_commencements(closed_estimate) if c not in old],
        *old,
        _fixed_row(closed_estimate),
    ]
    closed_estimate["source"].edit(ESTIMATE, hetkeseis="jõustumise ootel")
    lovable_sync.set_mode(SyncMode.APPLY, reason="test")
    with pytest.raises(AssertionError):  # the run is FAILED, which `_night` refuses
        _night(closed_estimate, NIGHT + 3 * DAY, SyncTrigger.MANUAL)
    assert LovableSyncRun.objects.latest("started_at").status == SyncRunStatus.FAILED
    assert "commencements" in seen
    assert not _matter(ESTIMATE).is_open  # the reopening did not survive the failed write
    state.refresh_from_db()
    assert state.applied == baseline_before


def test_the_write_order_puts_commencements_between_the_reopening_and_the_closure():
    order = lovable_sync.AUTHORITATIVE_ORDER
    assert order.index("stage:open") < order.index("commencements") < order.index("stage:close")
    assert order.index("continuation:open") < order.index("commencements")


# ---------------------------------------------------------------------------
# The engine's own rule, pinned without a database
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("closed_before", "closed_after", "writable"),
    [
        (True, False, True),  # reopened tonight
        (False, True, True),  # closes tonight: written before the closure
        (False, False, True),  # open throughout
        (True, True, False),  # closed throughout
    ],
)
def test_the_commencement_writable_rule(closed_before, closed_after, writable):
    assert (not lovable_sync.commencements_closed(closed_before, closed_after)) is writable

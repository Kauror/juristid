# ruff: noqa: F811 - pytest fixtures imported from the sync suites are used as arguments
"""An open register Teema is a full record on the work surfaces (docs/adr/0213 §16).

The defect (audit r99, DATA-03): a register Teema the import created closed is an
archive record (`RecordMode.ARCHIVE`). When Lovable reopened one, the engine
reopened it and left it ARCHIVE — open, with an open step, but on no desk and in
no «avatud teemat» count, because every work surface reads open FULL Teemad
(`work_items.full_matters`). Live on 29.11.2026: 2025_205 and 2026_105. Only a
historical (`lovable-history`) Teema was promoted when Lovable reopened it.

The rule these tests pin, by the Teema's state and Lovable's scope tonight:

* a register Teema Lovable reopens inside its operational scope is reopened and
  promoted in the same write (and its commencements still follow the reopening);
* one an earlier night reopened without promoting is promoted on the next normal
  run with Lovable's values unchanged (`OPEN_ARCHIVE_PROMOTED`) — then nothing;
* outside the scope nothing is reopened or promoted (`REGISTER_OPEN_OUTSIDE_SCOPE`);
* a closed archive record stays one; a held lifecycle holds the promotion; the
  Teemad-written breaker and COMPARE defer it, never lose it;
* the historical register keeps its own rule (`HISTORY_REOPENED_OUTSIDE_SCOPE`,
  `MembershipBasis.MOVED`).

The world is a small `lovable-register` cohort built the way production's was (a
synthetic package applied through `lovable_pilot`, enrolled as the register) with
a fake Lovable behind the real GET-only reading. Every title and name is invented.
"""

from __future__ import annotations

import copy
import datetime as dt
from typing import Any

import pytest

from app.audit.models import ChangeEvent
from app.legacy_import import lovable_sync
from app.legacy_import.lovable_pilot import PILOT, REGISTER_COHORT, build_plan
from app.legacy_import.lovable_sync_labels import LOVABLE_REASONS
from app.legacy_import.lovable_sync_models import (
    LovableSyncDecision,
    LovableSyncMembership,
    LovableSyncState,
    SyncMode,
    SyncOutcome,
    SyncRunStatus,
)
from app.legacy_import.models import EvidencePilotRecord
from app.matters import work_items
from app.matters.enums import RecordMode
from app.matters.models import Matter
from app.matters.my_work import build_my_work
from app.workflow.enums import ActionStatus
from app.workflow.models import NextAction
from tests.test_lovable_pilot import _apply, _package, pilot_on, world  # noqa: F401
from tests.test_lovable_sync import _decisions, _matter, _run
from tests.test_ls_b_engine import Source, _id, _register_topic, _row, _step
from tests.test_r4_authority import _at as _r4_at
from tests.test_r4_authority import _history, reference  # noqa: F401

pytestmark = pytest.mark.django_db

TALLINN = lovable_sync.TALLINN
NIGHT = dt.datetime(2026, 11, 30, 0, 15, tzinfo=TALLINN)
DAY = dt.timedelta(days=1)
#: The day the desk is read on (the nights are 30.11 onwards).
TODAY = dt.date(2026, 12, 3)

#: Closed archive records of the register, as the import created them.
REOPEN = "2026_105"  # Lovable reopens it inside the scope (the future case)
EARLIER = "2026_205"  # reopened on an earlier night, before the fix (2025_205's shape)
OUTSIDE = "2026_106"  # reopened by Lovable outside its operational scope
CLOSED = "2026_107"  # stays closed
#: An open full register Teema: the control.
WORKING = "2026_253"

#: What Lovable says once it has reopened a topic: an open stage and a step whose
#: day has passed by `TODAY`, so it is on the owner's desk as overdue.
REOPENED = {
    "hetkeseis": "jõustumise ootel",
    "jargmiseks": "Saadan arvamuse ministeeriumile",
    "tegevuse_tahtaeg": "2026-12-01",
}


def _archive_topic(reference: str) -> dict[str, Any]:
    return _register_topic(
        reference,
        _row(reference, hetkeseis="jõustunud"),
        status_raw="jõustunud",
        stage="in_force",
        lifecycle="INACTIVE",
        disposition="COMPLETED",
        next_action=None,
    )


@pytest.fixture
def register(world, pilot_on):
    """Four closed archive register Teemad and one open full one, enrolled, APPLY."""
    topics = [
        *(_archive_topic(ref) for ref in (REOPEN, EARLIER, OUTSIDE, CLOSED)),
        _register_topic(
            WORKING,
            _row(WORKING, jargmiseks="Ootan II lugemist", tegevuse_tahtaeg="2099-06-01"),
            next_action=_step("WAIT", "Ootan II lugemist", "2099-06-01"),
        ),
    ]
    package = _package(*topics)
    package["snapshot"]["highest_reference"] = {"2026": 260}
    package["reserve_through"] = {"2026": 260}
    digest = build_plan(package).digest
    _apply(package)
    EvidencePilotRecord.objects.filter(package_sha256=digest).update(pilot=REGISTER_COHORT)
    lovable_sync.enroll(
        cohort=REGISTER_COHORT,
        package_sha256=digest,
        expect=len(topics),
        reason="Lovable'i register (arhiivikirjete testmaailm)",
        replaces=[PILOT],
    )
    lovable_sync.set_mode(SyncMode.APPLY, reason="test")
    source = Source()
    for topic in topics:
        source.put(topic["source"]["id"], copy.deepcopy(topic["source"]["row"]), version=3)
    state = {"source": source, "world": world, "night": 0}
    quiet = _night(state)
    assert quiet.status == SyncRunStatus.SUCCEEDED, quiet.error
    for ref in (REOPEN, EARLIER, OUTSIDE, CLOSED):
        matter = _matter(ref)
        assert (matter.is_open, matter.record_mode) == (False, RecordMode.ARCHIVE), ref
    assert _matter(WORKING).record_mode == RecordMode.FULL
    return state


def _night(state: dict[str, Any], **kw: Any) -> Any:
    run = _run(state, at=NIGHT + state["night"] * DAY, **kw)
    state["night"] += 1
    return run


def _reopened_before_the_fix(register: dict[str, Any], monkeypatch, reference: str) -> None:
    """Lovable reopens ``reference``, and a night under the r99 rule (no promotion
    for the register) writes it: open, with Lovable's step, still ARCHIVE."""
    register["source"].edit(reference, **REOPENED)
    with monkeypatch.context() as patched:
        patched.setattr(lovable_sync, "_is_archive_record", lambda _state: False)
        run = _night(register)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert _decisions(run, reference)["stage"].outcome == SyncOutcome.APPLIED
    matter = _matter(reference)
    assert (matter.is_open, matter.record_mode) == (True, RecordMode.ARCHIVE)
    assert _open_step(reference) is not None
    assert not _at_work(reference), "the defect as production had it: off every desk"


def _open_step(reference: str) -> NextAction | None:
    return NextAction.objects.filter(matter=_matter(reference), status=ActionStatus.OPEN).first()


def _at_work(reference: str) -> bool:
    """On the owner's work surfaces: an open Teema of theirs, and on their desk."""
    matter = _matter(reference)
    owner = matter.owner
    assert owner is not None, reference
    in_open = work_items.open_matters(owner).filter(pk=matter.pk).exists()
    on_desk = any(item.matter.pk == matter.pk for item in build_my_work(owner, TODAY).items)
    return in_open and on_desk


def _promotions(reference: str) -> list[ChangeEvent]:
    return list(ChangeEvent.objects.filter(matter=_matter(reference), event_type="MATTER_PROMOTED"))


def _quiet(run: Any) -> None:
    """A night that writes nothing at all."""
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert not run.decisions.filter(outcome=SyncOutcome.APPLIED).exists()


# ---------------------------------------------------------------------------
# 1. The future case: Lovable reopens a register archive record inside its scope
# ---------------------------------------------------------------------------


def test_a_register_archive_record_lovable_reopens_is_promoted_onto_the_owners_desk(register):
    source = register["source"]
    source.commencements.append(
        {
            "id": f"{REOPEN}-1",
            "topic_id": _id(REOPEN),
            "liik": "Kindla kuupäevaga jõustumine",
            "kuupaev": "2099-04-01",
            "tapsustus": "",
            "position": 1,
        }
    )
    source.edit(REOPEN, **REOPENED)
    events = ChangeEvent.objects.count()
    run = _night(register)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert run.verified
    found = _decisions(run, REOPEN)
    assert (found["stage"].outcome, found["stage"].reason) == (SyncOutcome.APPLIED, "")
    matter = _matter(REOPEN)
    assert (matter.is_open, matter.stage.key, matter.record_mode) == (
        True,
        "awaiting_entry",
        RecordMode.FULL,
    )
    assert _open_step(REOPEN).text == "Saadan arvamuse ministeeriumile"
    assert _at_work(REOPEN)
    # The r99 reopen-order fix still holds: the commencement is written tonight.
    assert found["commencements"].outcome == SyncOutcome.APPLIED
    # Provenance: one MATTER_PROMOTED by the synchronisation, carrying the run.
    (promoted,) = _promotions(REOPEN)
    assert promoted.actor_id is None
    assert promoted.payload["sync_run"] == str(run.pk)
    assert promoted.payload["to_record_mode"] == RecordMode.FULL
    assert ChangeEvent.objects.count() > events
    # Still the register's: no cohort move, no MOVED membership.
    state = LovableSyncState.objects.get(matter=matter)
    assert state.cohort == REGISTER_COHORT
    assert not LovableSyncMembership.objects.filter(matter=matter, basis="MOVED").exists()
    # The control Teema and the closed archive record are untouched.
    assert _matter(WORKING).record_mode == RecordMode.FULL
    assert (_matter(CLOSED).is_open, _matter(CLOSED).record_mode) == (False, RecordMode.ARCHIVE)
    # 5. The next night writes nothing.
    before = ChangeEvent.objects.count()
    _quiet(_night(register))
    assert ChangeEvent.objects.count() == before


# ---------------------------------------------------------------------------
# 2. Already open as an archive record, Lovable unchanged: settled on the next run
# ---------------------------------------------------------------------------


def test_an_open_archive_record_is_promoted_on_the_next_run_with_lovable_unchanged(
    register, monkeypatch
):
    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    version = next(r for r in register["source"].rows.values() if r["nr"] == EARLIER)["version"]
    before_run = list(
        ChangeEvent.objects.filter(matter=_matter(EARLIER)).values_list("pk", flat=True)
    )
    run = _night(register)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert run.verified
    # Lovable did not change: the version is the one the reopening was read at.
    assert (
        next(r for r in register["source"].rows.values() if r["nr"] == EARLIER)["version"]
        == version
    )
    stage = _decisions(run, EARLIER)["stage"]
    assert (stage.outcome, stage.reason) == (
        SyncOutcome.APPLIED,
        lovable_sync.OPEN_ARCHIVE_PROMOTED,
    )
    assert LOVABLE_REASONS[lovable_sync.OPEN_ARCHIVE_PROMOTED]
    matter = _matter(EARLIER)
    assert (matter.is_open, matter.record_mode) == (True, RecordMode.FULL)
    assert _at_work(EARLIER)
    # Only the record changed: no stage move, no new step, no second reopening.
    tonight = ChangeEvent.objects.filter(matter=matter).exclude(pk__in=before_run)
    assert list(tonight.values_list("event_type", flat=True)) == ["MATTER_PROMOTED"]
    assert tonight.get().payload["sync_run"] == str(run.pk)
    # It is a change, never a restore: it counted against the Teemad-written limit.
    assert run.counts.get("changed_restores", 0) == 0
    # 5. Idempotent: the second night after the promotion writes nothing.
    before = ChangeEvent.objects.count()
    _quiet(_night(register))
    _quiet(_night(register))
    assert ChangeEvent.objects.count() == before
    assert len(_promotions(EARLIER)) == 1


# ---------------------------------------------------------------------------
# 3. Outside Lovable's operational scope: held, never promoted
# ---------------------------------------------------------------------------


def test_an_open_archive_record_outside_the_scope_is_held_not_promoted(register, monkeypatch):
    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    register["source"].edit(EARLIER, operatiivne_ulatus=False)
    for _ in range(2):  # held every night it stands, nothing written
        events = ChangeEvent.objects.filter(matter=_matter(EARLIER)).count()
        run = _night(register)
        assert run.status == SyncRunStatus.SUCCEEDED, run.error
        stage = _decisions(run, EARLIER)["stage"]
        assert (stage.outcome, stage.reason) == (
            SyncOutcome.REVIEW_REQUIRED,
            lovable_sync.REGISTER_OPEN_OUTSIDE_SCOPE,
        )
        matter = _matter(EARLIER)
        assert (matter.is_open, matter.record_mode) == (True, RecordMode.ARCHIVE)
        assert not _promotions(EARLIER)
        assert ChangeEvent.objects.filter(matter=matter).count() == events
    assert lovable_sync.TECHNICAL_HOLDS[lovable_sync.REGISTER_OPEN_OUTSIDE_SCOPE]
    assert LOVABLE_REASONS[lovable_sync.REGISTER_OPEN_OUTSIDE_SCOPE]
    # Back inside the scope, it settles.
    register["source"].edit(EARLIER, operatiivne_ulatus=True)
    run = _night(register)
    assert _decisions(run, EARLIER)["stage"].outcome == SyncOutcome.APPLIED
    assert _matter(EARLIER).record_mode == RecordMode.FULL


def test_a_reopening_outside_the_scope_is_held_and_the_archive_record_stays_closed(register):
    register["source"].edit(OUTSIDE, operatiivne_ulatus=False, **REOPENED)
    run = _night(register)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    stage = _decisions(run, OUTSIDE)["stage"]
    assert (stage.outcome, stage.reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        lovable_sync.REGISTER_OPEN_OUTSIDE_SCOPE,
    )
    matter = _matter(OUTSIDE)
    assert (matter.is_open, matter.record_mode) == (False, RecordMode.ARCHIVE)
    assert _open_step(OUTSIDE) is None
    assert not _promotions(OUTSIDE)


# ---------------------------------------------------------------------------
# 4. What is not promoted
# ---------------------------------------------------------------------------


def test_a_closed_archive_record_stays_closed_archive_whatever_else_changes(register):
    register["source"].edit(CLOSED, teema="Arhiivikirje uus pealkiri")
    run = _night(register)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    found = _decisions(run, CLOSED)
    assert found["title"].outcome == SyncOutcome.APPLIED
    stage = found.get("stage")  # an unchanged decision is not stored
    assert stage is None or stage.outcome in (
        SyncOutcome.UNCHANGED,
        SyncOutcome.ALREADY_CONVERGED,
    )
    matter = _matter(CLOSED)
    assert (matter.is_open, matter.record_mode) == (False, RecordMode.ARCHIVE)
    assert matter.title == "Arhiivikirje uus pealkiri"
    assert not _promotions(CLOSED)


def test_a_held_lifecycle_holds_the_promotion_with_it(register, monkeypatch):
    """A technical hold of the lifecycle (an unmapped label) is never written over."""
    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    register["source"].edit(EARLIER, hetkeseis="Täiesti tundmatu seis")
    run = _night(register)
    stage = _decisions(run, EARLIER)["stage"]
    assert (stage.outcome, stage.reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        lovable_sync.STAGE_UNMAPPED,
    )
    assert _matter(EARLIER).record_mode == RecordMode.ARCHIVE
    assert not _promotions(EARLIER)


def test_a_closure_held_for_juristid_only_work_is_not_promoted(register, monkeypatch):
    """TL-02: Lovable closes the open archive record while it holds Juristid-only
    work — the closure is held (`LOCAL_WORK_AT_CLOSURE`), and nothing promotes a
    Teema Lovable says is finished."""
    from app.workflow.services import add_planned_action

    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    add_planned_action(
        matter=_matter(EARLIER), text="Eelnõude töölaua oma töö", target_date=dt.date(2099, 4, 1)
    )
    register["source"].edit(EARLIER, hetkeseis="jõustunud", jargmiseks="", tegevuse_tahtaeg=None)
    run = _night(register)
    stage = _decisions(run, EARLIER)["stage"]
    assert (stage.outcome, stage.reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        lovable_sync.LOCAL_WORK_AT_CLOSURE,
    )
    matter = _matter(EARLIER)
    assert (matter.is_open, matter.record_mode) == (True, RecordMode.ARCHIVE)
    assert not _promotions(EARLIER)


# ---------------------------------------------------------------------------
# 5. The limits and COMPARE defer a promotion, never lose it
# ---------------------------------------------------------------------------


def test_a_night_over_the_changed_limit_defers_the_promotion_to_the_next(register, monkeypatch):
    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    monkeypatch.setattr(lovable_sync, "MAX_CHANGED_MATTERS", 0)
    held = _night(register)
    assert (held.status, held.error) == (SyncRunStatus.REVIEW_ONLY, lovable_sync.BREAKER)
    assert _matter(EARLIER).record_mode == RecordMode.ARCHIVE
    assert not _promotions(EARLIER)
    monkeypatch.setattr(lovable_sync, "MAX_CHANGED_MATTERS", 100)
    run = _night(register)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert _decisions(run, EARLIER)["stage"].outcome == SyncOutcome.APPLIED
    assert _matter(EARLIER).record_mode == RecordMode.FULL
    assert _at_work(EARLIER)


def test_compare_plans_the_promotion_and_writes_nothing(register, monkeypatch):
    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    lovable_sync.set_mode(SyncMode.COMPARE, reason="test")
    events = ChangeEvent.objects.count()
    run = _night(register)
    assert run.status in (SyncRunStatus.SUCCEEDED, SyncRunStatus.REVIEW_ONLY), run.error
    stage = _decisions(run, EARLIER)["stage"]
    assert stage.outcome != SyncOutcome.APPLIED
    assert stage.reason == lovable_sync.OPEN_ARCHIVE_PROMOTED
    assert ChangeEvent.objects.count() == events
    assert _matter(EARLIER).record_mode == RecordMode.ARCHIVE
    # The first APPLY night after it writes it.
    lovable_sync.set_mode(SyncMode.APPLY, reason="test")
    run = _night(register)
    assert _decisions(run, EARLIER)["stage"].outcome == SyncOutcome.APPLIED
    assert _matter(EARLIER).record_mode == RecordMode.FULL


# ---------------------------------------------------------------------------
# 6. The historical register keeps its own rule
# ---------------------------------------------------------------------------


def test_the_history_cohort_rule_is_unchanged_by_the_register_rule(reference):
    """A `lovable-history` Teema never takes the register's rule: an open label on
    a closed archive record stays converged; reopened inside the scope it moves to
    the register (`MOVED`); outside it is held `HISTORY_REOPENED_OUTSIDE_SCOPE` —
    exactly as before (`tests/test_r4_authority.py` pins the rest)."""
    from app.legacy_import.lovable_pilot import HISTORY_COHORT
    from app.legacy_import.lovable_sync_models import MembershipBasis

    _history(reference, {"2026_103": {}, "2026_104": {}, "2026_108": {"hetkeseis": "Riigikogus"}})
    first = _run(reference, at=_r4_at(0))
    assert first.status == SyncRunStatus.SUCCEEDED, first.error
    reference["source"].edit("2026_103", hetkeseis="Riigikogus", operatiivne_ulatus=True)
    reference["source"].edit("2026_104", hetkeseis="Riigikogus")  # outside the scope
    run = _run(reference, at=_r4_at(1))
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    reasons = set(run.decisions.values_list("reason", flat=True))
    assert lovable_sync.OPEN_ARCHIVE_PROMOTED not in reasons
    assert lovable_sync.REGISTER_OPEN_OUTSIDE_SCOPE not in reasons
    moved = _matter("2026_103")
    assert (moved.is_open, moved.record_mode) == (True, RecordMode.FULL)
    assert (
        LovableSyncMembership.objects.get(matter=moved, cohort=REGISTER_COHORT).basis
        == MembershipBasis.MOVED
    )
    outside = _decisions(run, "2026_104")["stage"]
    assert (outside.outcome, outside.reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        lovable_sync.HISTORY_REOPENED_OUTSIDE_SCOPE,
    )
    still = _matter("2026_108")
    assert (still.is_open, still.record_mode) == (False, RecordMode.ARCHIVE)
    assert LovableSyncState.objects.get(matter=still).cohort == HISTORY_COHORT


def test_every_decision_of_a_promotion_is_recorded_with_its_run(register, monkeypatch):
    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    run = _night(register)
    row = LovableSyncDecision.objects.get(run=run, state__reference=EARLIER, field="stage")
    assert (row.outcome, row.reason) == (SyncOutcome.APPLIED, lovable_sync.OPEN_ARCHIVE_PROMOTED)
    assert row.current["open"] is True
    assert row.idempotency_key
    assert Matter.objects.get(pk=_matter(EARLIER).pk).origin == "PROMOTED_LEGACY"


# ---------------------------------------------------------------------------
# 7. The parity oracle sees no new difference in a promoted Teema
# ---------------------------------------------------------------------------


def test_the_parity_oracle_reads_a_promoted_teema_exactly_as_before(register, monkeypatch):
    """The independent oracle (`app.legacy_import.parity.oracle`) compares Lovable's
    fields — lifecycle, stage, step and the rest — and not the record mode: the
    promotion changes no verdict, and the reopened Teema's lifecycle, stage and
    step match Lovable before and after it."""
    from app.legacy_import.parity import oracle

    _reopened_before_the_fix(register, monkeypatch, EARLIER)

    def verdicts() -> dict[str, str]:
        return {
            c.field: c.verdict
            for c in oracle.compare(register["source"], today=TODAY, references=[EARLIER])
        }

    before = verdicts()
    run = _night(register)
    assert _decisions(run, EARLIER)["stage"].outcome == SyncOutcome.APPLIED
    assert _matter(EARLIER).record_mode == RecordMode.FULL
    after = verdicts()
    assert after == before
    assert {after[name] for name in ("lifecycle", "stage", "step")} == {oracle.MATCH}


def test_a_local_closure_put_back_with_the_promotion_counts_as_a_change(register, monkeypatch):
    """A lawyer closed the open archive record in Juristid; Lovable still has it
    open. The reopening restores Lovable's lifecycle, but the promotion makes it a
    change (`OPEN_ARCHIVE_PROMOTED`), never a restore-only Teema: it counts
    against the ordinary Teemad-written limit."""
    from app.matters.closure_services import close_matter
    from app.workflow.enums import Disposition

    _reopened_before_the_fix(register, monkeypatch, EARLIER)
    close_matter(
        matter=_matter(EARLIER),
        disposition=Disposition.OTHER,
        actor=None,
        follow_ups_confirmed=True,
    )
    monkeypatch.setattr(lovable_sync, "MAX_CHANGED_MATTERS", 0)
    held = _night(register)
    assert (held.status, held.error) == (SyncRunStatus.REVIEW_ONLY, lovable_sync.BREAKER)
    assert not _matter(EARLIER).is_open
    monkeypatch.setattr(lovable_sync, "MAX_CHANGED_MATTERS", 100)
    run = _night(register)
    stage = _decisions(run, EARLIER)["stage"]
    assert (stage.outcome, stage.reason) == (
        SyncOutcome.APPLIED,
        lovable_sync.OPEN_ARCHIVE_PROMOTED,
    )
    matter = _matter(EARLIER)
    assert (matter.is_open, matter.record_mode) == (True, RecordMode.FULL)
    assert _at_work(EARLIER)

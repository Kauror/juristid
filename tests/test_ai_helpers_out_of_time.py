"""The nightly step's time running out is a wait, never a failure or a used-up try.

Docs: docs/adr/0255 amendment 24.12.2026. The helper stops, the rest of tonight's items are
counted as waiting, and the night's result says so; several nights in a row is a problem.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from django.utils import timezone

from app.ai_helpers import (
    addressees,
    bill_changes,
    koda_said,
    outcomes,
    past_positions,
    positions,
    runner,
    spend,
    stage_adopted,
    stage_ministry,
    stage_riigikogu,
    switches,
    valdkond,
)
from app.ai_helpers.enums import Helper, ListingState
from app.ai_helpers.models import OpinionListing, PastPositions
from app.core import nightly_outcome as no
from app.core.models import NightlyStepRecord
from app.register_watch.sources import http
from app.riigikogu import bills, client
from tests import factories
from tests import test_ai_helper_past_positions as past
from tests import test_ai_helper_proposal_listing as listing
from tests.test_ai_helper_koda_said import _sent
from tests.test_register_ai_call_characterization import FakeClient

pytestmark = pytest.mark.django_db


class Clock:
    """The step's seconds left, as `http.remaining` gives them."""

    def __init__(self, monkeypatch: Any, left: float) -> None:
        self.left = left
        monkeypatch.setattr(http, "remaining", lambda: self.left)


def _cut(clock: Clock) -> FakeClient:
    """A model whose request is cut off by the step's time."""

    def answer(request: Any) -> Any:
        clock.left = 0.0
        raise TimeoutError

    return FakeClient(answer)


def _broken() -> FakeClient:
    def answer(request: Any) -> Any:
        raise TimeoutError

    return FakeClient(answer)


# -- the runner ------------------------------------------------------------------------------


def test_no_request_starts_with_too_little_time_left(monkeypatch):
    clock = Clock(monkeypatch, runner.LEAST_SECONDS)
    result = runner.Result(Helper.VALDKOND)
    assert runner.may_ask(result) and not result.out_of_time
    clock.left = runner.LEAST_SECONDS - 1
    assert not runner.may_ask(result) and not runner.may_ask(result)
    assert result.out_of_time and not result.stopped and result.notes == [http.OUT_OF_TIME]


def test_the_spending_limit_is_said_first(monkeypatch):
    Clock(monkeypatch, 0)
    gate = spend.Gate()
    gate.closed = True
    monkeypatch.setattr(runner, "_gate", gate)
    result = runner.Result(Helper.VALDKOND)
    assert not runner.may_ask(result)
    assert result.stopped and not result.out_of_time


def test_only_the_steps_own_time_makes_a_failure_a_wait(monkeypatch):
    clock = Clock(monkeypatch, 300)
    result = runner.Result(Helper.POSITIONS)
    # One slow download's own limit is that download's failure while the step has time.
    assert not runner.cut_short(result, http.DeadlineExceeded("x"))
    assert not runner.cut_short(result, client.BudgetExceeded("x"))
    assert runner.cut_short(result, client.OutOfTime("x"))
    clock.left = 0
    assert runner.cut_short(runner.Result(Helper.POSITIONS))
    monkeypatch.setattr(http, "remaining", lambda: None)  # «Käivita kohe»: no step
    assert not runner.cut_short(runner.Result(Helper.POSITIONS))


# -- the two with a limited number of tries --------------------------------------------------


@pytest.mark.parametrize("left", [0.0, 300.0])
def test_a_teema_loses_no_try_to_the_time(specialist, monkeypatch, left):
    past._pair(specialist)
    past._matter(specialist, "Jäätmeseaduse muutmine ja teised", 940)
    clock = Clock(monkeypatch, left)
    model = _cut(clock)
    result = past._run(model)
    assert len(model.requests) == (1 if left else 0)
    assert result.failed == 0 and result.out_of_time and result.waiting == result.considered
    assert not PastPositions.objects.filter(status=ListingState.FAILED).exists()


def test_a_teema_tried_before_keeps_its_count(specialist, monkeypatch):
    current, _earlier = past._pair(specialist)
    past._run(_broken())
    row = PastPositions.objects.get(matter=current)
    assert (row.status, row.attempts) == (ListingState.FAILED, 1)
    past._run(_cut(Clock(monkeypatch, 300)))
    row.refresh_from_db()
    assert row.attempts == 1


@pytest.mark.parametrize("left", [0.0, 300.0])
def test_an_opinions_listing_loses_no_try_to_the_time(settings, monkeypatch, left):
    _sent(listing.TEXT)
    _sent(listing.TEXT)
    switch = listing._on()
    clock = Clock(monkeypatch, left)
    model = _cut(clock)
    result = listing._run(switch, model)
    assert len(model.requests) == (1 if left else 0)
    assert result.failed == 0 and result.out_of_time and result.waiting == 2
    assert not OpinionListing.objects.exists()


def test_a_real_failure_still_uses_a_try(monkeypatch):
    submission = _sent(listing.TEXT)
    switch = listing._on()
    Clock(monkeypatch, 300)
    result = listing._run(switch, _broken())
    assert result.failed == 1 and not result.out_of_time and result.waiting == 0
    assert OpinionListing.objects.get(submission=submission).attempts == 1


# -- the others ------------------------------------------------------------------------------


@pytest.mark.parametrize("left", [0.0, 300.0])
@pytest.mark.parametrize("module", [koda_said, addressees])
def test_the_opinion_helpers_leave_the_rest(monkeypatch, module, left):
    opinions = [_sent(listing.TEXT) for _ in range(3)]
    monkeypatch.setattr(module, "eligible", lambda switch, **kw: opinions)
    clock = Clock(monkeypatch, left)
    model = _cut(clock)
    result = module.run(switches.switch_for(Helper.KODA_SAID), 2, False, model)
    assert len(model.requests) == (1 if left else 0)
    assert (result.failed, result.waiting, result.out_of_time) == (0, 2, True)


@pytest.mark.parametrize("left", [0.0, 300.0])
def test_the_valdkond_helper_leaves_the_rest(monkeypatch, left):
    from app.matters.models import Matter

    factories.MatterFactory(title="Maksuseaduse muudatus")
    monkeypatch.setattr(valdkond, "eligible", lambda switch: Matter.objects.all())
    clock = Clock(monkeypatch, left)
    result = valdkond.run(switches.switch_for(Helper.VALDKOND), 5, False, _cut(clock))
    assert (result.failed, result.waiting, result.out_of_time) == (0, 1, True)


def _bills(monkeypatch: Any, clock: Clock) -> list[str]:
    """Three bills: the first is read, the second's reading is cut off by the time."""
    read: list[str] = []

    def fake(bill_uuid: Any, budget: Any = None) -> Any:
        read.append(str(bill_uuid))
        if len(read) == 1:
            raise client.FetchError("one bill's own failure")
        clock.left = 0.0
        raise client.OutOfTime("x")

    monkeypatch.setattr(bills, "read", fake)
    return read


def _is_waiting(result: runner.Result, read: list[str]) -> None:
    assert len(read) == 2
    assert (result.considered, result.failed, result.waiting) == (3, 1, 2)
    assert result.out_of_time and not result.stopped


@pytest.mark.parametrize("module", [positions, bill_changes])
def test_the_bill_helpers_leave_the_rest(monkeypatch, module):
    uuids = [str(uuid.uuid4()) for _ in range(3)]
    name = "followed_uuids" if module is positions else "linked_uuids"
    monkeypatch.setattr(module, name, lambda *a: uuids)
    read = _bills(monkeypatch, Clock(monkeypatch, 300))
    helper = Helper.POSITIONS if module is positions else Helper.BILL_CHANGES
    _is_waiting(module.run(switches.switch_for(helper), 5, False, object()), read)


@pytest.mark.parametrize(
    ("module", "name"),
    [(stage_ministry, "due"), (stage_adopted, "candidates"), (stage_riigikogu, "followed")],
)
def test_the_outcome_stages_leave_the_rest(monkeypatch, module, name):
    from app.riigikogu.models import Bill

    rows = [
        Bill.objects.create(uuid=uuid.uuid4(), mark=n, type_code="SE", membership=15, title="X")
        for n in (1, 2, 3)
    ]
    picked: list[Any] = (
        [stage_riigikogu.Followed(b, []) for b in rows]
        if module is stage_riigikogu
        else [(b, []) for b in rows]
    )
    monkeypatch.setattr(module, name, lambda *a: picked)
    checked: list[Any] = []
    monkeypatch.setattr(outcomes, "mark_checked", lambda bill, stage: checked.append(bill))
    read = _bills(monkeypatch, Clock(monkeypatch, 300))
    result = runner.Result(Helper.OUTCOMES)
    module.step(switches.switch_for(Helper.OUTCOMES), 5, False, None, result)
    _is_waiting(result, read)
    assert checked == []
    # A later stage of the same night takes nothing up and counts its own as waiting.
    module.step(switches.switch_for(Helper.OUTCOMES), 5, False, None, result)
    assert len(read) == 2 and result.waiting == 5


# -- the order -------------------------------------------------------------------------------


def test_earlier_positions_come_before_what_downloads_from_the_riigikogu():
    order = list(runner.NIGHTLY)
    assert order.index(Helper.PAST_POSITIONS) < order.index(Helper.POSITIONS)
    assert order.index(Helper.POSITIONS) < order.index(Helper.OUTCOMES)
    assert past_positions.SERVICE in spend.SERVICES


# -- the night's result ----------------------------------------------------------------------

NIGHT = dt.datetime(2026, 12, 25, 22, 0, tzinfo=dt.UTC)


def _reported(sent: int = 4, failed: int = 0, **waiting: int) -> dict[str, Any]:
    return {
        "helpers": [
            {"helper": "VALDKOND", "state": "tehtud", "sent": sent, "kept": 1, "failed": failed}
        ],
        "failed": [],
        "stopped": [],
        "out_of_time": waiting,
    }


def _verdict(reported: dict[str, Any], since: dt.datetime = NIGHT) -> no.StepOutcome:
    return no.classify("ai-helpers", since=since, rc=0, reported=reported)


def _record(nights_ago: int, *, manual: bool = False, **waiting: int) -> None:
    NightlyStepRecord.objects.create(
        cycle_start=NIGHT - dt.timedelta(days=nights_ago),
        step="ai-helpers",
        outcome=no.SUCCEEDED,
        counts={f"waiting_{h}": n for h, n in waiting.items()},
        manual=manual,
        recorded_at=timezone.now(),
    )


def test_one_night_out_of_time_is_said_with_how_many_wait():
    found = _verdict(_reported(POSITIONS=18, OUTCOMES=21))
    assert found.outcome == no.SUCCEEDED
    assert "out of time" in found.reason
    assert "POSITIONS 18, OUTCOMES 21" in found.reason
    assert found.counts["waiting_POSITIONS"] == 18


def test_a_night_with_time_for_nothing_is_not_called_empty():
    found = _verdict(_reported(sent=0, POSITIONS=3))
    assert found.outcome == no.SUCCEEDED and "nothing new" not in found.reason


def test_a_real_failure_is_still_reported_beside_it():
    found = _verdict(_reported(failed=1, POSITIONS=3))
    assert found.outcome == no.PARTIAL
    assert "1 of 4 not answered" in found.reason and "POSITIONS 3" in found.reason


def test_a_helper_that_raised_does_not_hide_who_waits():
    reported = _reported(PAST_POSITIONS=20, POSITIONS=20, OUTCOMES=60)
    reported["failed"] = ["VALDKOND"]
    reported["helpers"].append({"helper": "POSITIONS", "state": "tehtud"})
    found = _verdict(reported)
    assert found.outcome == no.PARTIAL
    assert found.reason == (
        "failed: VALDKOND; out of time, waiting for the next night: "
        "PAST_POSITIONS 20, POSITIONS 20, OUTCOMES 60"
    )
    # However many failed, the record's 200 characters keep who waits whole.
    reported["failed"] = ["BILL_CHANGES"] * 12
    found = _verdict(reported)
    assert len(found.reason) <= 200 and found.reason.startswith("failed: BILL_CHANGES")
    assert found.reason.endswith("PAST_POSITIONS 20, POSITIONS 20, OUTCOMES 60")


def test_the_same_helper_three_nights_in_a_row_is_a_problem():
    _record(1, POSITIONS=5)
    assert _verdict(_reported(POSITIONS=3)).outcome == no.SUCCEEDED
    _record(2, POSITIONS=5)
    found = _verdict(_reported(POSITIONS=3))
    assert found.outcome == no.PARTIAL
    assert "3 nights in a row: POSITIONS" in found.reason
    # Another helper's nights are not this one's.
    assert _verdict(_reported(OUTCOMES=3)).outcome == no.SUCCEEDED


def test_a_good_night_a_missing_one_and_a_recovery_run_break_the_row():
    _record(1, POSITIONS=5)
    _record(2)
    _record(3, POSITIONS=5)
    assert _verdict(_reported(POSITIONS=3)).outcome == no.SUCCEEDED
    NightlyStepRecord.objects.all().delete()
    _record(2, POSITIONS=5)
    _record(3, POSITIONS=5)
    _record(1, manual=True, POSITIONS=5)
    assert _verdict(_reported(POSITIONS=3)).outcome == no.SUCCEEDED


def test_the_longest_reason_fits_the_record():
    _record(1, POSITIONS=5, OUTCOMES=5, PAST_POSITIONS=5)
    _record(2, POSITIONS=5, OUTCOMES=5, PAST_POSITIONS=5)
    found = _verdict(_reported(PAST_POSITIONS=20, POSITIONS=20, OUTCOMES=60))
    assert found.outcome == no.PARTIAL and len(found.reason) <= 200


def test_the_commands_line_names_who_waits(monkeypatch):
    import io
    import json

    from django.core.management import call_command

    from app.ai_helpers.models import HelperSwitch

    runner._load()
    HelperSwitch.objects.filter(helper=Helper.VALDKOND).update(enabled=True, batch_size=7)
    Clock(monkeypatch, 0)

    def fake(switch: Any, limit: int, dry_run: bool, model: Any) -> runner.Result:
        result = runner.Result(switch.helper, considered=limit)
        if not runner.may_ask(result):
            runner.leave(result, limit)
        return result

    monkeypatch.setitem(runner.RUNNERS, Helper.VALDKOND, fake)
    out = io.StringIO()
    call_command("run_ai_helpers", "--nightly", "--outcome-json", stdout=out)
    payload = json.loads(out.getvalue().strip().splitlines()[-1].removeprefix("OUTCOME-JSON "))
    assert payload["out_of_time"] == {"VALDKOND": 7} and payload["failed"] == []

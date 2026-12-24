"""The AI helpers' nightly step (docs/adr/0255 amendment 15.12.2026).

The helpers switched on in Haldus run every night after the files are read, each at
most its partii, all under the night's spending limit read from the AI usage ledger;
the LimeSurvey matching stays in its own `survey-stats` step; the step's verdict
comes from the command's own machine line.
"""

from __future__ import annotations

import datetime as dt
import io
import json
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings as django_settings
from django.core.management import call_command
from django.utils import timezone

from app.ai_helpers import runner, spend
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import HelperSwitch
from app.ai_usage import report
from app.ai_usage.models import AiAttempt, AiOperation
from app.core import nightly_outcome as no
from app.core import nightly_schedule as ns
from app.register_watch import ai_call
from tests import factories

SCRIPT = Path(django_settings.BASE_DIR) / "scripts" / "deploy" / "juristid-nightly-cycle.sh"


def _on(*helpers: str, batch: int = 20) -> None:
    runner._load()  # first, or loading the real helpers later would replace a test's fakes
    HelperSwitch.objects.filter(helper__in=helpers).update(enabled=True, batch_size=batch)


def _request(
    service: str, *, at: dt.datetime | None = None, attempts: int = 1, run_ref: str = ""
) -> AiOperation:
    started = at or timezone.now()
    op = AiOperation.objects.create(
        service=service,
        requested_model="claude-opus-5-5",
        started_at=started,
        outcome="SUCCEEDED",
        run_ref=run_ref,
    )
    for n in range(attempts):
        AiAttempt.objects.create(
            operation=op,
            sequence=n + 1,
            started_at=started,
            outcome="SUCCEEDED",
            requested_model="claude-opus-5-5",
        )
    return op


# -- the spending limit ---------------------------------------------------------------------


@pytest.mark.django_db
def test_only_the_helpers_requests_of_this_night_count(monkeypatch):
    monkeypatch.setattr(report, "attempt_cost", lambda book, a: report.Cost(Decimal("0.25")))
    _request("ai_helper_valdkond")
    _request("ai_helper_koda_said", attempts=2)  # a retry is one request, two attempts paid
    _request("ai_helper_survey_match")
    _request("ai_helper_bill_changes", at=spend.night_began() - dt.timedelta(minutes=1))
    _request("register_watch")  # not a helper
    AiOperation.objects.create(  # never sent: no attempt, no request
        service="ai_helper_valdkond",
        requested_model="claude-opus-5-5",
        started_at=timezone.now(),
        outcome="SKIPPED_NO_TIME",
    )
    found = spend.spent()
    assert found.requests == 3
    assert found.known_eur == Decimal("1.00")
    assert found.unknown == 0


def _tallinn(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=timezone.get_default_timezone())


@pytest.mark.parametrize(
    ("now", "began"),
    [
        ("2026-12-25 01:10", "2026-12-24 18:00"),
        ("2026-12-25 17:59", "2026-12-24 18:00"),
        ("2026-12-25 18:00", "2026-12-25 18:00"),
        ("2027-01-01 00:30", "2026-12-31 18:00"),
        ("2027-03-28 05:00", "2027-03-27 18:00"),  # the clocks went forward this night
        ("2026-10-25 05:00", "2026-10-24 18:00"),  # and back this one
    ],
)
def test_a_night_begins_at_six_in_the_evening_in_tallinn(now, began):
    assert spend.night_began(_tallinn(now).astimezone(dt.UTC)) == _tallinn(began)


def test_the_night_begins_in_tallinn_whatever_time_zone_is_active():
    with timezone.override(dt.UTC):
        began = spend.night_began(dt.datetime(2026, 12, 24, 17, 0, tzinfo=dt.UTC))
    assert began == dt.datetime(2026, 12, 24, 16, 0, tzinfo=dt.UTC)


@pytest.mark.django_db
def test_a_second_run_the_same_night_continues_the_count_and_the_next_night_starts_anew(
    settings, monkeypatch
):
    monkeypatch.setattr(report, "attempt_cost", lambda book, a: report.Cost(Decimal("0.01")))
    for minute in range(45):  # a night like that of 24.12.2026
        _request("ai_helper_koda_said", at=_tallinn(f"2026-12-24 01:{minute:02d}"))
    for _ in range(5):  # «Käivita kohe» in the daytime and in the evening
        _request(
            "ai_helper_past_positions", at=_tallinn("2026-12-24 11:00"), run_ref=ai_call.BUTTON_RUN
        )
        _request(
            "ai_helper_past_positions", at=_tallinn("2026-12-24 20:00"), run_ref=ai_call.BUTTON_RUN
        )
    assert spend.spent(_tallinn("2026-12-24 01:50")).requests == 45
    assert spend.spent(_tallinn("2026-12-24 09:00")).requests == 45, "started again by hand"
    assert spend.spent(_tallinn("2026-12-25 01:00")) == spend.Spent(0, Decimal(0), 0)
    assert AiOperation.objects.count() == 55, "the usage list still has every press"


@pytest.mark.django_db
def test_a_cost_that_cannot_be_known_is_counted_apart(monkeypatch):
    monkeypatch.setattr(
        report, "attempt_cost", lambda book, a: report.Cost(None, reason="no_price")
    )
    _request("ai_helper_valdkond")
    found = spend.spent()
    assert (found.requests, found.known_eur, found.unknown) == (1, Decimal(0), 1)


@pytest.mark.django_db
def test_the_gate_closes_at_the_request_limit_and_stays_closed(settings, monkeypatch):
    monkeypatch.setattr(
        report, "attempt_cost", lambda book, a: report.Cost(None, reason="no_price")
    )
    settings.AI_HELPERS_NIGHT_REQUESTS = 2
    gate = spend.Gate()
    _request("ai_helper_valdkond")
    assert gate.allows()
    _request("ai_helper_koda_said")
    assert not gate.allows()
    AiOperation.objects.all().delete()
    assert not gate.allows(), "closed for the rest of the run"


@pytest.mark.django_db
def test_the_gate_closes_at_the_euro_limit(settings, monkeypatch):
    monkeypatch.setattr(report, "attempt_cost", lambda book, a: report.Cost(Decimal("1.60")))
    settings.AI_HELPERS_NIGHT_EUR = "3"
    gate = spend.Gate()
    _request("ai_helper_koda_said")
    assert gate.allows()
    _request("ai_helper_koda_said")
    assert not gate.allows()


@pytest.mark.parametrize("raw", ["", "x", "-1", "0", "NaN"])
def test_a_limit_that_cannot_be_read_allows_nothing(settings, raw):
    settings.AI_HELPERS_NIGHT_EUR = raw
    assert spend.ceiling_eur() == Decimal(0)


# -- the nightly run ------------------------------------------------------------------------


def _fake(seen: list[str]):
    def run(switch, limit, dry_run, model):
        result = runner.Result(switch.helper, considered=limit)
        while result.sent < limit and runner.may_ask(result):
            result.sent += 1
        seen.append(switch.helper)
        return result

    return run


@pytest.mark.django_db
def test_the_nightly_run_leaves_the_survey_matching_to_its_own_step(monkeypatch):
    _on(*Helper.values, batch=3)
    seen: list[str] = []
    for helper in Helper.values:
        monkeypatch.setitem(runner.RUNNERS, helper, _fake(seen))
    results = runner.run(nightly=True)
    assert [r.helper for r in results] == list(runner.NIGHTLY)
    assert Helper.SURVEY_MATCH not in seen
    assert all(r.sent == 3 and not r.stopped for r in results)
    # Run by hand, every helper that is on runs, with no nightly limit.
    assert len(runner.run()) == len(Helper.values)


@pytest.mark.django_db
def test_the_spending_limit_stops_the_rest_of_the_night(monkeypatch, settings):
    monkeypatch.setattr(
        report, "attempt_cost", lambda book, a: report.Cost(None, reason="no_price")
    )
    settings.AI_HELPERS_NIGHT_REQUESTS = 2
    _request("ai_helper_valdkond")
    _request("ai_helper_valdkond")
    _on(Helper.VALDKOND, Helper.KODA_SAID)
    seen: list[str] = []
    for helper in runner.NIGHTLY:
        monkeypatch.setitem(runner.RUNNERS, helper, _fake(seen))
    by = {r.helper: r for r in runner.run(nightly=True)}
    assert by[Helper.VALDKOND].stopped and by[Helper.VALDKOND].sent == 0
    assert spend.STOPPED in by[Helper.VALDKOND].notes
    assert by[Helper.KODA_SAID].stopped
    assert by[Helper.BILL_CHANGES].state == runner.OFF and not by[Helper.BILL_CHANGES].stopped
    # «Käivita kohe» is not the night: it has no nightly limit.
    assert runner.run_one(Helper.VALDKOND, limit=2).sent == 2


@pytest.mark.django_db
def test_a_real_helper_sends_nothing_once_the_limit_is_reached(monkeypatch, settings):
    from app.ai_helpers import valdkond
    from app.matters.models import Matter
    from app.register_watch import ai_call

    factories.MatterFactory(title="Maksuseaduse muudatus")
    monkeypatch.setattr(valdkond, "eligible", lambda switch: Matter.objects.all())
    monkeypatch.setattr(ai_call, "call_items", lambda **kw: pytest.fail("no request at all"))
    settings.AI_HELPERS_NIGHT_REQUESTS = 0
    _on(Helper.VALDKOND)
    [result, *_] = runner.run(Helper.VALDKOND, nightly=True)
    assert result.considered == 1 and result.sent == 0 and result.stopped


@pytest.mark.django_db
def test_the_command_ends_with_one_machine_line(monkeypatch):
    _on(Helper.VALDKOND)
    monkeypatch.setitem(runner.RUNNERS, Helper.VALDKOND, _fake([]))
    out = io.StringIO()
    call_command("run_ai_helpers", "--nightly", "--outcome-json", stdout=out)
    line = out.getvalue().strip().splitlines()[-1]
    payload = json.loads(line.removeprefix("OUTCOME-JSON "))
    assert [h["helper"] for h in payload["helpers"]] == list(runner.NIGHTLY)
    assert payload["failed"] == [] and payload["stopped"] == []
    assert payload["helpers"][0]["sent"] == 20


# -- the verdict ----------------------------------------------------------------------------


def _line(*states: tuple[str, int, int], failed=(), stopped=()) -> dict:
    helpers = [
        {
            "helper": h,
            "state": state,
            "considered": sent,
            "sent": sent,
            "kept": sent - bad,
            "rejected": 0,
            "failed": bad,
        }
        for h, (state, sent, bad) in zip(runner.NIGHTLY, states, strict=False)
    ]
    return {"dry_run": False, "helpers": helpers, "failed": list(failed), "stopped": list(stopped)}


@pytest.mark.parametrize(
    ("rc", "reported", "outcome", "words"),
    [
        (0, None, no.SKIPPED_UNEXPECTED, "no outcome line"),
        (1, None, no.FAILED, "exit 1"),
        (
            0,
            _line(("väljas", 0, 0), ("väljas", 0, 0), ("väljas", 0, 0)),
            no.SKIPPED_DELIBERATE,
            "switched off",
        ),
        (0, _line(("tehtud", 0, 0), ("väljas", 0, 0)), no.SUCCEEDED_NO_NEW, "nothing new"),
        (0, _line(("tehtud", 4, 0), ("tehtud", 2, 0)), no.SUCCEEDED, "6 asked"),
        (0, _line(("tehtud", 4, 0), stopped=["VALDKOND"]), no.SUCCEEDED, "spending limit"),
        (0, _line(("tehtud", 4, 1)), no.PARTIAL, "1 of 4 not answered"),
        (0, _line(("tehtud", 4, 4)), no.FAILED, "answered none"),
        (
            1,
            _line(("ebaõnnestus", 0, 0), ("tehtud", 1, 0), failed=["VALDKOND"]),
            no.PARTIAL,
            "VALDKOND",
        ),
        (1, _line(("ebaõnnestus", 0, 0), failed=["VALDKOND"]), no.FAILED, "VALDKOND"),
    ],
)
def test_the_step_is_judged_from_its_machine_line(rc, reported, outcome, words):
    since = timezone.now()
    found = no.classify("ai-helpers", since=since, rc=rc, reported=reported)
    assert found.outcome == outcome, found
    assert words in found.reason


def test_a_step_stopped_at_its_budget_failed_its_night():
    found = no.classify(
        "ai-helpers", since=timezone.now(), rc=no.RC_TIMEOUT, reported=_line(("tehtud", 4, 0))
    )
    assert found.outcome == no.FAILED and "TIMEOUT" in found.reason


# -- its place in the night -----------------------------------------------------------------


def test_the_step_follows_the_documents_and_fits_the_night():
    assert "ai-helpers" in no.STEPS and "ai-helpers" in no.NEW_STEPS
    budget = ns.EXECUTION_BUDGET["ai-helpers"]
    assert budget == dt.timedelta(minutes=25)
    assert budget + ns.TERMINATION <= ns.STEP_ALLOWANCE["ai-helpers"]
    after_documents = ns.FINISH_BY["documents"] + ns.LOCK_WAIT + ns.STEP_ALLOWANCE["ai-helpers"]
    assert after_documents <= ns.FINISH_BY["ai-helpers"] <= ns.CYCLE_COMPLETE_BY
    text = SCRIPT.read_text(encoding="utf-8")
    assert "(\n  run_step documents - || true\n  run_step ai-helpers - || true\n) &" in text
    assert "bounded ai-helpers run_ai_helpers --nightly --outcome-json" in text
    assert f"ai-helpers) seconds={int(budget.total_seconds())} ;;" in text
    [line] = [row for row in text.splitlines() if row.startswith("BOUNDED_STEPS=(")]
    assert "ai-helpers" in line.removeprefix("BOUNDED_STEPS=(").removesuffix(")").split()

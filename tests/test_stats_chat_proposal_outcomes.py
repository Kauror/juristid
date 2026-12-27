"""«Küsi andmetelt» and what became of koda's opinions and proposals (docs/adr/0264, 0260).

Its own tool gives the numbers of Statistika's «Koja arvamuste arvestamine» and «Koja
ettepanekute arvestamine», under the page's limits; what is not counted gets no number.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest

from app.ai_helpers.enums import Verdict
from app.ai_helpers.models import KodaProposal
from app.reporting import opinion_views, proposal_outcomes, read_table
from app.stats_chat import loop, tools
from tests import factories
from tests.test_proposal_results import AI_NO, AI_PARTLY, AI_YES, _block, _mixed
from tests.test_statistika_opinion_success import _read
from tests.test_statistika_proposal_outcomes import YEAR_2026, _on

YES, PARTLY, NO, OPEN = Verdict.YES, Verdict.PARTLY, Verdict.NO, ""
NAME = "get_opinion_outcomes"


@pytest.fixture(autouse=True)
def _late_2026(monkeypatch):
    """The year asked about must not be in the future, whatever day the tests run."""
    from django.utils import timezone

    real = timezone.localdate

    def localdate(value: Any = None, *rest: Any, **named: Any) -> dt.date:
        return dt.date(2026, 12, 25) if value is None else real(value, *rest, **named)

    monkeypatch.setattr(timezone, "localdate", localdate)


def _result(user: Any, **arguments: Any) -> dict[str, Any]:
    run = tools.run(user, NAME, arguments or {"year": 2026})
    assert run.outcome == "ok", run.error
    assert run.result is not None
    return run.result


def _numbers(result: dict[str, Any]) -> list[Any]:
    """Every count of a result, wherever it stands."""
    found: list[Any] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, int) and not isinstance(node, bool):
            found.append(node)

    walk(result)
    return found


@pytest.mark.django_db
def test_the_numbers_are_the_pages_own(specialist):
    _on()
    first = _read(YES, NO)
    _read(NO, on=first.matter)
    _read(PARTLY, OPEN)
    _read(OPEN)
    _read()
    result = _result(specialist)

    figures = opinion_views.figures_for(specialist, YEAR_2026)
    success = proposal_outcomes.success(specialist, figures.facts, figures.period)
    block = proposal_outcomes.block(specialist, figures.period, lambda **_: "")
    assert success is not None and block is not None
    keys = ("taken_into_account", "not_taken_into_account", "result_unknown", "without_proposals")
    for row, tally in zip(result["opinions_and_teemad"], success.tallies, strict=True):
        assert (row["what"], row["total"]) == (tally.label, tally.total)
        assert [row[key] for key in keys] == [part.count for part in tally.parts]
        assert (row["ai_taken_into_account"], row["ai_not_taken_into_account"]) == (0, 0)
    opinions, teemad = result["opinions_and_teemad"]
    assert [opinions["total"], *(opinions[k] for k in keys)] == [5, 2, 1, 1, 1]
    assert [teemad["total"], *(teemad[k] for k in keys)] == [4, 2, 0, 1, 1]
    proposals = result["proposals"]
    assert proposals == {
        "total": 6,
        "answered": 4,
        "not_answered": 2,
        "yes": 1,
        "partly": 1,
        "no": 2,
        "ai_read": 0,
        "ai_yes": 0,
        "ai_partly": 0,
        "ai_no": 0,
        "result_unknown": 2,
    }
    assert (proposals["total"], proposals["answered"]) == (block.total, block.confirmed.count)
    assert "No lawyer has answered" not in result["note"]


@pytest.mark.django_db
def test_nobody_has_answered_yet_is_said(specialist):
    _on()
    _read(OPEN, OPEN)
    result = _result(specialist)
    assert result["opinions_and_teemad"][0]["taken_into_account"] == 0
    assert result["opinions_and_teemad"][0]["result_unknown"] == 1
    assert "No lawyer has answered «Kas arvestati?»" in result["note"]


@pytest.mark.django_db
def test_an_earlier_year_is_not_counted_and_has_no_number(specialist):
    _on()
    _read(YES, sent=dt.datetime(2015, 6, 1, 10, tzinfo=dt.UTC))
    result = _result(specialist, year=2015)
    assert result["status"] == "not_counted"
    assert _numbers(result) == []
    assert "never say 0" in result["note"]


@pytest.mark.django_db
def test_a_period_from_before_2016_says_where_the_count_starts(specialist):
    _on()
    _read(YES, sent=dt.datetime(2015, 6, 1, 10, tzinfo=dt.UTC))
    _read(NO)
    result = _result(specialist, **{"from": "2015-01-01", "to": "2026-12-25"})
    assert result["period"]["counted_from"] == "2016-01-01"
    assert "from 1.1.2016 on" in result["note"]
    assert result["opinions_and_teemad"][0]["total"] == 1
    assert "counted_from" not in _result(specialist)["period"]


@pytest.mark.django_db
def test_without_the_department_wide_helper_there_is_no_number(specialist):
    submission = _read(YES)
    for switch_on in (lambda: None, lambda: _on(matters=[submission.matter])):
        switch_on()
        result = _result(specialist)
        assert result["status"] == "not_available"
        assert _numbers(result) == []


@pytest.mark.django_db
def test_an_opinion_without_listed_proposals(specialist):
    _on()
    _read()
    result = _result(specialist)
    assert result["proposals"] is None
    assert "No proposal has been listed" in result["note"]


@pytest.mark.django_db
def test_no_opinion_in_the_period(specialist):
    _on()
    result = _result(specialist)
    assert (result["opinions_and_teemad"], result["proposals"]) == ([], None)
    assert "No opinion was sent" in result["note"]


@pytest.mark.django_db
def test_never_one_lawyers(specialist):
    _on()
    _read(YES)
    for narrower in ({"lawyer": "Mari Maasikas"}, {"valdkond": "Maksud"}):
        run = tools.run(specialist, NAME, {"year": 2026, **narrower})
        assert run.outcome == "invalid_argument" and run.result is None
    schema = next(t for t in tools.definitions() if t["name"] == NAME)["input_schema"]
    assert set(schema["properties"]) == {"period", "year", "from", "to"}


@pytest.mark.django_db
def test_a_bad_period_and_a_person_who_may_not_read_are_refused(specialist):
    _on()
    _read(YES)
    assert tools.run(specialist, NAME, {"from": "2026-05-01"}).outcome == "invalid_argument"
    inactive = factories.UserFactory(is_active=False)
    assert tools.run(inactive, NAME, {"year": 2026}).outcome == "not_found"


@pytest.mark.django_db
def test_a_card_table_can_point_at_the_rows(specialist):
    _on()
    _read(YES)
    step = tools.run(specialist, NAME, {"year": 2026}).as_step()
    for path, key, cell in (
        ("opinions_and_teemad", "taken_into_account", 1),
        ("proposals", "yes", 1),
    ):
        table, why = read_table.build_table(
            {"call": 1, "path": path, "columns": [{"key": key, "label": "Arvestati"}]}, [step]
        )
        assert table is not None, why
        assert table.rows[0] == [cell]


@pytest.mark.django_db
def test_no_proposals_text_or_person_leaves_with_the_numbers(specialist):
    _on()
    _read(YES)
    KodaProposal.objects.update(text="Salajane sõnastus", note="Juristi märkus")
    sent = json.dumps(_result(specialist), ensure_ascii=False)
    assert "Salajane" not in sent and "Juristi märkus" not in sent


def test_the_mcp_server_does_not_offer_it():
    from app.mcp_server.server import tool_specs

    assert NAME not in {spec.name for spec in tool_specs()}
    assert NAME in tools.ALLOWED
    assert NAME in loop.system_prompt("2026-12-25")


# -- the lawyers' and the AI's, apart (27.12.2026) ---------------------------------------


def test_kusis_figures_keep_the_two_apart_and_are_the_pages(specialist):
    _on()
    _mixed(YES, NO, AI_YES, AI_PARTLY, OPEN)
    _mixed(AI_NO)
    result = _result(specialist, **{"from": "2026-01-01", "to": "2026-06-30"})
    block = _block(specialist)
    proposals = result["proposals"]
    assert proposals["total"] == 6 == block.total
    assert (proposals["answered"], proposals["ai_read"], proposals["result_unknown"]) == (2, 3, 1)
    assert [proposals[k] for k in ("yes", "partly", "no")] == [1, 0, 1]
    assert [proposals[k] for k in ("ai_yes", "ai_partly", "ai_no")] == [1, 1, 1]
    for row in result["opinions_and_teemad"]:
        assert row["taken_into_account"] == 1 and row["ai_not_taken_into_account"] == 1
        parts = {k: v for k, v in row.items() if k not in ("what", "total")}
        assert sum(parts.values()) == row["total"] == 2
    assert result["disclaimer"] == proposal_outcomes.standing(confirmed=2, by_ai=3, unknown=1)
    assert result["disclaimer"] == (
        "Ettepanekud: juristi kinnitatud 2, AI hinnang ootab juristi kinnitust 3, "
        "tulemus teadmata 1."
    )


def test_the_application_writes_the_line_under_kusis_answer():
    line = proposal_outcomes.standing(confirmed=1, by_ai=2, unknown=3)
    said = {"answer": "Vastus.", "disclaimer": "Mudeli enda lause."}

    def card(*steps: Any) -> dict[str, Any]:
        found = loop.Outcome(status="failed", steps=[{"result": step} for step in steps])
        return loop._finish(found, said, "Mitu?", "2026-12-27").card

    assert card({"disclaimer": line}, None, {"rows": []})["disclaimer"] == line
    assert card({"disclaimer": line}, {"disclaimer": line})["disclaimer"] == line
    other = proposal_outcomes.standing(confirmed=0, by_ai=2, unknown=3)
    # Two reads with different counts: said without figures.
    assert card({"disclaimer": line}, {"disclaimer": other})["disclaimer"] == (
        proposal_outcomes.DISCLAIMER
    )
    assert card({"rows": []})["disclaimer"] == ""


def test_kusi_ends_an_answer_from_it_with_the_line(specialist, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    _on()
    _mixed(YES, AI_YES)
    step = tools.run(specialist, "get_koda_proposals", {}).as_step()
    card = loop._finish(
        loop.Outcome(status="failed", steps=[step]), {"answer": "Kaks."}, "Mitu?", "2026-12-27"
    ).card
    assert card["disclaimer"] == step["result"]["disclaimer"]


def test_the_model_is_told_what_the_proposals_tool_covers():
    (told,) = [d["description"] for d in tools.definitions() if d["name"] == "get_koda_proposals"]
    for text in (told, loop.system_prompt("2026-12-27")):
        assert "been read" in " ".join(text.split())

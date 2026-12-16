"""The 30-question test set and its score (docs/adr/0260 §6). The model is a fake client:
nothing here reaches the network."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command

from app.stats_chat import evaluation, limits, loop, tools
from tests import factories
from tests.test_register_ai_call_characterization import FakeClient, response

TODAY = dt.date(2026, 12, 15)


@pytest.fixture
def on(settings, monkeypatch, tmp_path):
    key_file = tmp_path / "register-watch.env"
    key_file.write_text("ANTHROPIC_API_KEY=test-key-not-real\n")
    settings.STATS_CHAT_KEY_FILE = str(key_file)
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    return settings


def _outcome(status: str = "answered", **card: Any) -> Any:
    body = {"answer": "", "definition": "Arvamus loetakse saatmise päeval.", "tables": []}
    body.update(card)
    return loop.Outcome(status=status, card=body, rounds=2)


def test_the_set_is_thirty_numbered_cases_on_the_modules_own_tools():
    cases = evaluation.cases(TODAY)
    assert [c.number for c in cases] == list(range(1, 31))
    assert {c.kind for c in cases} == {evaluation.FIGURE, evaluation.ANSWERED, evaluation.REFUSE}
    for case in cases:
        if case.kind == evaluation.FIGURE:
            assert case.reference is not None and case.reference.paths
            assert case.reference.tool in tools.ALLOWED
    assert "2026" in cases[0].question and "2027" in cases[27].question


@pytest.mark.django_db
def test_every_reference_call_runs_on_this_schema(department_head, on):
    factories.MatterFactory()
    for case in evaluation.cases(TODAY):
        if case.reference is None:
            continue
        run = tools.run(department_head, case.reference.tool, case.reference.arguments)
        assert run.outcome == "ok", (case.number, run.error)


def test_numbers_are_read_at_paths_with_stars():
    result = {"figures": {"a": 3, "b": None}, "rows": [{"count": 2}, {"count": 0.5}, {"x": 1}]}
    assert evaluation.numbers_at(result, "figures.a") == [Decimal("3")]
    assert evaluation.numbers_at(result, "figures.b") == []
    assert evaluation.numbers_at(result, "rows.*.count") == [Decimal("2"), Decimal("0.5")]
    assert evaluation.expected_numbers(result, ["rows.*.count", "figures.a"]) == [
        Decimal("2"),
        Decimal("0.5"),
        Decimal("3"),
    ]


def test_a_figure_is_right_only_when_every_reference_number_is_on_the_card():
    case = evaluation.cases(TODAY)[0]
    reference = (True, [Decimal("214"), Decimal("81.3")])
    table = {"rows": [[2026, 214]]}

    right = evaluation.score(case, _outcome(answer="81,3% tähtajaks.", tables=[table]), reference)
    assert right.correct and right.why == "õige"

    short = evaluation.score(case, _outcome(tables=[table]), reference)
    assert not short.correct and short.missing == ["81.3"]

    bare = evaluation.score(
        case, _outcome(answer="214, 81,3%", definition="", tables=[table]), reference
    )
    assert not bare.correct and bare.why == "määratlus puudub"

    assert not evaluation.score(case, _outcome("cannot"), reference).correct
    failed = loop.Outcome(status="failed", reason=loop.OUT_OF_TIME)
    assert not evaluation.score(case, failed, reference).correct


def test_a_refused_reference_makes_cannot_the_right_answer():
    case = next(c for c in evaluation.cases(TODAY) if not c.head_only and c.reference)
    assert evaluation.score(case, _outcome("cannot"), (False, [])).correct
    assert not evaluation.score(case, _outcome(), (False, [])).correct


def test_a_head_only_reference_refused_lets_cannot_or_a_defined_answer_pass():
    """r134 eval: the head's team table is refused to others, who may still read deadlines."""
    head_case = next(c for c in evaluation.cases(TODAY) if c.head_only and c.reference)
    assert evaluation.score(head_case, _outcome("cannot"), (False, [])).correct
    assert evaluation.score(head_case, _outcome(), (False, [])).correct
    assert not evaluation.score(head_case, _outcome(definition=""), (False, [])).correct


def test_matters_by_year_is_checked_against_the_official_figure():
    case = next(c for c in evaluation.cases(TODAY) if c.number == 14)
    assert case.reference is not None
    assert (case.reference.tool, case.reference.arguments) == (
        "get_metric",
        {"metric": "MATTERS_BY_REPORTING_YEAR", "period": "all"},
    )


def test_refusal_and_answered_cases():
    cases = {c.number: c for c in evaluation.cases(TODAY)}
    assert evaluation.score(cases[28], _outcome("cannot"), None).correct
    assert not evaluation.score(cases[28], _outcome(), None).correct
    assert evaluation.score(cases[25], _outcome(), None).correct
    assert not evaluation.score(cases[25], _outcome(definition=""), None).correct


def test_an_invented_number_fails_the_set_however_many_are_right():
    cases = evaluation.cases(TODAY)
    scored = [evaluation.Scored(c, True, "õige") for c in cases]
    assert evaluation.Report(scored).passed
    scored[0].invented = ["999"]
    assert not evaluation.Report(scored).passed
    scored[0].invented = []
    for s in scored[:4]:
        s.correct = False
    assert evaluation.Report(scored).correct == 26 and not evaluation.Report(scored).passed


@pytest.mark.django_db
def test_without_send_the_command_lists_and_sends_nothing(department_head, on, monkeypatch):
    monkeypatch.setattr(loop, "_make_client", _no_client)
    out = StringIO()
    call_command(
        "stats_chat_eval", "--as", department_head.display_name, "--only", "8,28", stdout=out
    )
    text = out.getvalue()
    assert "Ei saadeta midagi" in text and "get_metric" in text
    assert "28 [refuse]" in text


def _no_client(timeout: float, recorder: Any) -> Any:
    raise AssertionError("the model was asked")


@pytest.mark.django_db
def test_with_send_the_command_scores_and_writes_the_report(
    department_head, on, monkeypatch, tmp_path
):
    said = {
        "status": "cannot",
        "answer": "Tulevikku ei saa andmetest lugeda.",
        "definition": "",
        "suggestion": "",
        "tables": [],
    }
    fake = FakeClient(lambda request: response(json.dumps(said, ensure_ascii=False)))
    monkeypatch.setattr(loop, "_make_client", lambda timeout, rec: fake)
    report_path = tmp_path / "report.json"
    out = StringIO()
    call_command(
        "stats_chat_eval",
        "--as",
        department_head.display_name,
        "--only",
        "28,29",
        "--send",
        "--report",
        str(report_path),
        stdout=out,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["correct"] == 2 and report["invented_numbers"] == 0
    assert len(fake.requests) == 2
    assert "Õigeid 2/2" in out.getvalue()


@pytest.mark.django_db
def test_the_monthly_cap_stops_the_set_before_a_question_is_sent(department_head, on, monkeypatch):
    monkeypatch.setattr(
        limits, "month_spend", lambda today=None: limits.Spend(Decimal("30.00"), ())
    )
    monkeypatch.setattr(loop, "_make_client", _no_client)
    out = StringIO()
    call_command(
        "stats_chat_eval",
        "--as",
        department_head.display_name,
        "--only",
        "29",
        "--send",
        stdout=out,
    )
    assert "peatatud" in out.getvalue()

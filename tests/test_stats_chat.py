"""«Küsi andmetelt» (docs/adr/0260): who may ask, the limits, the tool loop and the card.

The model is a fake client throughout: nothing here reaches the network. The tools are
the real readers, run against the test database as the person asking.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from app.ai_usage.models import AiOperation
from app.stats_chat import access, answer, limits, loop, services, tools
from app.stats_chat.enums import Audience, Feedback, QuestionStatus
from app.stats_chat.models import ChatSettings, Question
from tests import factories
from tests.refusals import refused
from tests.test_register_ai_call_characterization import FakeClient, response

COUNT_BY_YEAR = {
    "entity": "matters",
    "group_by": ["year"],
    "metrics": [{"fn": "count"}],
    "include_test_data": True,
}


@pytest.fixture
def on(settings, monkeypatch, tmp_path):
    settings.STATS_CHAT_ENABLED = True
    key_file = tmp_path / "register-watch.env"
    key_file.write_text("OTHER_SECRET=not-for-this-module\nANTHROPIC_API_KEY=test-key-not-real\n")
    settings.STATS_CHAT_KEY_FILE = str(key_file)
    # The test database has no price rows, so a measured request would read as unpriced:
    # the spend is set here, and its own tests set it again.
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    return settings


def _allow(*users: Any, audience: str = Audience.LISTED) -> ChatSettings:
    row = access.current_settings()
    row.audience = audience
    row.save()
    row.people.set(users)
    return row


def _tool_use(call_id: str, name: str, arguments: dict) -> Any:
    return response(
        stop="tool_use",
        content=[SimpleNamespace(type="tool_use", id=call_id, name=name, input=arguments)],
    )


def _final(**said: Any) -> Any:
    body = {
        "status": "answered",
        "answer": "",
        "definition": "",
        "suggestion": "",
        "tables": [],
        "points": [],
    }
    body.update(said)
    return response(json.dumps(body, ensure_ascii=False))


def _script(*replies: Any) -> FakeClient:
    queue = list(replies)
    return FakeClient(lambda request: queue.pop(0))


def _ask(user: Any, text: str, client: FakeClient, **extra: Any) -> Question:
    return services.ask(user, text, client_factory=lambda timeout, rec: client, **extra)


# -- the switches ------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_settings_row_starts_with_nobody_allowed_and_the_owners_limits():
    row = ChatSettings.objects.get()
    assert row.audience == Audience.NOBODY
    assert row.daily_limit == 30
    assert row.monthly_cap_eur == Decimal("30.00")


def _migrate_to(target: tuple[str, str]) -> None:
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate([target])


@pytest.mark.historical_migration
@pytest.mark.django_db
def test_the_settings_migration_reverses_and_reapplies_over_a_changed_row():
    """`stats_chat/0002` over a row: reversed it leaves the row; applied again it adds none
    and never puts back «nobody» over the administrator's choice."""
    row = _allow(factories.UserFactory(), audience=Audience.EVERYONE)
    try:
        _migrate_to(("stats_chat", "0001_initial"))
        _migrate_to(("stats_chat", "0002_the_settings_row"))
    finally:
        _migrate_to(("stats_chat", "0002_the_settings_row"))
    assert ChatSettings.objects.count() == 1
    row.refresh_from_db()
    assert row.audience == Audience.EVERYONE


@pytest.mark.django_db
def test_off_the_page_is_a_404_even_for_a_listed_person(client, settings):
    settings.STATS_CHAT_ENABLED = False
    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    assert client.get(reverse("stats_chat:ask")).status_code == 404
    assert client.post(reverse("stats_chat:ask_post"), {"kysimus": "x"}).status_code == 404


@pytest.mark.django_db
def test_on_nobody_may_ask_until_the_administrator_chooses(client, on):
    user = factories.UserFactory()
    client.force_login(user)
    assert client.get(reverse("stats_chat:ask")).status_code == 404
    _allow(user)
    assert client.get(reverse("stats_chat:ask")).status_code == 200


@pytest.mark.django_db
def test_the_audiences(on):
    head, listed, other = (
        factories.DepartmentHeadFactory(),
        factories.UserFactory(),
        factories.UserFactory(),
    )
    row = _allow(listed, audience=Audience.LISTED)
    assert [access.may_ask(u, row) for u in (head, listed, other)] == [False, True, False]
    row = _allow(listed, audience=Audience.HEAD)
    assert [access.may_ask(u, row) for u in (head, listed, other)] == [True, True, False]
    row = _allow(audience=Audience.EVERYONE)
    assert [access.may_ask(u, row) for u in (head, listed, other)] == [True, True, True]


# -- the tools -----------------------------------------------------------------------------


def test_only_the_v1_read_tools_are_offered_and_their_schemas_have_no_references():
    offered = tools.definitions()
    assert [t["name"] for t in offered] == list(tools.ALLOWED)
    assert "$ref" not in json.dumps(offered)
    assert "cache_control" not in json.dumps(offered)


@pytest.mark.django_db
def test_a_tool_runs_as_the_person_and_returns_its_own_rows():
    user = factories.UserFactory()
    factories.MatterFactory()
    run = tools.run(user, "query_data", COUNT_BY_YEAR)
    assert run.outcome == "ok"
    assert run.result["rows"] and all("count" in row for row in run.result["rows"])


@pytest.mark.django_db
def test_a_bad_argument_names_the_field_not_the_value_and_an_unknown_tool_is_refused():
    user = factories.UserFactory()
    run = tools.run(user, "list_matters", {"next_action_kind": "SECRET-VALUE"})
    assert run.outcome == "invalid_argument"
    assert "next_action_kind" in run.error and "SECRET-VALUE" not in run.error
    assert tools.run(user, "prepare_note", {}).outcome == "unknown_tool"
    assert tools.run(user, "search", {"query": "x"}).outcome == "unknown_tool"


# -- the loop and the card ------------------------------------------------------------------


@pytest.mark.django_db
def test_the_table_is_copied_from_the_tool_and_each_request_is_in_the_ledger(on):
    user = factories.UserFactory()
    _allow(user)
    factories.MatterFactory()
    client = _script(
        _tool_use("t1", "query_data", COUNT_BY_YEAR),
        _final(
            answer="Teemasid on aastate kaupa.",
            definition="Kirjete arv, nagu salvestatud.",
            tables=[
                {
                    "call": 1,
                    "path": "rows",
                    "title": "Teemad aastate kaupa",
                    "columns": [
                        {"key": "year", "label": "Aasta"},
                        {"key": "count", "label": "Arv"},
                    ],
                    "chart": "bar",
                    "chart_x": "year",
                    "chart_y": ["count"],
                }
            ],
        ),
    )
    question = _ask(user, "Mitu teemat on aastate kaupa?", client)
    assert question.status == QuestionStatus.ANSWERED
    rows = question.steps[0]["result"]["rows"]
    table = question.card["tables"][0]
    assert table["rows"] == [[row["year"], row["count"]] for row in rows]
    assert table["chart"] == "bar" and table["chart_y"] == ["count"]
    assert question.rounds == 2
    ops = AiOperation.objects.filter(service=limits.SERVICE, run_ref=str(question.pk))
    assert ops.count() == 2
    # the tool's answer went back to the model with its call number
    sent = client.requests[1]["messages"][-1]["content"][0]["content"]
    assert sent.startswith("[call 1] ")


@pytest.mark.django_db
def test_a_table_pointing_at_nothing_is_dropped_never_filled_in(on):
    user = factories.UserFactory()
    _allow(user)
    client = _script(
        _tool_use("t1", "query_data", COUNT_BY_YEAR),
        _final(
            answer="Vastus.",
            tables=[
                {
                    "call": 1,
                    "path": "nowhere",
                    "title": "x",
                    "columns": [{"key": "count", "label": "Arv"}],
                    "chart": "none",
                    "chart_x": "",
                    "chart_y": [],
                },
                {
                    "call": 7,
                    "path": "rows",
                    "title": "y",
                    "columns": [{"key": "count", "label": "Arv"}],
                    "chart": "none",
                    "chart_x": "",
                    "chart_y": [],
                },
            ],
        ),
    )
    question = _ask(user, "Küsimus", client)
    assert question.card["tables"] == []
    assert len(question.card["dropped"]) == 2


@pytest.mark.django_db
def test_a_number_in_the_sentence_that_no_tool_returned_is_marked(on):
    user = factories.UserFactory()
    _allow(user)
    factories.MatterFactory()
    client = _script(
        _tool_use("t1", "query_data", COUNT_BY_YEAR),
        _final(answer="Teemasid on kokku 98765."),
    )
    question = _ask(user, "Mitu teemat 2026. aastal?", client)
    assert question.unverified == ["98765"]


def test_the_number_check_accepts_shares_written_as_percents_and_spaced_thousands():
    known = answer.known_numbers({"share": 0.812, "total": 1234, "on": "2026-12-15"})
    assert answer.unverified_numbers("81% ehk 81,2% 1 234 arvamusest, 15.12.2026", known) == []
    assert answer.unverified_numbers("kokku 1 235", known) == ["1 235"]


def test_a_number_given_to_the_wrong_row_is_flagged():
    """Accuracy audit A-3, 19.12.2026: «Kliimaministeerium 18-ga» passed because 18 was
    another ministry's count in the same table; Kliimaministeerium's row said 21."""
    rows = {
        "rows": [
            {"recipient": "Justiits- ja Digiministeerium", "count": 32},
            {"recipient": "Kliimaministeerium", "count": 21},
            {"recipient": "Majandus- ja Kommunikatsiooniministeerium", "count": 18},
        ]
    }
    wrong = (
        "Kõige rohkem Justiits- ja Digiministeeriumile: 32. Järgnevad Kliimaministeerium "
        "18-ga ja Majandus- ja Kommunikatsiooniministeerium 18-ga."
    )
    assert answer.mislabelled_numbers(wrong, [rows]) == ["18 (Kliimaministeerium)"]
    right = wrong.replace("Kliimaministeerium 18-ga", "Kliimaministeerium 21-ga")
    assert answer.mislabelled_numbers(right, [rows]) == []
    # A year after the label is not its count, and a far number is no one's.
    assert answer.mislabelled_numbers("Kliimaministeerium 2025. aastal 21 korda", [rows]) == []
    assert (
        answer.mislabelled_numbers("Kliimaministeerium oli see, kellele kokku saadeti 3", [rows])
        == []
    )


def test_a_hedged_or_spelled_out_count_is_flagged_like_an_unknown_number():
    """Owner, 16.12.2026: «umbes kolmekümnel teemal» where the data held 28."""
    known = answer.known_numbers({"total": 39, "matters_total": 28})
    assert answer.unverified_numbers("tegevust oli 28 teemal, kokku 39", known) == []
    assert answer.unverified_numbers("umbes kolmekümnel teemal, kokku 39", known) == [
        "umbes",
        "kolmekümnel",
    ]
    assert answer.unverified_numbers("ligikaudu 28 teemal", known) == ["ligikaudu"]
    assert answer.unverified_numbers("Kakskümmend kaheksa teemat", known) == ["Kakskümmend"]
    # Ordinary words that only look alike pass.
    assert answer.unverified_numbers("kümnendi teemad, ligipääs ja sajandi lõpp", known) == []


def test_a_year_inside_the_asked_span_is_not_an_unverified_number():
    """r134 eval: «alates 2020» and rows from 2023 on; «2020–2022 ei saadetud» is no invention."""
    known = answer.known_numbers({"rows": [{"year": "2023", "count": 4}]}, "alates 2020", "2026")
    years = answer.year_span("Mitu arvamust alates 2020. aastast?", 2026)
    assert answer.unverified_numbers("2020–2022 ei saadetud ühtegi", known, years) == []
    assert answer.unverified_numbers("2022. aastal mitte ühtegi", known, years) == []
    # The same value written as a count stays flagged, and so does a year after today.
    assert answer.unverified_numbers("kokku 2021 arvamust", known, years) == ["2021"]
    assert answer.unverified_numbers("2027. aastal", known, years) == ["2027"]
    # A count in a tool result opens no span.
    assert answer.year_span("Mitu teemat?", 2026) == set()


@pytest.mark.django_db
def test_the_last_round_has_no_tools_so_the_model_must_answer(on):
    user = factories.UserFactory()
    _allow(user)
    replies = [_tool_use(f"t{i}", "get_data_freshness", {}) for i in range(loop.MAX_ROUNDS - 1)]
    client = _script(*replies, _final(status="cannot", suggestion="Küsi aasta kaupa."))
    question = _ask(user, "Küsimus", client)
    assert question.status == QuestionStatus.CANNOT
    assert "tool_choice" not in client.requests[0]
    assert client.requests[-1]["tool_choice"] == {"type": "none"}


@pytest.mark.django_db
def test_an_unreadable_or_failed_answer_is_a_failure_with_a_fixed_reason(on):
    user = factories.UserFactory()
    _allow(user)
    question = _ask(user, "Küsimus", _script(response("not json")))
    assert question.status == QuestionStatus.FAILED and question.reason == loop.UNREADABLE
    question = _ask(user, "Küsimus", FakeClient(fail=RuntimeError("secret detail")))
    assert question.status == QuestionStatus.FAILED and question.reason == loop.REQUEST_FAILED


@pytest.mark.django_db
def test_a_follow_up_sees_the_earlier_question_and_its_answer(on):
    user = factories.UserFactory()
    _allow(user)
    first = _ask(user, "Esimene küsimus", _script(_final(answer="Esimene vastus.")))
    client = _script(_final(answer="Teine vastus."))
    second = _ask(user, "Ja teine?", client, conversation=str(first.conversation))
    assert second.conversation == first.conversation and second.turn == 2
    texts = [m["content"] for m in client.requests[0]["messages"]]
    assert texts == ["Esimene küsimus", "Esimene vastus.", "Ja teine?"]


@pytest.mark.django_db
def test_somebody_elses_conversation_starts_a_new_one(on):
    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    first = _ask(user, "Minu küsimus", _script(_final(answer="Vastus.")))
    client = _script(_final(answer="Teine."))
    second = _ask(other, "Võõras jätk", client, conversation=str(first.conversation))
    assert second.conversation != first.conversation
    assert [m["content"] for m in client.requests[0]["messages"]] == ["Võõras jätk"]


# -- the limits ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_key_file_gives_the_key_line_and_nothing_else(on, tmp_path):
    assert access.model_key() == "test-key-not-real"
    assert access.key_from_text("# comment\nsk-bare-key\n") == "sk-bare-key"
    assert access.key_from_text('export ANTHROPIC_API_KEY="sk-quoted"\nX=1\n') == "sk-quoted"
    assert access.key_from_text("LIMESURVEY_PASSWORD=secret\n") == ""
    on.STATS_CHAT_KEY_FILE = str(tmp_path / "missing.env")
    assert access.model_key() == ""


@pytest.mark.django_db
def test_kaivita_kohe_sends_the_key_as_kysi_does(on, monkeypatch):
    """The AI helpers' button reads the same key file; whatever header the SDK uses, it is one."""
    import functools

    import anthropic
    import httpx2

    from app.ai_usage.recorder import Recorder
    from app.register_watch import ai_call

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    seen = []

    def answer(request):
        seen.append({k: v for k, v in request.headers.items() if "test-key-not-real" in v})
        return httpx2.Response(400, json={})

    monkeypatch.setattr(
        anthropic,
        "DefaultHttpxClient",
        functools.partial(anthropic.DefaultHttpxClient, transport=httpx2.MockTransport(answer)),
    )
    with ai_call.by_button():
        for make in (ai_call.make_client, loop._make_client):
            with pytest.raises(anthropic.BadRequestError):
                make(5.0, Recorder("x", "m")).beta.messages.create(
                    model="m", max_tokens=1, messages=[{"role": "user", "content": "x"}]
                )
    assert len(seen) == 2 and seen[0] and seen[0] == seen[1]


@pytest.mark.django_db
def test_without_a_model_key_nothing_is_sent(on, monkeypatch):
    on.STATS_CHAT_KEY_FILE = ""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    user = factories.UserFactory()
    _allow(user)
    client = _script()
    question = _ask(user, "Küsimus", client)
    assert question.status == QuestionStatus.REFUSED and question.reason == limits.NO_KEY
    assert client.requests == []


@pytest.mark.django_db
def test_the_monthly_cap_stops_questions(on, monkeypatch):
    user = factories.UserFactory()
    _allow(user)
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("30"), ()))
    question = _ask(user, "Küsimus", _script())
    assert question.status == QuestionStatus.REFUSED
    assert question.reason == limits.CAP_REACHED.format(cap=Decimal("30.00"))
    monkeypatch.setattr(
        limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ("x-model",))
    )
    assert _ask(user, "Küsimus", _script()).reason == limits.NO_PRICE


@pytest.mark.django_db
def test_the_daily_limit_counts_asked_questions_not_refused_ones(on):
    user = factories.UserFactory()
    row = _allow(user)
    row.daily_limit = 1
    row.save()
    assert _ask(user, "Üks", _script(_final(answer="A."))).status == QuestionStatus.ANSWERED
    refused_once = _ask(user, "Kaks", _script())
    assert refused_once.reason == limits.DAILY_REACHED.format(limit=1)
    assert _ask(user, "Kolm", _script()).status == QuestionStatus.REFUSED


@pytest.mark.django_db
def test_one_running_question_a_person_and_five_in_all(on):
    people = [factories.UserFactory() for _ in range(6)]
    _allow(*people)
    conv = "00000000-0000-0000-0000-000000000001"
    for person in people[:4]:
        Question.objects.create(user=person, conversation=conv, text="x")
    assert _ask(people[0], "Küsimus", _script()).reason == limits.ALREADY_RUNNING
    assert _ask(people[4], "Küsimus", _script(_final(answer="Vastus."))).reason == ""
    Question.objects.create(user=people[4], conversation=conv, text="x")
    assert _ask(people[5], "Küsimus", _script()).reason == limits.BUSY


@pytest.mark.django_db
def test_a_refused_question_stays_in_the_box(client, on):
    a, *others = [factories.UserFactory() for _ in range(6)]
    _allow(a, *others)
    conv = "00000000-0000-0000-0000-000000000001"
    for person in others:
        Question.objects.create(user=person, conversation=conv, text="x")
    client.force_login(a)
    page = client.post(
        reverse("stats_chat:ask_post"), {"kysimus": "Mitu <teemat> on?"}, follow=True
    ).content.decode()
    assert limits.BUSY in page
    assert ">Mitu &lt;teemat&gt; on?</textarea>" in page
    # Once it was answered, the box is empty again.
    Question.objects.filter(user=a).update(status=QuestionStatus.ANSWERED)
    asked = Question.objects.get(user=a)
    again = client.get(reverse("stats_chat:ask"), {"vestlus": str(asked.conversation)})
    assert "></textarea>" in again.content.decode()


@pytest.mark.django_db
def test_an_empty_or_long_question_is_refused(on):
    user = factories.UserFactory()
    _allow(user)
    with refused(services.EMPTY):
        services.ask(user, "   ")
    with refused(services.TOO_LONG):
        services.ask(user, "x" * 1001)


# -- history and feedback -------------------------------------------------------------------


@pytest.mark.django_db
def test_questions_older_than_ninety_days_are_forgotten(on):
    user = factories.UserFactory()
    old = Question.objects.create(
        user=user, conversation="00000000-0000-0000-0000-000000000002", text="x"
    )
    Question.objects.filter(pk=old.pk).update(created_at=timezone.now() - dt.timedelta(days=91))
    kept = Question.objects.create(
        user=user, conversation="00000000-0000-0000-0000-000000000003", text="y"
    )
    assert services.forget_old() == 1
    assert list(Question.objects.values_list("pk", flat=True)) == [kept.pk]


@pytest.mark.django_db
def test_feedback_only_on_ones_own_answer(on):
    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    question = _ask(user, "Küsimus", _script(_final(answer="Vastus.")))
    services.give_feedback(user, question.pk, Feedback.WRONG, "  arv  on vale ")
    question.refresh_from_db()
    assert question.feedback == Feedback.WRONG and question.feedback_note == "arv on vale"
    with refused("Küsimust ei leitud."):
        services.give_feedback(other, question.pk, Feedback.USEFUL)


# -- the page -------------------------------------------------------------------------------


@pytest.mark.django_db
def test_asking_on_the_page_redirects_to_the_conversation(client, on, monkeypatch):
    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    fake = _script(_final(answer="Vastus lehel."))
    monkeypatch.setattr(loop, "_make_client", lambda timeout, rec: fake)
    reply = client.post(reverse("stats_chat:ask_post"), {"kysimus": "Mis seis on?"})
    assert reply.status_code == 302
    page = client.get(reply["Location"])
    assert "Vastus lehel." in page.content.decode()


def test_the_prompt_sends_kellele_to_the_addressee_not_the_teemas_sender():
    """r134 eval case 7: «Kellele saatis koda arvamusi» was answered by the Teema's sender."""
    from app.stats_chat.loop import system_prompt

    prompt = system_prompt("2026-12-15")
    rule = prompt[prompt.index("«kellele»") :][:700]
    assert "«recipient»" in rule and "«by_sender»" in rule and "«kellelt»" in rule
    # Accuracy audit A-2, 19.12.2026: the addressee breakdown that counts every opinion.
    assert "«by_addressee»" in rule and "«Adressaat\n  märkimata»" in rule

"""A «Küsi» answer on «Minu statistika töölaud» (docs/adr/0281 §13–§15).

A saved answer is a read, not a picture and not a question to the model. What is held here:
which tables get the button; that the tile's figures are the read's own now, as the person who
opens the board; that access and arguments are checked at every opening and not only when the
tile was made; that a tile's own period is exactly the one it names; and that no model is asked.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from typing import Any

import pytest
from django.core.management import call_command
from django.db import OperationalError
from django.urls import reverse
from django.utils import timezone

from app.mcp_server import saved_reads
from app.reporting import board, board_reading, read_table
from app.reporting.models import BoardSettings, BoardTile
from app.reporting.opinion_stats import TREND_TITLES
from app.stats_chat import access, tools
from app.stats_chat.enums import Audience, QuestionStatus
from app.stats_chat.models import Question
from tests import factories
from tests.test_statistika_opinion_success import YES, _read
from tests.test_statistika_proposal_outcomes import _on

pytestmark = pytest.mark.django_db

SCRIPT = {"HTTP_X_TOOLAUD": "1"}
TODAY = dt.date(2026, 12, 25)
_REAL_LOCALDATE = timezone.localdate


@pytest.fixture(autouse=True)
def empty_board(monkeypatch):
    """A board starts with nothing here; what it does start with: `test_minu_statistika_board`."""
    monkeypatch.setattr(board, "first_tiles", lambda person: [])


@pytest.fixture
def clock(monkeypatch):
    """Today is what the test says; `clock(date)` moves it."""

    def move(day: dt.date) -> None:
        def localdate(value: Any = None, *rest: Any, **named: Any) -> dt.date:
            return day if value is None else _REAL_LOCALDATE(value, *rest, **named)

        monkeypatch.setattr("django.utils.timezone.localdate", localdate)

    move(TODAY)
    return move


@pytest.fixture(autouse=True)
def on(settings, monkeypatch, tmp_path, clock):
    """The module on for everybody, and a key file that must never be read."""
    settings.STATS_CHAT_ENABLED = True
    settings.STATS_CHAT_KEY_FILE = str(tmp_path / "no-key.env")
    row = access.current_settings()
    row.audience = Audience.EVERYONE
    row.save()

    def asked(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a tile asked the model")

    monkeypatch.setattr("app.stats_chat.loop.run", asked, raising=False)
    return settings


@pytest.fixture
def teemad(db):
    """Three Teemad received in 2026, two in 2025 and one in 2023."""
    days = [(2026, 2, 1), (2026, 4, 1), (2026, 12, 20), (2025, 3, 3), (2025, 9, 9), (2023, 5, 5)]
    return [
        factories.MatterFactory(reference_year=y, received_date=dt.date(y, m, d))
        for y, m, d in days
    ]


def _col(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"key": key, "label": label} for key, label in pairs]


def _ask(user: Any, tool: str, arguments: dict[str, Any], **spec: Any) -> Question:
    """An answer whose table is the tool's own result, as the loop would have kept it."""
    step = tools.run(user, tool, arguments).as_step()
    assert step["outcome"] == "ok", step
    table, why = read_table.build_table(
        {"call": 1, "title": "Tabel", "chart": "none", "chart_x": "", "chart_y": [], **spec},
        [step],
    )
    assert table is not None, why
    question = Question.objects.create(
        user=user,
        conversation=uuid.uuid4(),
        text="Mitu?",
        status=QuestionStatus.ANSWERED,
        model="x",
        rounds=1,
        steps=[step],
        card={
            "answer": "Nii palju.",
            "definition": "Loeb teemasid saabumise järgi.",
            "suggestion": "",
            "tables": [table.as_dict()],
            "dropped": [],
        },
    )
    Question.objects.filter(pk=question.pk).update(
        created_at=dt.datetime(2026, 12, 25, 10, 0, tzinfo=dt.UTC)
    )
    question.refresh_from_db()
    return question


def _between(first: str | None, last: str | None, field: str = "received") -> list[dict[str, Any]]:
    ends = [("gte", first), ("lte", last)]
    return [{"field": field, "op": op, "value": value} for op, value in ends if value]


def _count(user: Any, *filters: dict[str, Any], **more: Any) -> Question:
    return _ask(
        user,
        "query_data",
        {"entity": "matters", "filters": list(filters), **more},
        title="Saabunud teemad",
        path="",
        columns=_col(("matching_records", "Teemasid")),
    )


def _months(user: Any, year: int = 2026, **spec: Any) -> Question:
    return _ask(
        user,
        "query_data",
        {
            "entity": "matters",
            "filters": _between(f"{year}-01-01", f"{year}-12-31"),
            "group_by": ["received:month"],
        },
        **{
            "title": f"Saabunud teemad kuude kaupa {year}. aastal",
            "path": "rows",
            "columns": _col(("received:month", "Kuu"), ("count", "Teemasid")),
            "chart": "bar",
            "chart_x": "received:month",
            "chart_y": ["count"],
            **spec,
        },
    )


def _pin(client: Any, question: Question, index: int = 1) -> Any:
    return client.post(reverse("stats_chat:pin", args=[question.pk, index]), **SCRIPT)


def _pinned(client: Any, question: Question) -> BoardTile:
    client.force_login(question.user)
    response = _pin(client, question)
    assert response.status_code == 204, response.content
    return BoardTile.objects.get(source=f"{question.pk}:1")


def _page(client: Any, question: Question) -> str:
    client.force_login(question.user)
    url = reverse("stats_chat:ask") + f"?vestlus={question.conversation}"
    return client.get(url).content.decode()


def _body(client: Any, tile: BoardTile) -> str:
    response = client.get(reverse("reporting:board_tile", args=[tile.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _figures(body: str) -> list[str]:
    return re.findall(r'<td class="kusi__num">([^<]*)</td>', body)


def _choose(client: Any, tile: BoardTile, **data: str) -> int:
    url = reverse("reporting:board_tile_period", args=[tile.pk])
    return client.post(url, data, **SCRIPT).status_code


# -- the button ------------------------------------------------------------------------


def test_an_answer_goes_to_the_board_and_the_button_says_so(client, specialist, teemad):
    question = _months(specialist)
    assert "Lisa enda statistika lauale" in _page(client, question)
    tile = _pinned(client, question)
    assert (tile.kind, tile.title) == ("QUERY", "Saabunud teemad kuude kaupa")
    assert (tile.period, tile.asked_on) == ("kaesolev", TODAY)
    page = _page(client, question)
    assert "Lisa enda statistika lauale" not in page and f"#plokk-{tile.pk}" in page

    body = _body(client, tile)
    assert _figures(body) == ["1", "1", "1"]
    text = _text(body)
    assert "Küsi · Käesolev aasta · Seisuga" in text
    assert "Kuidas see arvutati" not in text

    menu = client.get(reverse("matters:my_board")).content.decode()
    menu = _text(menu[menu.index("board__menubody") : menu.index("board__body")])
    assert "Kuidas see arvutati" in menu and "Loeb teemasid saabumise järgi." in menu
    assert "Küsitud 25.12.2026" in menu


def test_the_same_table_is_one_tile(client, specialist, teemad):
    question = _months(specialist)
    tile = _pinned(client, question)
    board.rename(specialist, tile.pk, "Minu nimi")
    assert _pin(client, question).status_code == 204
    assert BoardTile.objects.count() == 1


def test_without_a_script_the_button_leads_to_the_board(client, specialist, teemad):
    question = _months(specialist)
    client.force_login(specialist)
    response = client.post(reverse("stats_chat:pin", args=[question.pk, 1]))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("matters:my_board"))


def test_a_full_board_takes_no_more(client, specialist, teemad):
    question = _months(specialist)
    client.force_login(specialist)
    for n in range(board.MAX_TILES):
        board.add(specialist, "BLOCK", "MATTERS_TOTAL", {"valdkond": f"v{n}"})
    assert _pin(client, question).status_code == 409
    assert not BoardTile.objects.filter(kind="QUERY").exists()


def test_the_tile_stays_when_the_question_is_deleted(client, specialist, teemad):
    question = _months(specialist)
    tile = _pinned(client, question)
    question.delete()
    assert _figures(_body(client, tile)) == ["1", "1", "1"]


def test_another_persons_answer_is_not_found(client, specialist, other_specialist, teemad):
    question = _months(other_specialist)
    client.force_login(specialist)
    assert _pin(client, question).status_code == 404
    mine = _months(specialist)
    assert _pin(client, mine, index=2).status_code == 404
    assert not BoardTile.objects.exists()


@pytest.mark.parametrize(
    ("tool", "arguments", "spec"),
    [
        (
            "query_data",
            {"entity": "matters", "include_test_data": True},
            {"path": "", "columns": _col(("matching_records", "Teemasid"))},
        ),
        (
            "query_data",
            {
                "entity": "matters",
                "filters": [*_between("2026-01-01", None), *_between(None, "2026-06-30", "closed")],
            },
            {"path": "", "columns": _col(("matching_records", "Teemasid"))},
        ),
    ],
)
def test_what_cannot_be_repeated_as_a_count_gets_no_button(
    client, specialist, teemad, tool, arguments, spec
):
    step = tools.run(specialist, tool, arguments).as_step()
    table = {"call": 1, "title": "T", "path": spec["path"], "headers": ["x"]}
    table |= {"keys": [c["key"] for c in spec["columns"]], "chart": "none"}
    assert step["outcome"] == "ok", step
    assert saved_reads.draft(table, step, TODAY, TODAY) is None


@pytest.mark.parametrize(
    ("path", "keys"),
    [("rows.0", ["count"]), ("rows", ["0.count"]), ("filters", ["field"]), ("", ["count"])],
)
def test_a_table_that_points_at_one_row_or_a_note_gets_no_button(specialist, teemad, path, keys):
    step = tools.run(specialist, "query_data", {"entity": "matters"}).as_step()
    table = {"path": path, "keys": keys, "headers": keys, "title": "T"}
    assert saved_reads.draft(table, step, TODAY, TODAY) is None


@pytest.mark.parametrize("tool", ["list_matters", "search_juristid", "get_activity", "nonsense"])
def test_a_read_that_lists_gets_no_button(tool):
    step = {"tool": tool, "outcome": "ok", "arguments": {}, "result": {"rows": [{"count": 1}]}}
    table = {"path": "rows", "keys": ["count"], "headers": ["Arv"], "title": "T"}
    assert saved_reads.draft(table, step, TODAY, TODAY) is None


def test_a_failed_read_or_answer_gets_no_button(client, specialist, teemad):
    question = _months(specialist)
    Question.objects.filter(pk=question.pk).update(status=QuestionStatus.FAILED)
    client.force_login(specialist)
    assert _pin(client, question).status_code == 404
    step = {**question.steps[0], "outcome": "error"}
    assert saved_reads.draft(question.card["tables"][0], step, TODAY, TODAY) is None


_LONG_AGO = [{"field": "received", "op": "gte", "value": "1950-01-01"}]
_ENDLESS = [{"field": "received", "op": "lte", "value": "9999-12-31"}]
_FAR = [*_LONG_AGO, {"field": "received", "op": "lte", "value": "1960-01-01"}]


@pytest.mark.parametrize(
    ("step", "table"),
    [
        ("text", {}),
        ([], {}),
        ({"tool": None}, {}),
        ({"arguments": ["entity"]}, {}),
        ({"arguments": {"entity": "removed"}}, {}),
        ({"arguments": {"entity": "matters", "filters": "x"}}, {}),
        ({"arguments": {"entity": "matters", "filters": [{"field": 1}]}}, {}),
        ({"arguments": {"entity": "matters", "group_by": 5}}, {}),
        ({"arguments": {"entity": "matters", "filters": _ENDLESS}}, {}),
        ({"arguments": {"entity": "matters", "filters": _FAR}}, {}),
        ({}, {"keys": 5}),
        ({}, {"keys": None}),
        ({}, {"headers": []}),
        ({}, {"chart_y": 1}),
        ({"tool": "get_metric", "arguments": {"metric": "GONE"}}, {}),
        ({"tool": "get_metric", "arguments": {"metric": "MATTERS_TOTAL", "period": "x"}}, {}),
        ({"tool": "get_opinion_statistics", "arguments": {"period": "9m"}}, {"path": "figures"}),
        ({"tool": "get_opinion_outcomes", "arguments": {"period": "9m"}}, {"path": "proposals"}),
        ({"tool": "get_opinion_outcomes", "arguments": {"year": "x"}}, {"path": "proposals"}),
        ({"tool": "get_opinion_outcomes", "arguments": {"year": 9999}}, {"path": "proposals"}),
        (
            {"tool": "get_opinion_outcomes", "arguments": {"from": "2026-01-01"}},
            {"path": "proposals"},
        ),
        ({"tool": "get_opinion_statistics", "result": "x"}, {"path": "trends.0.years"}),
    ],
)
def test_an_unreadable_old_answer_has_no_button_and_the_page_opens(
    client, specialist, teemad, step, table
):
    """Questions are kept 90 days, in the form the code of their day wrote."""
    question = _count(specialist)
    kept = {**question.steps[0], **step} if isinstance(step, dict) else step
    question.steps = [kept]
    question.card["tables"][0].update(table)
    drawn = {**question.card["tables"][0]}
    assert saved_reads.draft(drawn, kept, TODAY, TODAY) is None
    # What the page itself has always read of a table stays as it was written.
    question.card["tables"][0].update({"keys": ["matching_records"], "headers": ["T"]})
    question.card["tables"][0].update({"chart_y": []})
    question.save()
    if not table or "path" in table:
        page = _page(client, question)
        assert "Nii palju." in page and "Lisa enda statistika lauale" not in page
        assert _pin(client, question).status_code == 404


# -- «arvestamine», the department's own -------------------------------------------------


@pytest.mark.parametrize(
    ("path", "column", "key"),
    [
        ("opinions_and_teemad", ("taken_into_account", "Arvestati"), "ulevaade-arvestamine"),
        ("proposals", ("answered", "Vastatud"), "ulevaade-ettepanekud"),
    ],
)
def test_an_arvestamine_answer_is_statistikas_own_block(client, specialist, path, column, key):
    _on()
    _read(YES)
    question = _ask(
        specialist, "get_opinion_outcomes", {"year": 2026}, path=path, columns=_col(column)
    )
    tile = _pinned(client, question)
    assert (tile.kind, tile.key, tile.recipe, tile.period) == ("BLOCK", key, {}, "kaesolev")
    body = _body(client, tile)
    assert "board__drawing" in body and "Käesolev aasta" in _text(body)


def test_arvestamine_is_never_kept_for_one_lawyer(client, specialist):
    """ADR 0264. The read has no such argument; a step that has one is refused all the same."""
    _on()
    _read(YES)
    question = _ask(
        specialist,
        "get_opinion_outcomes",
        {"year": 2026},
        path="proposals",
        columns=_col(("answered", "Vastatud")),
    )
    step = question.steps[0]
    table = question.card["tables"][0]
    for name in ("lawyer", "jurist", "owner"):
        narrowed = {**step, "arguments": {**step["arguments"], name: "Mari"}}
        assert saved_reads.draft(table, narrowed, TODAY, TODAY) is None

    tile = _pinned(client, question)
    BoardTile.objects.filter(pk=tile.pk).update(recipe={"jurist": "Mari"})
    body = _body(client, tile)
    assert board_reading.GONE in body and "board__drawing" not in body


def test_no_other_saved_read_knows_what_was_taken_into_account():
    """ADR 0264: `query_data` can group by lawyer, so it must have nothing of «arvestamine».

    A field that brings it in fails here, and must then be refused in `saved_reads`."""
    from app.mcp_server.query_data import catalogue

    fields = {
        f"{entity.name}.{f.name}": f"{f.path} {f.label}".lower()
        for entity in catalogue().values()
        for f in entity.fields
    }
    words = ("proposal", "ettepan", "verdict", "outcome", "arvesta", "accept", "ai_helper")
    assert not {n: text for n, text in fields.items() if any(w in text for w in words)}
    assert catalogue().keys() == {
        "matters",
        "opinions",
        "important_dates",
        "engagements",
        "draft_candidates",
        "register_findings",
    }


def test_arvestamine_goes_from_the_tile_with_the_helper(client, specialist):
    question_step = {"tool": "get_opinion_outcomes", "outcome": "ok", "arguments": {"year": 2026}}
    table = {"call": 1, "title": "", "path": "proposals", "keys": ["answered"], "headers": ["x"]}
    question = Question.objects.create(
        user=specialist,
        conversation=uuid.uuid4(),
        text="?",
        status=QuestionStatus.ANSWERED,
        model="x",
        steps=[question_step],
        card={"tables": [{**table, "rows": [["1"]]}]},
    )
    client.force_login(specialist)
    assert _pin(client, question).status_code == 404  # department-wide figures are off


# -- access and arguments at every opening -----------------------------------------------


@pytest.mark.parametrize("tool", ["query_data", "get_opinion_statistics"])
def test_access_narrowed_after_saving_is_narrowed_on_the_tile(client, specialist, teemad, tool):
    """The person's role changed: the tile they kept says so and shows no figure."""
    if tool == "query_data":
        question = _count(specialist, *_between("2026-01-01", "2026-12-31"))
    else:
        question = _ask(
            specialist, tool, {"year": 2026}, path="figures", columns=_col(("topics_received", "T"))
        )
    tile = _pinned(client, question)
    assert _figures(_body(client, tile)) == ["3"]
    specialist.role = factories.AdministratorFactory.build().role
    specialist.save()
    client.force_login(specialist)
    body = _body(client, tile)
    assert board_reading.WITHHELD in body and not _figures(body)


def test_a_person_who_may_no_longer_open_the_data_sees_no_figure(
    client, specialist, teemad, monkeypatch
):
    from app.mcp_server import readers

    tile = _pinned(client, _count(specialist))

    def refused(*args: Any, **kwargs: Any) -> None:
        raise readers.NotFound("x")

    monkeypatch.setattr("app.mcp_server.server.read_labelled", refused)
    body = _body(client, tile)
    assert board_reading.WITHHELD in body and not _figures(body)


@pytest.mark.parametrize(
    "change",
    [
        {"tool": "list_matters"},
        {"tool": "drop_everything"},
        {"arguments": {"entity": "users"}},
        {"arguments": {"entity": "matters", "surprise": 1}},
        {"arguments": {"entity": "matters", "include_test_data": True}},
        {"arguments": {"entity": "matters", "group_by": ["pole_olemas"]}},
        {"arguments": "matters"},
        {"path": "filters"},
        {"path": "rows.0"},
        {"headers": []},
        {"extra": 1},
    ],
)
def test_a_recipe_that_no_longer_fits_shows_the_text_and_no_number(
    client, specialist, teemad, change
):
    """The stored row is checked at each read, whoever or whatever wrote it."""
    tile = _pinned(client, _count(specialist))
    read = json.dumps({**json.loads(tile.recipe["read"]), **change})
    BoardTile.objects.filter(pk=tile.pk).update(recipe={**tile.recipe, "read": read})
    body = _body(client, tile)
    assert board_reading.GONE in body and not _figures(body)
    assert client.get(reverse("matters:my_board")).status_code == 200


@pytest.mark.parametrize(
    "recipe", [{}, {"read": "{"}, {"title": "T", "read": "[]"}, {"title": "T", "read": 1}]
)
def test_a_recipe_that_is_no_read_at_all_is_only_outdated(client, specialist, teemad, recipe):
    tile = _pinned(client, _count(specialist))
    BoardTile.objects.filter(pk=tile.pk).update(recipe=recipe)
    assert board_reading.GONE in _body(client, tile)
    assert client.get(reverse("matters:my_board")).status_code == 200


def test_every_value_a_tile_keeps_is_a_text(client, specialist, teemad):
    """The release before (r209) puts every tile's recipe in a set on Statistika's pages."""
    tile = _pinned(client, _months(specialist))
    assert hash(frozenset(tile.recipe.items()))
    assert all(isinstance(value, str) for value in tile.recipe.values())


def test_a_slow_read_is_called_slow_and_not_outdated(client, specialist, teemad, monkeypatch):
    from app.mcp_server import readers

    tile = _pinned(client, _count(specialist))

    def slow(*args: Any, **kwargs: Any) -> None:
        try:
            raise OperationalError("canceling statement due to statement timeout")
        except OperationalError as error:
            raise readers.ReaderError("too slow") from error

    monkeypatch.setattr("app.mcp_server.server.read_labelled", slow)
    assert board_reading.TIMED_OUT in _body(client, tile)


def test_a_tile_never_asks_the_model_and_works_with_kusi_off(client, specialist, teemad, on):
    tile = _pinned(client, _months(specialist))
    before = Question.objects.count()
    on.STATS_CHAT_ENABLED = False
    assert _figures(_body(client, tile)) == ["1", "1", "1"]
    assert client.get(reverse("matters:my_board")).status_code == 200
    assert Question.objects.count() == before


# -- the period --------------------------------------------------------------------------


def test_this_year_moves_with_the_calendar(client, specialist, teemad, clock):
    tile = _pinned(client, _count(specialist, *_between("2026-01-01", "2026-12-31")))
    assert _figures(_body(client, tile)) == ["3"]
    factories.MatterFactory(reference_year=2027, received_date=dt.date(2027, 1, 1))
    clock(dt.date(2027, 1, 1))
    body = _body(client, tile)
    assert _figures(body) == ["1"] and "Käesolev aasta" in _text(body)


def test_an_answer_saved_the_next_year_keeps_its_own_year(client, specialist, teemad, clock):
    question = _count(specialist, *_between("2026-01-01", "2026-12-31"))
    clock(dt.date(2027, 1, 5))
    tile = _pinned(client, question)
    assert tile.period == "2026" and _figures(_body(client, tile)) == ["3"]


def test_the_boards_period_and_the_tiles_own(client, specialist, teemad):
    tile = _pinned(client, _count(specialist, *_between("2025-01-01", "2025-12-31")))
    assert tile.period == "2025" and _figures(_body(client, tile)) == ["2"]
    page = client.get(reverse("matters:my_board")).content.decode()
    assert "Järgi töölaua perioodi" in page and "Periood: 2025" in _text(page)

    BoardSettings.objects.update_or_create(person=specialist, defaults={"period": "koik"})
    assert _figures(_body(client, tile)) == ["2"]
    assert _choose(client, tile, periood="") == 204
    body = _body(client, tile)
    assert _figures(body) == ["6"] and "Kõik aastad" in _text(body)

    for data, expected in [
        ({"periood": "aasta", "aasta": "2023"}, "1"),
        ({"periood": "vali", "alates": "2026-01-01", "kuni": "2026-04-01"}, "2"),
        ({"periood": "kaesolev"}, "3"),
        ({"periood": "koik"}, "6"),
    ]:
        assert _choose(client, tile, **data) == 204, data
        assert _figures(_body(client, tile)) == [expected], data


@pytest.mark.parametrize(
    "data",
    [
        {"periood": "midagi"},
        {"periood": "aasta", "aasta": "x"},
        {"periood": "vali", "alates": "2026-13-01", "kuni": "2026-01-01"},
        {"periood": "x" * 5000},
        {"periood": "aasta", "aasta": "9" * 5000},
    ],
)
def test_a_period_that_cannot_be_read_changes_nothing(client, specialist, teemad, data):
    tile = _pinned(client, _count(specialist, *_between("2025-01-01", "2025-12-31")))
    assert _choose(client, tile, **data) == 400
    tile.refresh_from_db()
    assert tile.period == "2025"


def test_only_ones_own_saved_answer_has_a_period(client, specialist, other_specialist, teemad):
    theirs = _pinned(client, _count(other_specialist))
    client.force_login(specialist)
    assert _choose(client, theirs, periood="koik") == 404
    plain, _new = board.add(specialist, "BLOCK", "MATTERS_BY_TRACK", {})
    assert _choose(client, plain, periood="koik") == 400
    assert "Järgi töölaua perioodi" not in client.get(reverse("matters:my_board")).content.decode()


def test_a_one_sided_question_keeps_its_span_and_says_it(client, specialist, teemad):
    tile = _pinned(client, _count(specialist, *_between("2025-06-01", None)))
    assert tile.period == "kusitud"
    body = _body(client, tile)
    assert _figures(body) == ["4"] and "Alates 1.6.2025" in _text(body)
    tile = _pinned(client, _count(specialist, *_between(None, "2025-12-31")))
    body = _body(client, tile)
    assert _figures(body) == ["3"] and "Kuni 31.12.2025" in _text(body)


def test_a_count_of_now_has_no_period_to_choose(client, specialist, teemad):
    tile = _pinned(client, _count(specialist))
    text = _text(_body(client, tile))
    assert "Küsi · Hetkeseis" in text
    assert "Järgi töölaua perioodi" not in client.get(reverse("matters:my_board")).content.decode()
    assert _choose(client, tile, periood="2025") == 400


def test_a_name_that_still_says_a_year_keeps_that_years_figures(client, specialist, teemad):
    question = _months(
        specialist,
        title="Teemad 2025 ja 2026 võrdluses",
        columns=_col(("received:month", "Kuu"), ("count", "2026")),
    )
    tile = _pinned(client, question)
    assert tile.period == "2026"
    assert _choose(client, tile, periood="2025") == 400


def _by(user: Any, field: str, **more: Any) -> Question:
    """Teemad received in 2026 by ``field``, the earliest first."""
    return _ask(
        user,
        "query_data",
        {
            "entity": "matters",
            "filters": _between("2026-01-01", "2026-12-31"),
            "group_by": [field],
            "order_by": [{"key": field, "direction": "asc"}],
            **more,
        },
        title="Saabunud teemad",
        path="rows",
        columns=_col((field, "Aeg"), ("count", "Teemasid")),
    )


@pytest.mark.parametrize("more", [{}, {"limit": 100}])
def test_a_long_period_shows_every_month_and_not_the_first_fifty(client, specialist, more):
    """The read's own 50 groups cut «Viimased 5 aastat» at its 50th month without a word."""
    for month in range(60):
        day = dt.date(2022 + month // 12, month % 12 + 1, 5)
        factories.MatterFactory(reference_year=day.year, received_date=day)
    tile = _pinned(client, _by(specialist, "received:month", **more))
    assert _choose(client, tile, periood="viimased5") == 204
    body = _body(client, tile)
    assert _figures(body) == ["1"] * 60 and "12.2026" in body and "01.2022" in body
    assert "(esimesed" not in body


def test_a_limit_that_was_asked_for_stays(client, specialist, teemad):
    tile = _pinned(client, _by(specialist, "received:month", limit=2))
    assert _choose(client, tile, periood="koik") == 204
    assert len(_figures(_body(client, tile))) == 2


def test_more_rows_than_a_tile_draws_are_never_left_out_silently(client, specialist):
    for number in range(205):
        day = dt.date(2025, 1, 1) + dt.timedelta(days=number)
        factories.MatterFactory(reference_year=2025, received_date=day)
    factories.MatterFactory(reference_year=2026, received_date=dt.date(2026, 2, 1))
    tile = _pinned(client, _by(specialist, "received:day"))
    assert "(esimesed" not in _body(client, tile)
    assert _choose(client, tile, periood="koik") == 204
    body = _body(client, tile)
    assert len(_figures(body)) == 200 and "(esimesed 200 rida)" in body


def test_no_caller_can_ask_for_more_than_a_hundred_groups(specialist):
    """What a saved table reads beyond that is not an argument of the tool."""
    asked = {"entity": "matters", "group_by": ["received:day"], "every_group": True}
    assert tools.run(specialist, "query_data", asked).as_step()["outcome"] != "ok"


@pytest.mark.parametrize("key", ["kaesolev", "eelmine", "viimased5", "12kuud", "3kuud", "koik"])
@pytest.mark.parametrize(
    ("tool", "arguments", "path", "column"),
    [
        ("query_data", {"entity": "matters", "filters": _between("2026-01-01", "2026-12-31")},
         "", "matching_records"),
        ("get_opinion_statistics", {"year": 2026}, "figures", "opinions_sent"),
        ("get_opinion_statistics", {"year": 2026}, "by_month", "sent"),
    ],
)  # fmt: skip
def test_every_period_a_read_can_take_is_read(
    client, specialist, teemad, key, tool, arguments, path, column
):
    question = _ask(specialist, tool, arguments, path=path, columns=_col((column, "Arv")))
    tile = _pinned(client, question)
    BoardSettings.objects.update_or_create(person=specialist, defaults={"period": key})
    assert _choose(client, tile, periood="") == 204
    body = _body(client, tile)
    assert board_reading.GONE not in body


# -- the drawing -------------------------------------------------------------------------


def test_the_chosen_view_is_the_one_drawn(client, specialist, teemad):
    tile = _pinned(client, _months(specialist))

    # `stat-views.js` shows the pane the tile names; e2e/test_statistics_board.py sees a view drawn.
    def saved(body: str) -> str:
        assert re.findall(r'data-statview-pane="(\w+)"', body) == ["tulbad", "tabel"]
        return re.findall(r'data-statview-saved="(\w*)"', body)[0]

    assert saved(_body(client, tile)) == ""
    url = reverse("reporting:board_view", args=[tile.pk])
    assert client.post(url, {"view": "tabel"}, **SCRIPT).status_code == 204
    assert saved(_body(client, tile)) == "tabel"


# -- reads with a block of their own -----------------------------------------------------


def test_a_metric_answer_is_the_metrics_own_block(client, specialist, teemad):
    question = _ask(
        specialist,
        "get_metric",
        {"metric": "MATTERS_TOTAL", "period": "2025"},
        path="",
        columns=_col(("value", "Teemasid")),
    )
    tile = _pinned(client, question)
    assert (tile.kind, tile.key, tile.period) == ("BLOCK", "MATTERS_TOTAL", "2025")
    assert "Registriaasta 2025" in _text(_body(client, tile))


def test_a_trend_is_the_overviews_own_panel():
    trend = next(iter(TREND_TITLES))
    step = {
        "tool": "get_opinion_statistics",
        "outcome": "ok",
        "arguments": {"year": 2026},
        "result": {"trends": [{"trend": trend, "years": [{"year": 2026}]}]},
    }
    table = {"title": "", "path": "trends.0.years", "keys": ["year"], "headers": ["Aasta"]}
    found = saved_reads.draft(table, step, TODAY, TODAY)
    assert found is not None and found.key == f"ulevaade-trend-{trend}" and not found.period
    narrowed = {**step, "arguments": {"year": 2026, "lawyer": "Mari"}}
    assert saved_reads.draft(table, narrowed, TODAY, TODAY) is None


# -- the release's own check ---------------------------------------------------------------


def test_the_check_prints_counts_and_no_content(client, specialist, teemad, capsys):
    good = _pinned(client, _months(specialist))
    old = _pinned(client, _count(specialist))
    BoardTile.objects.filter(pk=old.pk).update(recipe={"tool": "x"})
    call_command("check_board_tiles")
    out = capsys.readouterr().out
    assert "QUERY: answered 1, outdated 1" in out
    assert good.title not in out and str(specialist) not in out

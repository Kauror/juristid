# ruff: noqa: F811 - the shared `world` fixture is imported to be used as an argument
"""«Minu statistika töölaud» (docs/adr/0281): one person's own board of Statistika blocks.

A tile is a saved question. What is held here: a tile shows its page's own figures, for
the person who opens it and nobody else's board; what may not be shown is refused at
every opening; and a change is bounded, the person's own, and works without a script.
"""

from __future__ import annotations

import datetime as dt
import html
import re
import uuid
from typing import Any

import pytest
from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.accounts.models import ChartViewPreference
from app.matters import my_statistics
from app.reporting import board, board_blocks, board_reading, metric_catalogue, opinion_views
from app.reporting.context import from_params
from app.reporting.models import BoardSettings, BoardTile
from tests import factories
from tests.test_statistika_chart_downloads import frozen_today, world  # noqa: F401
from tests.test_statistika_opinion_success import YES, _read
from tests.test_statistika_proposal_outcomes import _on

pytestmark = pytest.mark.django_db

BOARD = "matters:my_board"
SCRIPT = {"HTTP_X_TOOLAUD": "1"}


@pytest.fixture(autouse=True)
def empty_board(monkeypatch):
    """A board starts with nothing here; what it does start with: `test_minu_statistika_board`."""
    monkeypatch.setattr(board, "first_tiles", lambda person: [])


def _put(person: Any, key: str, recipe: dict[str, str] | None = None, **more: Any) -> BoardTile:
    tile, _new = board.add(person, "BLOCK", key, recipe or {}, **more)
    return tile


def _body(client: Any, tile: BoardTile) -> str:
    response = client.get(reverse("reporting:board_tile", args=[tile.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _plain(html: str) -> str:
    """Without the ids, which a page and a tile write differently, and the white space."""
    html = re.sub(r'\s(?:id|aria-labelledby|aria-describedby|href)="[^"]*"', "", html)
    return re.sub(r"\s+", "", html)


def _drawing(body: str) -> str:
    drawing = body.split('<div class="board__drawing">')[1].split('<div class="board__foot">')[0]
    return drawing.rpartition("</div>")[0]


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


# -- the page --------------------------------------------------------------------------


def test_an_empty_board_says_so(client, specialist):
    client.force_login(specialist)
    response = client.get(reverse(BOARD))
    body = response.content.decode()
    assert "Töölaual ei ole veel midagi." in body
    assert response.context["period_bar"]["quick"][0]["active"], "opens on «Käesolev aasta»"
    assert not BoardSettings.objects.exists(), "opening the board writes nothing"


def test_the_page_reads_no_figures(client, specialist, world, monkeypatch):
    for key in ("ulevaade-kuud", "MATTERS_TOTAL", "MATTERS_BY_TRACK"):
        _put(specialist, key)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the page asked for a figure")

    monkeypatch.setattr("app.reporting.services.compute", refuse)
    monkeypatch.setattr("app.reporting.opinion_views.figures_for", refuse)
    client.force_login(specialist)
    body = client.get(reverse(BOARD)).content.decode()
    assert body.count("data-board-tile") == 3
    # Three tiles and the suggestions' figures.
    assert body.count('hx-sync="#board-page:queue all"') == 4, "one after another"
    assert body.rindex(reverse("reporting:board_suggestions")) > body.rindex("data-board-tile")


def test_the_pages_queries_do_not_grow_with_the_tiles(client, specialist, world):
    client.force_login(specialist)
    _put(specialist, "ulevaade-kuud")
    client.get(reverse(BOARD))
    with CaptureQueriesContext(
        connection,
    ) as one:
        client.get(reverse(BOARD))
    for key in ("MATTERS_TOTAL", "MATTERS_BY_TRACK", "ulevaade-voog", "ulevaade-aeg"):
        _put(specialist, key)
    with CaptureQueriesContext(connection) as five:
        client.get(reverse(BOARD))
    assert len(five) == len(one)


# -- a tile's figures are the page's ---------------------------------------------------

_OPINION = [block.key for block in board_blocks.BLOCKS.values() if block.is_opinion]
_METRIC = [
    block.key for block in board_blocks.BLOCKS.values() if not (block.is_opinion or block.is_own)
]


@pytest.mark.parametrize("query", [{}, {"jurist": "Mari"}])
def test_an_ulevaade_tile_draws_what_ulevaade_draws(client, specialist, world, query):
    client.force_login(specialist)
    page = client.get(reverse("reporting:dashboard"), {**query, "periood": "kaesolev"})
    query = page.context["board_params"]  # the page writes a lawyer as their own key
    page = _plain(page.content.decode())
    checked = 0
    for key in _OPINION:
        block = board_blocks.BLOCKS[key]
        if block.department_only:
            continue
        body = _body(client, _put(specialist, key, board_blocks.recipe(block, query)))
        assert _plain(_drawing(body)) in page, key
        checked += 1
        BoardTile.objects.all().delete()
    assert checked == 12


@pytest.mark.parametrize("key", _METRIC)
def test_a_metric_tile_reads_the_pages_own_result(client, specialist, world, key):
    """Drawn with figures, or the page's own reason why there are none; never an error."""
    client.force_login(specialist)
    tile = _put(specialist, key)
    body = _body(client, tile)
    reading = board_reading.read(tile, specialist, "kaesolev", dt.date(2026, 11, 16))
    assert reading.note in ("", board_reading.EMPTY)
    block = board_blocks.BLOCKS[key]
    if reading.template and block.kind == board_blocks.CARD:
        page = client.get(reading.source_url).content.decode()
        assert _plain(_drawing(body)) in _plain(page)
    assert "Seisuga" in body


def test_every_catalogued_block_has_its_pages_title():
    """`BLOCKS` names a block before anything is read; the page's spec is the authority."""
    found = opinion_views.figures_for(factories.UserFactory(), {})
    specs = opinion_views.panels(found)
    for key, spec in specs.items():
        assert board_blocks.BLOCKS[f"ulevaade-{key}"].label == spec.title
    for key in _METRIC:
        assert board_blocks.BLOCKS[key].label == metric_catalogue.definition(key).label_et


def test_the_period_is_the_boards_and_follows_the_calendar(client, specialist, world, monkeypatch):
    tile = _put(specialist, "ulevaade-kuud")
    client.force_login(specialist)
    assert "jaan 26" in _body(client, tile)
    assert client.post(reverse("reporting:board_period"), {"periood": "2024"}).status_code == 302
    body = _body(client, tile)
    assert "jaan 24" in body and "2024 ·" in _text(body)
    client.post(reverse("reporting:board_period"), {"periood": "kaesolev"})
    monkeypatch.setattr("django.utils.timezone.localdate", lambda *a, **k: dt.date(2027, 1, 1))
    body = _body(client, tile)
    assert "jaan 26" not in body and "Käesolev aasta" in body


def test_a_chosen_period_is_kept(client, specialist, world):
    client.force_login(specialist)
    days = {"periood": "vali", "alates": "2026-02-01", "kuni": "2026-05-31"}
    client.post(reverse("reporting:board_period"), days)
    bar = client.get(reverse(BOARD)).context["period_bar"]
    assert (bar["chosen"].start_date, bar["chosen"].end_date) == (
        dt.date(2026, 2, 1),
        dt.date(2026, 5, 31),
    )


@pytest.mark.parametrize(
    "params", [{}, {"periood": "homme"}, {"periood": "vali", "alates": "x", "kuni": "y"}]
)
def test_an_unreadable_period_is_refused(client, specialist, params):
    client.force_login(specialist)
    assert client.post(reverse("reporting:board_period"), params).status_code == 400
    assert not BoardSettings.objects.exclude(period="kaesolev").exists()


# -- what may not be shown -------------------------------------------------------------


@pytest.mark.parametrize("key", ["ulevaade-arvestamine", "ulevaade-ettepanekud"])
def test_a_department_only_block_is_never_one_lawyers(client, specialist, key):
    """ADR 0264: neither added under a lawyer's filter, nor shown by a row that has one."""
    _on()
    _read(YES)
    client.force_login(specialist)
    response = client.post(reverse("reporting:board_add"), {"plokk": key, "jurist": "Mari"})
    assert response.status_code == 400
    assert not BoardTile.objects.exists()

    mine = _put(specialist, key)
    assert "board__drawing" in _body(client, mine)
    planted = BoardTile.objects.create(
        person=specialist, kind="BLOCK", key=key, recipe={"jurist": "Mari"}, width=1, position=9
    )
    body = _body(client, planted)
    assert board_reading.GONE in body and "board__drawing" not in body


def test_a_department_only_block_goes_with_the_helper(client, specialist):
    client.force_login(specialist)
    tile = _put(specialist, "ulevaade-arvestamine")
    assert board_reading.GONE in _body(client, tile)
    response = client.post(reverse("reporting:board_add"), {"plokk": "ulevaade-arvestamine"})
    assert response.status_code == 400
    assert (
        "ulevaade-arvestamine"
        not in client.get(reverse(BOARD)).content.decode().split('id="board"')[0]
    )


def test_the_archive_is_withheld_from_who_may_not_read_it(client, administrator):
    """ADR 0175, at every opening: the row alone does not open the archive."""
    client.force_login(administrator)
    key = metric_catalogue.OPINION_ARCHIVE_BY_YEAR
    assert client.post(reverse("reporting:board_add"), {"plokk": key}).status_code == 400
    assert board_reading.WITHHELD in _body(client, _put(administrator, key))
    offered = board_blocks.offered(from_params(administrator, {}))
    assert key not in {block.key for block in offered}


@pytest.mark.parametrize(
    ("key", "recipe"),
    [
        ("ulevaade-kuud", {"jurist": "Kadunud"}),
        ("MATTERS_TOTAL", {"valdkond": "pole-olemas"}),
        ("MATTERS_TOTAL", {"vastutaja": str(uuid.uuid4())}),
        ("MATTERS_TOTAL", {"vastutaja": "katki"}),
        ("EEMALDATUD_PLOKK", {}),
    ],
)
def test_a_tile_whose_filter_is_gone_says_so(client, specialist, world, key, recipe):
    """Never the whole department's figure, and never a zero, under a name that is gone."""
    client.force_login(specialist)
    body = _body(client, _put(specialist, key, recipe))
    assert board_reading.GONE in body and "board__drawing" not in body


def test_a_slow_tile_says_so_and_can_be_asked_again(client, specialist, monkeypatch):
    client.force_login(specialist)
    tile = _put(specialist, "MATTERS_TOTAL")

    def slow(*args: Any, **kwargs: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(2)")

    monkeypatch.setattr("app.reporting.board_reading.STATEMENT_TIMEOUT_MS", 50)
    monkeypatch.setattr("app.reporting.board_reading.services.compute", slow)
    body = _body(client, tile)
    assert "Arvutamine võttis liiga kaua. Proovi uuesti." in _text(body)
    assert f'hx-get="{reverse("reporting:board_tile", args=[tile.pk])}"' in body


def test_another_database_error_is_not_called_slow(client, specialist, monkeypatch):
    client.force_login(specialist)
    tile = _put(specialist, "MATTERS_TOTAL")

    def broken(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("the connection is gone")

    monkeypatch.setattr("app.reporting.board_reading.services.compute", broken)
    with pytest.raises(OperationalError):
        client.get(reverse("reporting:board_tile", args=[tile.pk]))


# -- whose board -----------------------------------------------------------------------

_CHANGES = {
    "reporting:board_rename": {"nimi": "Võõras"},
    "reporting:board_resize": {"laius": "3"},
    "reporting:board_move": {"suund": "ette"},
    "reporting:board_view": {"view": "tabel"},
    "reporting:board_remove": {},
}


def test_another_persons_tile_is_not_found(client, specialist, other_specialist):
    tile = _put(other_specialist, "MATTERS_TOTAL")
    before = BoardTile.objects.values().get(pk=tile.pk)
    client.force_login(specialist)
    assert client.get(reverse("reporting:board_tile", args=[tile.pk])).status_code == 404
    for route, data in _CHANGES.items():
        assert client.post(reverse(route, args=[tile.pk]), data).status_code == 404, route
        assert client.get(reverse(route, args=[tile.pk])).status_code == 405, route
    assert BoardTile.objects.values().get(pk=tile.pk) == before
    assert str(tile.pk) not in client.get(reverse(BOARD)).content.decode()


def test_nobody_signed_out_reaches_it(client, specialist):
    tile = _put(specialist, "MATTERS_TOTAL")
    assert client.get(reverse(BOARD)).status_code == 302
    assert client.get(reverse("reporting:board_tile", args=[tile.pk])).status_code == 302
    client.post(reverse("reporting:board_remove", args=[tile.pk]))
    assert BoardTile.objects.count() == 1


# -- changes ---------------------------------------------------------------------------


def test_a_block_is_added_once_with_the_pages_filters_and_view(client, specialist, world):
    ChartViewPreference.objects.create(user=specialist, key="ulevaade-kuud", view="joon")
    client.force_login(specialist)
    page = client.get(reverse("reporting:dashboard"), {"jurist": "Mari"})
    mari = page.context["jurist"]
    assert f'<input type="hidden" name="jurist" value="{mari}">' in page.content.decode()
    data = {"plokk": "ulevaade-kuud", "jurist": mari, "periood": "2024"}
    response = client.post(reverse("reporting:board_add"), data)
    tile = BoardTile.objects.get()
    assert response.url == f"{reverse(BOARD)}?muuda=1&uus={tile.pk}#plokk-{tile.pk}"
    assert (tile.recipe, tile.view, tile.width) == ({"jurist": mari}, "joon", 1)
    assert (
        '<details class="board__rename board__setting" open>'
        in client.get(response.url).content.decode()
    )

    assert client.post(reverse("reporting:board_add"), data, **SCRIPT).status_code == 204
    assert BoardTile.objects.count() == 1
    page = client.get(reverse("reporting:dashboard"), {"jurist": "Mari"}).content.decode()
    assert f'class="boardpen boardpen--on" href="{reverse(BOARD)}#plokk-{tile.pk}"' in page
    page = client.get(reverse("reporting:dashboard")).content.decode()
    assert f"#plokk-{tile.pk}" not in page, "the whole department's block is another one"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"plokk": "MATTERS_NEVER"},
        {"plokk": "ulevaade-kuud", "jurist": "x" * 201},
        {"plokk": "MATTERS_TOTAL", "vastutaja": "katki"},
    ],
)
def test_an_unknown_block_is_refused(client, specialist, data):
    client.force_login(specialist)
    assert client.post(reverse("reporting:board_add"), data).status_code == 400
    assert not BoardTile.objects.exists()


def test_the_board_holds_twelve_that_are_not_small(client, specialist):
    client.force_login(specialist)
    large = [key for key in _METRIC if not board_blocks.BLOCKS[key].is_number]
    keys = large[: board.MAX_TILES + 1]
    for key in keys[:-1]:
        _put(specialist, key)
    text = "Suuremaid plokke mahub töölauale 12. Eemalda mõni, et teha ruumi."
    refused = client.post(reverse("reporting:board_add"), {"plokk": keys[-1]}, **SCRIPT)
    assert (refused.status_code, refused.content.decode()) == (409, text)
    page = client.post(reverse("reporting:board_add"), {"plokk": keys[-1]}, follow=True)
    assert text in page.content.decode()
    assert BoardTile.objects.count() == board.MAX_TILES


def test_a_name_is_kept_and_a_blank_one_is_the_blocks_own(client, specialist):
    client.force_login(specialist)
    tile = _put(specialist, "MATTERS_TOTAL")
    url = reverse("reporting:board_rename", args=[tile.pk])
    assert client.post(url, {"nimi": "  Minu <b> teemad "}, **SCRIPT).status_code == 204
    assert "Minu &lt;b&gt; teemad</h2>" in client.get(reverse(BOARD)).content.decode()
    assert client.post(url, {"nimi": "x" * 121}).status_code == 400
    assert client.post(url, {"nimi": " "}).status_code == 302
    assert "Teemasid perioodil</h2>" in client.get(reverse(BOARD)).content.decode()


def test_width_view_place_and_removal(client, specialist):
    client.force_login(specialist)
    first, second, third = (
        _put(specialist, key) for key in ("MATTERS_TOTAL", "MATTERS_BY_TRACK", "ulevaade-kuud")
    )

    def post(route: str, tile: BoardTile, **data: str) -> int:
        return client.post(reverse(f"reporting:{route}", args=[tile.pk]), data).status_code

    def order() -> list[Any]:
        return [tile.pk for tile in board.tiles(specialist)]

    assert post("board_resize", second, laius="2") == 302
    assert post("board_resize", second, laius="4") == 400
    assert post("board_view", second, view="sektor") == 204
    assert post("board_view", second, view="kera") == 400
    second.refresh_from_db()
    assert (second.width, second.view) == (2, "sektor")
    assert not ChartViewPreference.objects.exists(), "the block's page keeps its own view"
    assert 'data-statview-saved="sektor"' in _body(client, second)

    assert post("board_move", third, suund="ette") == 302
    assert order() == [first.pk, third.pk, second.pk]
    assert post("board_move", first, suund="ette") == 302
    assert order() == [first.pk, third.pk, second.pk], "the first has no place before it"
    assert post("board_move", first, suund="taha") == 302
    assert order() == [third.pk, first.pk, second.pk]

    # Dragged: before the one named, or last.
    assert post("board_move", second, enne=str(third.pk)) == 302
    assert order() == [second.pk, third.pk, first.pk]
    assert post("board_move", second, enne="") == 302
    assert order() == [third.pk, first.pk, second.pk]
    assert post("board_move", first, enne=str(first.pk)) == 404
    assert post("board_move", first, enne="x") == 400
    assert order() == [third.pk, first.pk, second.pk]
    assert post("board_move", first, suund="alla") == 400

    assert post("board_remove", first) == 302
    assert order() == [third.pk, second.pk]
    _put(specialist, "MATTERS_TOTAL")
    assert order()[:2] == [third.pk, second.pk], "a new tile stands last"


def test_restoring_the_blocks_defaults_leaves_the_board(client, specialist):
    client.force_login(specialist)
    tile = _put(specialist, "MATTERS_BY_TRACK", view="sektor")
    client.post(reverse("accounts:reset_disclosures"))
    assert BoardTile.objects.get(pk=tile.pk).view == "sektor"


def test_haldus_pages_offer_no_board_button(client, specialist):
    client.force_login(specialist)
    for route in ("reporting:quality", "reporting:definitions"):
        assert "Lisa enda statistika lauale" not in client.get(reverse(route)).content.decode()


# -- one's own figures -----------------------------------------------------------------


def _own(person: Any, figure: str) -> BoardTile:
    tile, _new = board.add(person, "OWN", f"oma-{figure}", {})
    return tile


@pytest.fixture
def my_work(specialist, other_specialist):
    """Three entries of one's own this year, one last year, and a colleague's five."""
    mine = factories.MatterFactory(owner=specialist)
    day = timezone.make_aware(dt.datetime(timezone.localdate().year, 1, 1, 12))
    for author, count, when in (
        (specialist, 3, day),
        (specialist, 1, day - dt.timedelta(days=90)),
        (other_specialist, 5, day),
    ):
        for _ in range(count):
            factories.EntryFactory(matter=mine, author=author, occurred_at=when)
    return mine


@pytest.mark.parametrize("figure", [figure.key for figure in my_statistics.OWN])
def test_an_own_tile_shows_what_minu_statistika_shows(client, specialist, my_work, figure):
    client.force_login(specialist)
    body = _body(client, _own(specialist, figure))
    page = client.get(reverse("matters:my_statistics"), {"periood": "aasta"})
    card = next(c for g in page.context["stats"].groups for c in g.cards if c.key == figure)
    assert f">{card.cell.text}</a>" in body
    assert card.hint in body
    assert "Minu statistika" not in body, "the figure itself leads there"
    today_only = figure in ("ule-tahtaja", "sekkumist")
    assert ("Hetkeseis" in body) == today_only
    # The number leads to the same figure and span there.
    address = html.unescape(re.search(r'href="([^"#]+)#mystats-joonis"', body)[1])
    there = client.get(address).context["stats"]
    assert (there.selected.key, there.selected.cell.text) == (figure, card.cell.text)


def test_an_own_tile_is_the_openers_and_follows_the_period(client, specialist, my_work):
    client.force_login(specialist)
    tile = _own(specialist, "sissekanded")
    seen = {}
    for period in ("kaesolev", "eelmine", "koik"):
        year = timezone.localdate().year
        chosen = {"eelmine": str(year - 1)}.get(period, period)
        client.post(reverse("reporting:board_period"), {"periood": chosen})
        seen[period] = re.search(r"metric__value[^>]*>(?:≥ )?(\d+)<", _body(client, tile))[1]
    assert seen == {"kaesolev": "3", "eelmine": "1", "koik": "4"}


def test_a_figure_known_for_today_only_ignores_a_past_period(client, specialist):
    client.force_login(specialist)
    client.post(reverse("reporting:board_period"), {"periood": "2024"})
    body = _body(client, _own(specialist, "ule-tahtaja"))
    assert ">0</a>" in body and "Hetkeseis" in body


def test_the_cards_of_minu_statistika_go_to_the_board(client, specialist):
    client.force_login(specialist)
    page = client.get(reverse("matters:my_statistics")).content.decode()
    assert page.count("data-board-add=") == len(my_statistics.OWN)
    # No filter and no person is taken from the request.
    data = {"plokk": "oma-saadetud", "jurist": "keegi", "vastutaja": "1"}
    assert client.post(reverse("reporting:board_add"), data, **SCRIPT).status_code == 204
    tile = BoardTile.objects.get()
    assert (tile.kind, tile.recipe, tile.person) == ("OWN", {}, specialist)
    page = client.get(reverse("matters:my_statistics")).content.decode()
    assert f"#plokk-{tile.pk}" in page
    assert page.count("data-board-add=") == len(my_statistics.OWN) - 1


def test_the_settings_show_only_while_the_board_is_changed(client, specialist):
    client.force_login(specialist)
    address = reverse(BOARD)
    assert client.get(address).context["editing"], "an empty board offers what to add"
    tile = _put(specialist, "MATTERS_TOTAL")
    assert not client.get(address).context["editing"]
    assert " data-editing" in client.get(address, {"muuda": "1"}).content.decode()
    # A change leads back to the settings it was made from; a period to the page as it was.
    resized = client.post(reverse("reporting:board_resize", args=[tile.pk]), {"laius": "2"})
    assert resized.url == f"{address}?muuda=1#plokk-{tile.pk}"
    period = reverse("reporting:board_period")
    assert client.post(period, {"periood": "koik", "muuda": ""}).url == address
    assert client.post(period, {"periood": "koik", "muuda": "1"}).url == f"{address}?muuda=1"


def test_a_tile_is_not_put_before_another_persons(client, specialist, other_specialist):
    client.force_login(specialist)
    mine, theirs = _put(specialist, "MATTERS_TOTAL"), _put(other_specialist, "MATTERS_TOTAL")
    move = reverse("reporting:board_move", args=[mine.pk])
    assert client.post(move, {"enne": str(theirs.pk)}).status_code == 404


# -- the suggestions -------------------------------------------------------------------


def _suggested(client: Any) -> list[str]:
    return [each["key"] for each in client.get(reverse(BOARD)).context["suggestions"]]


def test_the_suggestions_the_reader_may_see_are_offered(client, specialist):
    client.force_login(specialist)
    every = list(board_blocks.SUGGESTIONS)
    assert len(every) == 8
    assert _suggested(client) == [key for key in every if key != "ulevaade-arvestamine"]
    _on()  # the helper reads the whole department: its block may be shown
    assert _suggested(client) == every


def test_a_suggestion_is_added_under_its_own_name_and_never_returns(client, specialist):
    client.force_login(specialist)
    route = reverse("reporting:board_add")
    client.post(f"{route}?soovitus=1", {"plokk": "ulevaade-kuud"})
    tile = BoardTile.objects.get()
    assert tile.title == "Arvamused kuude kaupa"
    assert "ulevaade-kuud" not in _suggested(client)
    client.post(reverse("reporting:board_remove", args=[tile.pk]))
    assert "ulevaade-kuud" not in _suggested(client)
    # From «Lisa plokk» it is the block under its page's name.
    client.post(route, {"plokk": "ulevaade-kuud"})
    assert BoardTile.objects.get().title == ""


def test_a_hidden_suggestion_stays_hidden_until_all_are_asked_for(
    client, specialist, other_specialist
):
    client.force_login(specialist)
    hide = reverse("reporting:board_hide_suggestion")
    again = reverse("reporting:board_show_suggestions")
    before = _suggested(client)
    assert not client.get(reverse(BOARD)).context["suggestions_hidden"]
    assert client.post(hide, {"plokk": before[0]}, **SCRIPT).status_code == 204
    assert client.post(hide, {"plokk": before[1]}).status_code == 302
    assert client.post(hide, {"plokk": "MATTERS_TOTAL"}).status_code == 400
    assert _suggested(client) == before[2:]
    for key in before[2:]:
        client.post(hide, {"plokk": key})
    page = client.get(reverse(BOARD))
    assert page.context["suggestions_hidden"]
    assert "Soovitused" not in page.content.decode(), "nothing left: the row is gone"

    client.force_login(other_specialist)
    assert _suggested(client) == before, "each person's own"
    client.post(again)
    client.force_login(specialist)
    assert _suggested(client) == []
    _own(specialist, "saadetud")
    client.post(again)
    assert _suggested(client) == before[1:], "one that stands on the board is not suggested"


def test_a_suggestion_shows_the_readers_own_figure(client, specialist, my_work, world):
    client.force_login(specialist)
    keys = list(board_blocks.SUGGESTIONS)
    body = client.get(reverse("reporting:board_suggestions"), {"plokk": keys}).content.decode()
    page = client.get(reverse("matters:my_statistics"), {"periood": "aasta"})
    for card in (c for g in page.context["stats"].groups for c in g.cards):
        if f"oma-{card.key}" in keys:
            figure = body.split(f'id="soovitus-oma-{card.key}"')[1].split("</div>")[0]
            assert f">{card.cell.text}</b>" in figure
    assert 'id="soovitus-ulevaade-kuud"' in body
    assert "soovitus-ulevaade-arvestamine" not in body, "the helper is off"
    unknown = client.get(reverse("reporting:board_suggestions"), {"plokk": "MATTERS_TOTAL"})
    assert "soovitus-" not in unknown.content.decode()


def test_the_suggestions_figures_that_take_too_long_are_left_out(client, specialist, monkeypatch):
    def slow(*args: Any, **kwargs: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = 1")
            cursor.execute("SELECT pg_sleep(1)")

    monkeypatch.setattr(board_reading, "suggested_figures", slow)
    client.force_login(specialist)
    response = client.get(reverse("reporting:board_suggestions"), {"plokk": "oma-saadetud"})
    assert response.status_code == 200 and "soovitus-" not in response.content.decode()

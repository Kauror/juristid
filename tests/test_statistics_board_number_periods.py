"""A number's own period on «Minu statistika», and how many panels fit (docs/adr/0281 §19, §20).

What is held here: which numbers have a period, that «Eelmine nädal» is the last full week from
Monday to Sunday, that the number, its comparison and what its link opens are of that week, that
several periods cost one read, and that small numbers and the other panels each have their limit.
"""

from __future__ import annotations

import datetime as dt
import html
import re
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters import my_statistics
from app.reporting import board, board_blocks, board_reading, tile_period
from app.reporting import context as ctx
from app.reporting.models import BoardSettings, BoardTile
from tests import factories
from tests.synthetic_statistics import _submission

pytestmark = pytest.mark.django_db

SCRIPT = {"HTTP_X_TOOLAUD": "1"}
BOARD = "matters:my_board"
WEEK = ctx.PERIOD_LAST_WEEK
NOW_ONLY = {
    "oma-ule-tahtaja",
    "oma-sekkumist",
    "ACTIVE_FULL_MATTERS",
    "ACTIVE_WITHOUT_NEXT_ACTION",
    "OVERDUE_DO_DEADLINE",
}
NUMBERS = [key for key, block in board_blocks.BLOCKS.items() if block.is_number]


@pytest.fixture
def empty(specialist):
    BoardSettings.objects.create(person=specialist, started=True)
    return specialist


def _put(person: Any, key: str, **more: Any) -> BoardTile:
    block = board_blocks.BLOCKS[key]
    kind = "OWN" if block.is_own else "BLOCK"
    return board.add(person, kind, key, {}, width=block.width, **more)[0]


def _choose(client: Any, tile: BoardTile, **data: str) -> int:
    url = reverse("reporting:board_tile_period", args=[tile.pk])
    return client.post(url, data, **SCRIPT).status_code


def _body(client: Any, tile: BoardTile, *others: BoardTile) -> str:
    url = reverse("reporting:board_tile", args=[tile.pk])
    return client.get(url, {"koos": [str(each.pk) for each in others]}).content.decode()


def _number(body: str) -> str:
    return re.search(r"metric__value[^>]*>\s*([^<]*?)\s*</", body)[1]


def _link(body: str) -> str:
    return html.unescape(re.search(r'metric__value[^>]*href="([^"]+)"', body)[1])


def _at(day: dt.date) -> dt.datetime:
    return timezone.make_aware(dt.datetime(day.year, day.month, day.day, 12))


# -- the week --------------------------------------------------------------------------


@pytest.mark.parametrize("today", [dt.date(2026, 12, 28) + dt.timedelta(days=n) for n in range(7)])
def test_the_last_week_is_the_full_one_before_this(today):
    week = ctx.parse_period(WEEK, today)
    assert (week.first_day, week.last_day) == (dt.date(2026, 12, 21), dt.date(2026, 12, 27))
    assert (week.key, week.label) == (WEEK, "Eelmine nädal")


def test_the_last_week_over_a_new_year():
    week = ctx.last_week(dt.date(2027, 1, 5))
    assert (week.first_day, week.last_day) == (dt.date(2026, 12, 28), dt.date(2027, 1, 3))


@pytest.mark.parametrize(
    ("today", "days"),
    [
        (dt.date(2027, 1, 3), "21.12–27.12"),
        (dt.date(2027, 1, 4), "28.12.2026–3.1.2027"),
        (dt.date(2027, 1, 10), "28.12.2026–3.1.2027"),
        (dt.date(2027, 1, 11), "4.1–10.1"),
    ],
)
def test_the_box_names_the_days_over_a_new_year(empty, today, days):
    for key in ("oma-sissekanded", "ENTRY_COUNT"):
        reading = board_reading.read(_put(empty, key, period=WEEK), empty, "", today)
        assert reading.own_period == f"Eelmine nädal {days}"


# -- which numbers have a period -------------------------------------------------------


@pytest.mark.parametrize("key", NUMBERS)
def test_a_number_over_a_period_has_one_and_one_of_now_has_none(client, empty, key):
    tile = _put(empty, key)
    client.force_login(empty)
    menu = tile_period.menu(tile, empty, timezone.localdate())
    page = client.get(reverse(BOARD)).content.decode()
    assert (menu is None) == (key in NOW_ONLY) == ("data-board-period" not in page)
    assert _choose(client, tile, periood=WEEK) == (400 if key in NOW_ONLY else 204)
    tile.refresh_from_db()
    assert tile.period == ("" if key in NOW_ONLY else WEEK)
    if menu:
        assert [each["label"] for each in menu["quick"]] == [
            "Eelmine nädal",
            "Käesolev aasta",
            "Viimased 12 kuud",
            "Viimased 5 aastat",
            "Kõik aastad",
        ]


def test_a_chart_has_no_period_of_its_own(client, empty):
    tile = _put(empty, "MATTERS_BY_TRACK")
    client.force_login(empty)
    assert _choose(client, tile, periood=WEEK) == 400
    assert "data-board-period" not in client.get(reverse(BOARD)).content.decode()


@pytest.mark.parametrize(
    "data",
    [
        {"periood": "homme"},
        {"periood": "vali", "alates": "2005-01-01", "kuni": "2005-02-01"},
        {"periood": "vali", "alates": "2999-01-01", "kuni": "2999-02-01"},
    ],
)
def test_a_period_no_number_has_is_refused(client, empty, data):
    client.force_login(empty)
    for key in ("oma-sissekanded", "ENTRY_COUNT"):
        assert _choose(client, _put(empty, key), **data) == 400


# -- the number, its comparison and its link -------------------------------------------


@pytest.fixture
def weeks(specialist):
    """Two Teemad and three entries last week, one entry the week before, one of each today."""
    today = timezone.localdate()
    monday = ctx.last_week(today).first_day
    sunday = monday + dt.timedelta(days=6)
    for day in (monday, sunday, today, monday - dt.timedelta(days=1)):
        factories.MatterFactory(owner=specialist, received_date=day)
    matter = factories.MatterFactory(owner=specialist, received_date=dt.date(2020, 5, 5))
    for day in (monday, monday, sunday, today, monday - dt.timedelta(days=1)):
        factories.EntryFactory(matter=matter, author=specialist, occurred_at=_at(day))
    return monday, sunday


def test_a_number_with_its_own_week_leaves_the_others_alone(client, empty, weeks):
    client.force_login(empty)
    own, other = _put(empty, "ENTRY_COUNT"), _put(empty, "oma-sissekanded")
    before = _number(_body(client, own)), _number(_body(client, other))
    assert _choose(client, own, periood=WEEK) == 204
    assert (_number(_body(client, own)), _number(_body(client, other))) == ("3", before[1])
    assert _choose(client, own, periood="") == 204
    assert _number(_body(client, own)) == before[0]


def test_the_box_names_the_week_and_its_days(client, empty, weeks):
    monday, sunday = weeks
    days = f"{monday.day}.{monday.month}–{sunday.day}.{sunday.month}"
    client.force_login(empty)
    for key in ("oma-sissekanded", "ENTRY_COUNT"):
        tile = _put(empty, key)
        assert "board__ownspan" not in _body(client, tile)
        _choose(client, tile, periood=WEEK)
        body = _body(client, tile)
        assert f'<p class="board__ownspan">Eelmine nädal {days}</p>' in body
        assert body.count("Eelmine nädal") == 1
        assert "Käesolev aasta" not in body
    # Another period is named as everywhere else.
    _choose(client, tile, periood="aasta", aasta="2025")
    assert '<p class="board__ownspan">2025</p>' in _body(client, tile)


@pytest.mark.parametrize("key", [k for k in NUMBERS if k.startswith("oma-") and k not in NOW_ONLY])
def test_ones_own_figure_is_its_pages_for_that_week(client, empty, weeks, key):
    monday, _sunday = weeks
    client.force_login(empty)
    tile = _put(empty, key, period=WEEK)
    body = _body(client, tile)
    address = _link(body)
    assert f"periood=nadal&algus={monday.isoformat()}" in address
    there = client.get(address).context["stats"]
    assert there.period.label == "Eelmine nädal"
    assert there.selected.key == key.removeprefix("oma-")
    assert _number(body) == there.selected.cell.text
    # Set against the week before, as its page does.
    assert there.period.comparison.end == monday - dt.timedelta(days=1)
    if there.selected.delta is not None:
        assert "võrreldes eelmise nädalaga" in body
        assert f"{there.selected.arrow} {there.selected.change} võrreldes" in body
    assert "eelmise aastaga" not in body


@pytest.mark.parametrize("period", [WEEK, "2025", "12kuud", "viimased5", ""])
def test_a_figure_is_its_pages_while_another_tile_needs_all_years(client, empty, weeks, period):
    """One read serves every tile: a longer span beside it changes nothing in a figure."""
    client.force_login(empty)
    today = timezone.localdate()
    for day in (today - dt.timedelta(days=370), dt.date(2025, 3, 3), dt.date(2022, 3, 3)):
        factories.MatterFactory(owner=empty, received_date=day)
        factories.EntryFactory(author=empty, occurred_at=_at(day))
    own = [key for key in NUMBERS if key.startswith("oma-")]
    tiles = [_put(empty, key, period="" if key in NOW_ONLY else period) for key in own]
    wide = BoardTile(person=empty, kind="OWN", key="oma-uued", period="koik")
    together = board_reading.own_figures([*tiles, wide], empty, "", today)
    assert together._first.year < 2022
    for tile in tiles:
        reading = board_reading.read(tile, empty, "", today, together)
        card, span = reading.data["card"], reading.data["period"]
        page = client.get(card.url).context["stats"]
        theirs = next(c for group in page.groups for c in group.cards if c.key == card.key)
        assert span == page.period
        for name in ("cell", "delta", "arrow", "change", "tone", "hint", "hint_help", "off"):
            assert getattr(card, name) == getattr(theirs, name), (tile.key, name)


@pytest.mark.parametrize(
    ("key", "count"), [("MATTERS_TOTAL", "2"), ("SUBMISSIONS_SENT", "2"), ("ENTRY_COUNT", "3")]
)
def test_the_statistika_page_behind_a_number_has_the_same_week(client, empty, weeks, key, count):
    for day in (weeks[0] - dt.timedelta(days=1), *weeks):
        matter = factories.MatterFactory(received_date=dt.date(2020, 5, 5))
        _submission(matter, title=f"Arvamus {day}", sent_on=day)
    client.force_login(empty)
    body = _body(client, _put(empty, key, period=WEEK))
    assert _number(body) == count
    address = html.unescape(re.search(r'board__foot"><span><a href="([^"]+)"', body)[1])
    page = client.get(address).content.decode()
    assert 'is-active">Eelmine nädal <span' in page
    assert _number(page.split(f'id="metric-{key}-label"', 1)[1]) == count


def test_the_departments_number_opens_that_weeks_records(client, empty, weeks):
    monday, sunday = weeks
    client.force_login(empty)
    body = _body(client, _put(empty, "MATTERS_TOTAL", period=WEEK))
    assert _number(body) == "2"
    page = client.get(_link(body))
    assert page.status_code == 200
    found = {row.received_date for row in page.context["page"].object_list}
    assert found == {monday, sunday}


def test_the_sent_opinions_link_names_the_days_of_that_week(client, empty, weeks):
    monday, sunday = weeks
    for day in (monday - dt.timedelta(days=1), monday, sunday, sunday + dt.timedelta(days=1)):
        _submission(factories.MatterFactory(), title=f"Arvamus {day}", sent_on=day)
    client.force_login(empty)
    body = _body(client, _put(empty, "SUBMISSIONS_SENT", period=WEEK))
    assert _number(body) == "2"
    address = _link(body)
    assert f"alates={monday.isoformat()}" in address
    assert f"kuni={sunday.isoformat()}" in address
    assert client.get(address).context["total"] == 2


def test_several_periods_are_one_read_with_the_same_figures(client, empty, weeks, monkeypatch):
    client.force_login(empty)
    periods = [WEEK, "2025", "", "koik", "12kuud", "", "", ""]
    own = [key for key in NUMBERS if key.startswith("oma-")]
    tiles = [_put(empty, key) for key in own]
    for tile, period in zip(tiles, periods, strict=True):
        if period and tile.key not in NOW_ONLY:
            assert _choose(client, tile, periood=period) == 204
    alone = {tile.pk: _number(_body(client, tile)) for tile in tiles}
    reads: list[Any] = []
    for name in ("load_series", "present_state"):
        real = getattr(my_statistics, name)
        monkeypatch.setattr(
            my_statistics,
            name,
            lambda *a, _real=real, _name=name, **k: reads.append(_name) or _real(*a, **k),
        )
    first, *rest = tiles
    body = _body(client, first, *rest)
    assert sorted(reads) == ["load_series", "present_state"]
    assert _number(body) == alone[first.pk]
    for tile in rest:
        assert _number(body.split(f"#plokk-{tile.pk}-sisu", 1)[1]) == alone[tile.pk]


# -- how many fit ----------------------------------------------------------------------

SMALL_FULL = "Väikesi arve mahub töölauale 12. Eemalda mõni, et teha ruumi."
LARGE_FULL = "Suuremaid plokke mahub töölauale 12. Eemalda mõni, et teha ruumi."


@pytest.fixture
def full(empty):
    """Twelve small numbers and twelve charts, and what is left of each to add."""
    large = [key for key, block in board_blocks.BLOCKS.items() if not block.is_number]
    large = [key for key in large if key in board_blocks.CATALOGUE]
    for key in (*NUMBERS[:12], *large[:12]):
        _put(empty, key)
    return NUMBERS[12], large[12]


def test_twelve_numbers_fit_beside_twelve_others(client, empty, full):
    client.force_login(empty)
    assert BoardTile.objects.count() == 24
    for key, text in zip(full, (SMALL_FULL, LARGE_FULL), strict=True):
        refused = client.post(reverse("reporting:board_add"), {"plokk": key}, **SCRIPT)
        assert (refused.status_code, refused.content.decode()) == (409, text)
        page = client.post(reverse("reporting:board_add"), {"plokk": key}, follow=True)
        assert text in page.content.decode()
    assert BoardTile.objects.count() == 24
    # Room in one part is room for its own kind only.
    BoardTile.objects.filter(key=NUMBERS[0]).delete()
    add = reverse("reporting:board_add")
    assert client.post(add, {"plokk": full[1]}, **SCRIPT).status_code == 409
    assert client.post(add, {"plokk": full[0]}, **SCRIPT).status_code == 204


def test_a_number_grows_only_where_there_is_room(client, empty, full):
    client.force_login(empty)
    number = BoardTile.objects.get(key=NUMBERS[0])
    order = [each.pk for each in board.tiles(empty)]
    resize = reverse("reporting:board_resize", args=[number.pk])
    move = reverse("reporting:board_move", args=[number.pk])
    for url, data in ((resize, {"laius": "1"}), (move, {"enne": "", "laius": "1"})):
        refused = client.post(url, data, **SCRIPT)
        assert (refused.status_code, refused.content.decode()) == (409, LARGE_FULL)
        assert LARGE_FULL in client.post(url, data, follow=True).content.decode()
    assert [each.pk for each in board.tiles(empty)] == order
    # Within its own part it moves as before.
    assert client.post(move, {"enne": ""}, **SCRIPT).status_code == 204
    BoardTile.objects.filter(key="MATTERS_BY_TRACK").delete()
    BoardTile.objects.filter(width__gt=0).first().delete()
    assert client.post(resize, {"laius": "1"}, **SCRIPT).status_code == 204
    BoardTile.objects.filter(pk=number.pk).update(width=1)
    _put(empty, full[0])
    back = client.post(resize, {"laius": "0"}, **SCRIPT)
    assert (back.status_code, back.content.decode()) == (409, SMALL_FULL)

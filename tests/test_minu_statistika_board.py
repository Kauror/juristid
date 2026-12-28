"""«Minu statistika» is the person's own board (docs/adr/0281 §17, KO 26.12.2026).

What is held here: the board stands under Minu asjad and the old addresses lead on; a person
who has changed nothing sees every figure of their own, and nothing is stored by looking; the
first change stores those panels and then itself; and a board emptied by its person stays empty.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.urls import reverse

from app.matters import my_statistics
from app.reporting import board
from app.reporting.models import BoardSettings, BoardTile

pytestmark = pytest.mark.django_db

BOARD = "matters:my_board"
SCRIPT = {"HTTP_X_TOOLAUD": "1"}
OWN = [f"oma-{figure.key}" for figure in my_statistics.OWN]


def _shown(client: Any) -> list[str]:
    return [item["tile"].key for item in client.get(reverse(BOARD)).context["tiles"]]


# -- where it is -----------------------------------------------------------------------


def test_it_is_the_tab_of_minu_asjad_and_no_tab_of_statistika(client, specialist):
    client.force_login(specialist)
    address = reverse(BOARD)
    assert address == "/minu-asjad/statistika/"
    body = client.get(address).content.decode()
    assert f'<a class="tabs__tab is-active" href="{address}" aria-current="page">' in body
    assert '<nav class="tabs topband" aria-label="Minu lehed">' in body
    assert "Minu statistika töölaud" not in body
    for page in ("reporting:dashboard", "reporting:matters", "reporting:activity"):
        strip = client.get(reverse(page)).content.decode()
        assert "Minu statistika töölaud" not in strip
        assert 'href="/statistika/toolaud/"' not in strip


@pytest.mark.parametrize("query", ["", "?muuda=1", "?muuda=1&uus=5"])
def test_its_first_address_leads_on(client, specialist, query):
    client.force_login(specialist)
    response = client.get(f"/statistika/toolaud/{query}")
    assert (response.status_code, response["Location"]) == (302, f"{reverse(BOARD)}{query}")


def test_a_kept_link_to_a_figure_still_opens_it(client, specialist):
    client.force_login(specialist)
    query = "periood=nadal&algus=2026-11-23&naitaja=uued"
    response = client.get(f"{reverse(BOARD)}?{query}")
    assert response["Location"] == f"{reverse('matters:my_statistics')}?{query}"
    assert client.get(response["Location"]).context["stats"].selected.key == "uued"


def test_nobody_signed_out_is_led_anywhere_but_to_signing_in(client):
    for address in ("/statistika/toolaud/", reverse(BOARD)):
        assert "/minu-asjad/statistika/arvud" not in client.get(address)["Location"]


# -- what it starts with ---------------------------------------------------------------


def test_it_starts_with_every_figure_of_ones_own_and_stores_nothing(client, specialist):
    client.force_login(specialist)
    page = client.get(reverse(BOARD))
    assert [item["tile"].key for item in page.context["tiles"]] == OWN
    assert not page.context["editing"]
    cards = client.get(reverse("matters:my_statistics"), {"periood": "aasta"})
    text = {c.key: c.cell.text for g in cards.context["stats"].groups for c in g.cards}
    for tile in board.tiles(specialist):
        response = client.get(reverse("reporting:board_tile", args=[tile.pk]))
        assert f">{text[tile.key.removeprefix('oma-')]}</a>" in response.content.decode()
    assert not BoardTile.objects.exists()
    assert not BoardSettings.objects.exists()


def test_each_person_has_panels_of_their_own(client, specialist, other_specialist):
    mine = {tile.pk for tile in board.tiles(specialist)}
    theirs = {tile.pk for tile in board.tiles(other_specialist)}
    assert not mine & theirs
    client.force_login(specialist)
    for pk in theirs:
        assert client.get(reverse("reporting:board_tile", args=[pk])).status_code == 404
    pk = next(iter(theirs))
    assert client.post(reverse("reporting:board_remove", args=[pk])).status_code == 404
    assert len(board.tiles(other_specialist)) == len(OWN)


_CHANGES = {
    "reporting:board_rename": {"nimi": "Uus nimi"},
    "reporting:board_resize": {"laius": "3"},
    "reporting:board_move": {"enne": ""},
    "reporting:board_view": {"view": "tabel"},
    "reporting:board_remove": {},
}


@pytest.mark.parametrize("route", _CHANGES)
def test_the_first_change_keeps_the_panel_it_was_made_on(client, specialist, route):
    client.force_login(specialist)
    first = board.tiles(specialist)[0]
    rest = [tile.pk for tile in board.tiles(specialist)[1:]]
    answer = client.post(reverse(route, args=[first.pk]), _CHANGES[route], **SCRIPT)
    assert answer.status_code == 204
    now = [tile.pk for tile in board.tiles(specialist)]
    expected = {
        "reporting:board_remove": rest,
        "reporting:board_move": [*rest, first.pk],
        # No longer small, it stands under the small ones.
        "reporting:board_resize": [*rest, first.pk],
    }.get(route, [first.pk, *rest])
    assert now == expected
    assert BoardTile.objects.filter(person=specialist).count() == len(expected)
    found = BoardTile.objects.filter(pk=first.pk).first()
    if route == "reporting:board_rename":
        assert found is not None and found.title == "Uus nimi"
    if route == "reporting:board_resize":
        assert found is not None and found.width == 3


def test_a_block_added_from_statistika_stands_after_them(client, specialist):
    client.force_login(specialist)
    data = {"plokk": "MATTERS_TOTAL"}
    assert client.post(reverse("reporting:board_add"), data, **SCRIPT).status_code == 204
    assert _shown(client) == [*OWN, "MATTERS_TOTAL"]
    page = client.get(reverse("matters:my_statistics")).content.decode()
    assert "Lisa statistika töölauale" not in page, "each of them stands there already"


def test_choosing_a_period_or_hiding_a_suggestion_loses_no_panel(client, specialist):
    client.force_login(specialist)
    client.post(reverse("reporting:board_period"), {"periood": "koik"})
    assert _shown(client) == OWN
    client.post(reverse("reporting:board_hide_suggestion"), {"plokk": "ulevaade-kuud"})
    assert _shown(client) == OWN


def test_a_board_its_person_emptied_stays_empty(client, specialist):
    client.force_login(specialist)
    for tile in board.tiles(specialist):
        client.post(reverse("reporting:board_remove", args=[tile.pk]), **SCRIPT)
    page = client.get(reverse(BOARD))
    assert page.context["tiles"] == [] and page.context["editing"]
    assert "Töölaual ei ole veel midagi." in page.content.decode()


def test_a_board_from_before_keeps_its_panels(client, specialist):
    """One saved while the board stood on Statistika: no figure is added to it."""
    BoardTile.objects.create(
        person=specialist, kind="BLOCK", key="MATTERS_TOTAL", title="Minu oma", position=1
    )
    BoardSettings.objects.create(person=specialist, period="2025")
    client.force_login(specialist)
    assert _shown(client) == ["MATTERS_TOTAL"]
    data = {"plokk": "MATTERS_BY_TRACK"}
    client.post(reverse("reporting:board_add"), data, **SCRIPT)
    assert _shown(client) == ["MATTERS_TOTAL", "MATTERS_BY_TRACK"]
    assert board.settings_for(specialist).period == "2025"


def test_a_tile_nobody_has_is_not_found_and_adds_nothing_twice(client, specialist):
    client.force_login(specialist)
    for _ in range(2):
        route = reverse("reporting:board_rename", args=[uuid.uuid4()])
        assert client.post(route, {"nimi": "x"}).status_code == 404
    assert _shown(client) == OWN


# -- one read for all of them ----------------------------------------------------------


def test_the_first_panel_of_ones_own_brings_the_rest_with_one_read(
    client, specialist, other_specialist, monkeypatch
):
    client.force_login(specialist)
    first, *rest = board.tiles(specialist)
    page = client.get(reverse(BOARD)).content.decode()
    assert page.count('hx-trigger="load"') == 1
    assert page.count('hx-trigger="boardalone"') == len(rest)
    alone = {
        tile.pk: client.get(reverse("reporting:board_tile", args=[tile.pk])).content.decode()
        for tile in rest
    }
    reads = []
    real = my_statistics.my_statistics
    monkeypatch.setattr(
        my_statistics, "my_statistics", lambda *a, **k: reads.append(a) or real(*a, **k)
    )
    somebody_elses = board.tiles(other_specialist)[1].pk
    body = client.get(
        reverse("reporting:board_tile", args=[first.pk]),
        {"koos": [str(tile.pk) for tile in rest] + [str(somebody_elses), "x"]},
    ).content.decode()
    # This year reaches today: the figures of now need no read of their own.
    assert len(reads) == 1
    assert body.count("hx-swap-oob") == len(rest)
    assert str(somebody_elses) not in body
    for tile in rest:
        part = body.split(f'hx-swap-oob="innerHTML:#plokk-{tile.pk}-sisu"', 1)[1]
        value = alone[tile.pk].split('class="metric__value', 1)[1].split("</a>", 1)[0]
        assert part.split('class="metric__value', 1)[1].split("</a>", 1)[0] == value


def test_a_panel_of_the_department_brings_nothing(client, specialist):
    client.force_login(specialist)
    client.post(reverse("reporting:board_add"), {"plokk": "ulevaade-kuud"})
    *own, added = board.tiles(specialist)
    address = reverse("reporting:board_tile", args=[added.pk])
    body = client.get(address, {"koos": [str(own[0].pk)]}).content.decode()
    assert "hx-swap-oob" not in body
    assert client.get(reverse(BOARD)).content.decode().count('hx-trigger="load"') >= 2


# -- the figures' own page, whatever is on the board -----------------------------------


def test_minu_asjad_leads_to_the_month_and_the_year_without_a_panel(client, specialist):
    client.force_login(specialist)
    for tile in board.tiles(specialist):
        client.post(reverse("reporting:board_remove", args=[tile.pk]), **SCRIPT)
    rail = client.get(reverse("matters:my_work")).content.decode().split("pw-stats-title", 1)[1]
    for kind, words in (("kuu", "SEL KUUL"), ("aasta", "SEL AASTAL")):
        address = f"{reverse('matters:my_statistics')}?periood={kind}"
        assert f'<a href="{address}">{words}</a>' in rail
        assert client.get(address).context["stats"].period.kind == kind

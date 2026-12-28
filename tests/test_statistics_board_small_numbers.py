"""Single numbers stand small in a row on top of «Minu statistika» (docs/adr/0281 §18).

What is held here: which tiles may be small, that they always stand before the others, how a
change of size or place keeps that order, and what the migration does to a board saved before.
How the row looks is `e2e/test_statistics_board_small_numbers.py`.
"""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps
from django.urls import reverse

from app.reporting import board, board_blocks
from app.reporting.models import BoardSettings, BoardTile

pytestmark = pytest.mark.django_db

SCRIPT = {"HTTP_X_TOOLAUD": "1"}
CHART, TABLE = "MATTERS_BY_TRACK", "ulevaade-saatjad"
NUMBERS = ("MATTERS_TOTAL", "ENTRY_COUNT", "SUBMISSIONS_SENT")


@pytest.fixture
def mine(specialist):
    """Two tiles below, and three small ones added between and after them."""
    BoardSettings.objects.create(person=specialist, started=True)
    for key in (CHART, NUMBERS[0], TABLE, *NUMBERS[1:]):
        board.add(specialist, "BLOCK", key, {}, width=board_blocks.BLOCKS[key].width)
    return {tile.key: tile for tile in board.tiles(specialist)}


def _order(person) -> list[str]:
    return [tile.key for tile in board.tiles(person)]


def _post(client, route, tile, **data) -> int:
    return client.post(reverse(f"reporting:{route}", args=[tile.pk]), data, **SCRIPT).status_code


def test_only_a_single_number_is_offered_small(client, specialist, mine):
    small = {key for key, block in board_blocks.BLOCKS.items() if block.width == board_blocks.SMALL}
    assert small == {key for key, block in board_blocks.BLOCKS.items() if block.is_number}
    client.force_login(specialist)
    assert _post(client, "board_resize", mine[CHART], laius="0") == 400
    assert _post(client, "board_move", mine[CHART], enne="", laius="0") == 400
    assert board.tile(specialist, mine[CHART].pk).width == 1
    page = client.get(reverse("matters:my_board")).content.decode()
    assert page.count('name="laius" value="0"') == len(NUMBERS)


def test_the_small_ones_stand_first_in_their_own_order(specialist, mine):
    assert _order(specialist) == [*NUMBERS, CHART, TABLE]


def test_a_changed_size_moves_the_tile_over_the_line_between_them(client, specialist, mine):
    client.force_login(specialist)
    assert _post(client, "board_resize", mine[NUMBERS[0]], laius="2") == 204
    assert _order(specialist) == [*NUMBERS[1:], NUMBERS[0], CHART, TABLE]
    assert _post(client, "board_resize", mine[NUMBERS[0]], laius="0") == 204
    assert _order(specialist) == [*NUMBERS[1:], NUMBERS[0], CHART, TABLE]
    assert board.tile(specialist, mine[NUMBERS[0]].pk).width == 0


def test_a_step_stays_among_ones_own_kind(client, specialist, mine):
    client.force_login(specialist)
    before = _order(specialist)
    assert _post(client, "board_move", mine[NUMBERS[2]], suund="taha") == 204
    assert _post(client, "board_move", mine[CHART], suund="ette") == 204
    assert _order(specialist) == before
    assert _post(client, "board_move", mine[NUMBERS[2]], suund="ette") == 204
    assert _order(specialist) == [NUMBERS[0], NUMBERS[2], NUMBERS[1], CHART, TABLE]
    items = client.get(reverse("matters:my_board")).context["tiles"]
    assert [item["first"] for item in items] == [True, False, False, True, False]
    assert [item["last"] for item in items] == [False, False, True, False, True]


def test_a_drag_can_change_the_size_with_the_place(client, specialist, mine):
    client.force_login(specialist)
    held = mine[NUMBERS[0]]
    assert _post(client, "board_move", held, enne=str(mine[TABLE].pk), laius="1") == 204
    assert _order(specialist) == [*NUMBERS[1:], CHART, NUMBERS[0], TABLE]
    assert _post(client, "board_move", held, enne=str(mine[NUMBERS[2]].pk), laius="0") == 204
    assert _order(specialist) == [NUMBERS[1], NUMBERS[0], NUMBERS[2], CHART, TABLE]


def test_the_number_in_a_row_is_the_persons_choice(client, specialist, other_specialist):
    client.force_login(specialist)
    address = reverse("reporting:board_row_size")
    assert client.get(reverse("matters:my_board")).context["row_size"] == 4
    for refused in ("3", "", "neli"):
        assert client.post(address, {"reas": refused}, **SCRIPT).status_code == 400
    assert not BoardSettings.objects.exists()
    assert client.post(address, {"reas": "5"}, **SCRIPT).status_code == 204
    page = client.get(reverse("matters:my_board"))
    assert page.context["row_size"] == 5
    assert 'data-row="5"' in page.content.decode()
    assert board.settings_for(other_specialist).row_size == 4
    without_script = client.post(address, {"reas": "4"})
    assert without_script["Location"].endswith("?muuda=1")


def test_a_board_saved_before_gets_its_numbers_on_top_and_keeps_the_rest(specialist):
    migration = importlib.import_module("app.reporting.migrations.0010_small_numbers_on_top")
    cards = {key for key, block in board_blocks.BLOCKS.items() if block.kind == board_blocks.CARD}
    assert set(migration.NUMBERS) == cards
    BoardSettings.objects.create(person=specialist, started=True)
    saved = (
        ("BLOCK", CHART, 1),
        ("OWN", "oma-uued", 1),
        ("BLOCK", "MATTERS_TOTAL", 3),
        ("BLOCK", "ENTRY_COUNT", 1),
        ("OWN", "oma-saadetud", 2),
    )
    for kind, key, width in saved:
        board.add(specialist, kind, key, {}, width=width, title=f"Nimi {key}")
    migration.make_small(apps, None)
    assert [(tile.key, tile.width) for tile in board.tiles(specialist)] == [
        ("oma-uued", 0),
        ("ENTRY_COUNT", 0),
        (CHART, 1),
        ("MATTERS_TOTAL", 3),
        ("oma-saadetud", 2),
    ]
    assert all(tile.title == f"Nimi {tile.key}" for tile in board.tiles(specialist))
    migration.make_a_third(apps, None)
    back = BoardTile.objects.filter(person=specialist).order_by("position")
    assert [(tile.kind, tile.key, tile.width) for tile in back] == list(saved)

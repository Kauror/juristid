"""The small numbers on top of «Minu statistika» in a browser (docs/adr/0281 §18)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, sign_in
from e2e.test_statistics_board import EDIT, MEASURE, _clear, _drag, _loaded, _names, _tile

pytestmark = pytest.mark.e2e

KEYS = {
    "MATTERS_BY_TRACK": "Teemad menetlusliigi järgi",
    "MATTERS_BY_STAGE": "Teemad hetkeseisu järgi",
    "MATTERS_TOTAL": "Teemasid perioodil",
    "oma-sissekanded": "Sissekanded",
    "oma-saadetud": "Minu saadetud arvamused",
    "oma-ule-tahtaja": "Tähtaja ületanud",
}
CHARTS, NUMBERS = tuple(KEYS.values())[:2], tuple(KEYS.values())[2:]

#: How many tiles stand in each row of small ones, by their height on the page.
ROWS = """() => {
  const tops = [...document.querySelectorAll('[data-width="0"]')].map(e => e.offsetTop);
  return [...new Set(tops)].map(top => tops.filter(each => each === top).length);
}"""


def _in_a_row(page, count: str) -> None:
    button = page.get_by_role("group", name="Plokke reas").get_by_role("button", name=count)
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")


@pytest.fixture
def board(page, base_url):
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    for key in KEYS:
        page.locator("summary", has_text="Lisa plokk").click()
        page.locator(f'.board__additem[value="{key}"]').click()
        page.wait_for_load_state()
    page.set_viewport_size({"width": 1440, "height": 1600})
    page.goto(f"{base_url}{EDIT}")
    _loaded(page)
    _in_a_row(page, "4")
    yield page
    _clear(page, base_url)


def _saved(page, base_url: str) -> list[str]:
    page.goto(f"{base_url}{EDIT}")
    _loaded(page)
    page.wait_for_function(f"() => ({MEASURE})().overlaps === 0")
    return _names(page)


def test_numbers_stand_small_on_top_as_many_in_a_row_as_chosen(board, base_url):
    page = board
    assert _names(page) == [*NUMBERS, *CHARTS]
    for _more in range(2):  # a fifth and a sixth
        page.locator("summary", has_text="Lisa plokk").click()
        page.locator('.board__additem[value^="oma-"]:not([disabled])').first.click()
        page.wait_for_load_state()
    _saved(page, base_url)
    assert page.evaluate(ROWS) == [4, 2]
    _in_a_row(page, "5")
    page.wait_for_function(f"() => ({ROWS})()[0] === 5")
    _saved(page, base_url)
    assert page.evaluate(ROWS) == [5, 1]
    # «Plokke reas» is there only where its two answers differ (KO 31.12.2026).
    expect(page.locator(".board__rowsize")).to_be_visible()
    for width, rows in ((1000, [3, 3]), (390, [2, 2, 2])):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function(f"() => ({ROWS})()[0] === {rows[0]}")
        assert page.evaluate(ROWS) == rows
        assert page.evaluate(MEASURE)["sideways"] <= 0
        expect(page.locator(".board__rowsize")).to_be_hidden()


@pytest.mark.parametrize("width", [1440, 390])
def test_size_and_order_change_from_the_menu_with_the_keyboard(board, base_url, width):
    page = board
    page.set_viewport_size({"width": width, "height": 900})
    tile = _tile(page, NUMBERS[1])
    menu = tile.locator(".board__menu > summary")
    menu.press("Enter")
    tile.get_by_role("button", name="Liiguta ettepoole").press("Enter")
    expect(menu).to_be_focused()
    assert _names(page)[:2] == [NUMBERS[1], NUMBERS[0]]

    menu.press("Enter")
    tile.get_by_role("button", name="1/3").press("Enter")
    expect(menu).to_be_focused()
    below = [NUMBERS[0], *NUMBERS[2:], NUMBERS[1], *CHARTS]
    assert _names(page) == below
    assert _saved(page, base_url) == below

    menu.press("Enter")
    tile.get_by_role("button", name="1/4").press("Enter")
    expect(menu).to_be_focused()
    expect(tile).to_have_attribute("data-width", "0")
    assert _saved(page, base_url) == [NUMBERS[0], *NUMBERS[2:], NUMBERS[1], *CHARTS]
    menu.press("Enter")
    expect(tile.get_by_role("button", name="Liiguta tahapoole")).to_be_disabled()


def test_a_number_is_dragged_down_and_up_and_a_chart_stays_below(board, base_url):
    page = board
    number, chart = _tile(page, NUMBERS[0]), _tile(page, CHARTS[0])
    _drag(page, number, chart, drop=False)
    expect(number).to_have_attribute("data-width", "0")
    assert _names(page) == [*NUMBERS, *CHARTS]

    with page.expect_response(re.compile(r"/koht/$")) as sent:
        _drag(page, number, chart)
    assert sent.value.status == 204
    down = [*NUMBERS[1:], NUMBERS[0], *CHARTS]
    assert _names(page) == down
    expect(number).to_have_attribute("data-width", "1")
    assert _saved(page, base_url) == down

    with page.expect_response(re.compile(r"/koht/$")) as sent:
        _drag(page, number, _tile(page, NUMBERS[2]))
    assert sent.value.status == 204
    up = [NUMBERS[1], NUMBERS[0], *NUMBERS[2:], *CHARTS]
    assert _names(page) == up
    assert _saved(page, base_url) == up
    expect(number).to_have_attribute("data-width", "0")

    _drag(page, chart, _tile(page, NUMBERS[2]))
    assert _saved(page, base_url) == up
    expect(chart).to_have_attribute("data-width", "1")


def test_a_number_goes_to_the_empty_end_of_the_row(board, base_url):
    page = board
    number = _tile(page, NUMBERS[0])
    menu = number.locator(".board__menu > summary")
    menu.click()
    number.get_by_role("button", name="1/3").click()
    expect(number).to_have_attribute("data-width", "1")
    page.wait_for_load_state("networkidle")
    last = _tile(page, NUMBERS[3]).bounding_box()
    grip = number.locator("[data-board-grip]").bounding_box()
    page.mouse.move(grip["x"] + 8, grip["y"] + 8)
    page.mouse.down()
    page.mouse.move(last["x"] + last["width"] + 60, last["y"] + 40, steps=8)
    with page.expect_response(re.compile(r"/koht/$")):
        page.mouse.up()
    assert _saved(page, base_url) == [*NUMBERS[1:], NUMBERS[0], *CHARTS]
    expect(number).to_have_attribute("data-width", "0")

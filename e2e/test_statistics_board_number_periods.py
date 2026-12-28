"""A number's own period and the two limits of «Minu statistika» in a browser (docs/adr/0281)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, sign_in
from e2e.test_statistics_board import EDIT, _clear, _drag, _loaded, _tile

pytestmark = pytest.mark.e2e

NUMBER, NOW, OTHER = "Sissekanded", "Tähtaja ületanud", "Sissekandeid"
WEEK = re.compile(r"^Eelmine nädal \d+\.\d+–\d+\.\d+$")


def _add(page, *keys: str) -> None:
    for key in keys:
        page.locator("summary", has_text="Lisa plokk").click()
        page.locator(f'.board__additem[value="{key}"]').click()
        page.wait_for_load_state()


@pytest.fixture
def board(page, base_url):
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    _add(page, "oma-sissekanded", "oma-ule-tahtaja", "ENTRY_COUNT")
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.goto(f"{base_url}{EDIT}")
    _loaded(page)
    yield page
    _clear(page, base_url)


@pytest.mark.parametrize("width", [1440, 390])
def test_a_number_gets_a_week_of_its_own_by_keyboard(board, base_url, width):
    page = board
    page.set_viewport_size({"width": width, "height": 900})
    tile = _tile(page, NUMBER)
    tile.locator(".board__menu > summary").focus()
    page.keyboard.press("Enter")
    own = tile.locator("[data-board-own] > summary")
    expect(own).to_contain_text("Järgi töölaua perioodi")
    own.focus()
    page.keyboard.press("Enter")
    week = tile.get_by_role("button", name="Eelmine nädal", exact=True)
    week.focus()
    box = week.bounding_box()
    assert box and 0 <= box["x"] and box["x"] + box["width"] <= width
    page.keyboard.press("Enter")
    expect(tile.locator(".board__ownspan")).to_have_text(WEEK)
    expect(tile.locator(".board__menu > summary")).to_be_focused()
    expect(own).to_contain_text("Eelmine nädal")
    # Only this one, and it is kept.
    expect(page.locator(".board__ownspan")).to_have_count(1)
    page.goto(f"{base_url}/minu-asjad/statistika/")
    _loaded(page)
    expect(_tile(page, NUMBER).locator(".board__ownspan")).to_have_text(WEEK)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    _tile(page, NUMBER).locator(".metric__value").click()
    expect(page.locator("body")).to_contain_text("Eelmine nädal")


def test_a_number_of_now_offers_no_period(board):
    assert _tile(board, NOW).locator("[data-board-period]").count() == 0
    assert _tile(board, OTHER).locator("[data-board-period]").count() == 1


def test_a_number_dragged_into_a_full_part_comes_back_with_the_reason(board, base_url):
    page = board
    for _more in range(12):
        page.locator("summary", has_text="Lisa plokk").click()
        page.locator('.board__additem[value^="ulevaade-"]:not([disabled])').first.click()
        page.wait_for_load_state()
    page.goto(f"{base_url}{EDIT}")
    _loaded(page)
    chart = page.locator('[data-board-tile]:not([data-width="0"])').first
    _drag(page, _tile(page, NUMBER), chart)
    expect(page.get_by_text("Suuremaid plokke mahub töölauale 12.")).to_be_in_viewport()
    expect(_tile(page, NUMBER)).to_have_attribute("data-width", "0")

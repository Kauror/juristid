"""Minu statistika in a browser (FUNC-003, docs/adr/0223 §11).

The crediting and coverage rules are proved in `tests/test_my_statistics`. Here:
the foldout leads to the board, whose panels are one's own figures and lead to the page;
the period bar steps back and the URL keeps it;
a card selects the chart and the records, and the ⓘ opens its definition.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, SANDRA, sign_in

pytestmark = pytest.mark.e2e


def test_the_statistics_heading_leads_to_ones_own_statistics_for_a_period(page, base_url):
    sign_in(page, base_url, SANDRA)

    page.locator("#pw-stats-title").get_by_role("link", name="Minu statistika").click()
    page.wait_for_url(f"{base_url}/minu-asjad/statistika/")
    expect(page.get_by_role("heading", name="Minu statistika")).to_be_visible()
    # The board (docs/adr/0281 §17); a figure's own page is one step below it.
    page.goto(f"{base_url}/minu-asjad/statistika/arvud/")
    expect(page.locator(".mystats__periodlabel")).to_have_text("See nädal")
    expect(page.locator(".mystats__card")).to_have_count(8)
    expect(page.locator(".mystats__card.is-selected")).to_have_count(1)

    # ‹ steps one week back, and the URL keeps the period.
    page.get_by_role("link", name="Eelmine periood").click()
    page.wait_for_url(re.compile(r"periood=nadal&algus="))
    expect(page.locator(".mystats__periodlabel")).to_have_text("Eelmine nädal")

    # A card selects the chart and the list below it.
    page.locator('[data-figure="sissekanded"] .mystats__cardlink').click()
    page.wait_for_url(re.compile(r"naitaja=sissekanded"))
    expect(page.locator('[data-figure="sissekanded"]')).to_have_class(re.compile("is-selected"))
    expect(page.locator("#mystats-joonis")).to_have_text("Sissekanded")
    expect(page.locator(".mystats__cols .statcol")).to_have_count(7)

    # A present-state figure in a past week is not invented.
    expect(page.locator('[data-figure="ule-tahtaja"] .mystats__value')).to_have_text("—")

    # The ⓘ opens its one-sentence definition.
    page.get_by_role("button", name="Selgitus: Sissekanded").click()
    expect(page.locator("#mystats-selgitus-sissekanded")).to_be_visible()


def test_the_board_starts_with_ones_own_figures_and_a_number_opens_its_records(page, base_url):
    """Martin has changed nothing on his board, and this test does not either."""
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/statistika/toolaud/")
    page.wait_for_url(f"{base_url}/minu-asjad/statistika/")
    expect(page.locator("[data-board-tile]")).to_have_count(8)
    expect(page.locator(".board__foot")).to_have_count(8)
    expect(page.locator(".board__setting:visible")).to_have_count(0)
    # Small ones, four in a row and as high as each other.
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.wait_for_load_state("networkidle")
    places = page.locator("[data-board-tile]").evaluate_all(
        "tiles => tiles.map(e => [getComputedStyle(e).gridColumnStart, e.offsetTop])"
    )
    assert [column for column, _top in places] == ["1", "16", "31", "46"] * 2
    assert len({top for _column, top in places}) == 2
    heading = page.get_by_role("heading", name="Minu uued teemad", exact=True)
    number = page.locator("[data-board-tile]").filter(has=heading).locator(".metric__value")
    value = number.inner_text()
    number.click()
    page.wait_for_url(re.compile(r"/minu-asjad/statistika/arvud/\?.*naitaja=uued"))
    card = page.locator('.mystats__card[data-figure="uued"]')
    expect(card.locator(".mystats__value")).to_have_text(value)
    expect(page.get_by_role("heading", name="Kirjed")).to_be_visible()
    page.get_by_role("navigation", name="Minu lehed").get_by_role(
        "link", name="Minu statistika"
    ).click()
    page.wait_for_url(f"{base_url}/minu-asjad/statistika/")

"""Minu tähtajad and Minu jõustumised in a browser.

The populations and the self-only rule are proved in `tests/test_my_dates.py`.
Here: the tab row moves between the pages, the calendar's day links and month
arrows work without script, a count card filters the table, and neither page
scrolls sideways at phone width.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, document_overflows, sign_in

pytestmark = pytest.mark.e2e


def test_the_tab_row_and_the_calendar_work_without_script(page, base_url):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/tahtajad/")

    expect(page.get_by_role("heading", name="Minu tähtajad", exact=True)).to_be_visible()
    tabs = page.get_by_role("navigation", name="Minu lehed")
    expect(tabs.get_by_role("link", name="Minu tähtajad")).to_have_attribute("aria-current", "page")
    expect(page.locator(".mydates__card")).to_have_count(5)
    expect(page.locator(".mycal__grid thead th")).to_have_count(7)

    title = page.locator("#mycal-title")
    before = title.inner_text()
    page.get_by_role("link", name="Järgmised nädalad").click()
    expect(title).not_to_have_text(before)
    page.get_by_role("link", name="Eelmised nädalad").click()
    expect(title).to_have_text(before)

    page.locator(".mycal__day").nth(10).click()
    page.wait_for_url("**paev=**")
    expect(page.locator(".mycal__day[aria-current='date']")).to_have_count(1)

    page.locator(".mydates__card").first.click()
    page.wait_for_url("**aeg=moodunud**")
    expect(page.locator(".mydates__card").first).to_have_attribute("aria-current", "true")

    tabs.get_by_role("link", name="Minu jõustumised").click()
    page.wait_for_url(f"{base_url}/minu-asjad/joustumised/")
    expect(page.get_by_role("heading", name="Minu jõustumised", exact=True)).to_be_visible()
    expect(page.locator(".mydates__headline")).to_contain_text("Järgmise 30 päeva jooksul")


@pytest.mark.parametrize("path", ["/minu-asjad/tahtajad/", "/minu-asjad/joustumised/"])
def test_neither_page_scrolls_sideways_at_phone_width(page, base_url, path):
    page.set_viewport_size({"width": 375, "height": 812})
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}{path}")

    expect(page.locator(".mycal__grid")).to_be_visible()
    assert not document_overflows(page)


@pytest.mark.parametrize("width", [1440, 375])
def test_four_weeks_are_in_view_and_the_rest_scroll(page, base_url, width):
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/tahtajad/")

    in_view = """box => {
      const area = box.getBoundingClientRect();
      const head = box.querySelector('thead th').getBoundingClientRect().bottom;
      return [...box.querySelectorAll('tbody tr')].filter(row => {
        const r = row.getBoundingClientRect();
        return r.top >= head - 1 && r.bottom <= area.bottom + 1;
      }).length;
    }"""
    weeks = page.locator(".mycal__weeks")
    assert weeks.evaluate(in_view) == 4
    expect(weeks.locator("tbody tr")).to_have_count(12)
    last = weeks.locator(".mycal__day").last
    last.scroll_into_view_if_needed()
    # The weekdays stay on top while the weeks move under them.
    expect(weeks.locator("thead th").first).to_be_in_viewport()
    last.click()
    page.wait_for_url("**paev=**")
    expect(page.locator(".mycal__day[aria-current='date']")).to_be_in_viewport()


@pytest.mark.parametrize("width", [1648, 1100, 375])
def test_the_counts_are_one_line_and_the_day_list_is_the_wide_side(page, base_url, width):
    """Layout A (owner, 30.12.2026), and what it becomes where there is less room."""
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/tahtajad/")

    calendar = page.locator(".mycal").bounding_box()
    day = page.locator(".mydates__panel").bounding_box()
    tops = page.locator(".mydates__card").evaluate_all(
        "cards => new Set(cards.map(c => Math.round(c.getBoundingClientRect().top))).size"
    )
    if width == 375:
        assert day["y"] >= calendar["y"] + calendar["height"]
    else:
        assert tops == 1
        assert day["x"] >= calendar["x"] + calendar["width"]
        assert day["width"] > calendar["width"]
    # The calendar's heading keeps to one row beside its buttons.
    assert page.locator(".mycal__title").bounding_box()["height"] < 64
    assert not document_overflows(page)

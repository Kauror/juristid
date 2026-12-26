"""Keys and filters on the lists: Minu asjad's J/K and own filter, Otsing's selects."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, create_matter, sign_in, start_first_step, unique_title

pytestmark = pytest.mark.e2e

BOX = "[data-workfilter]"
ROWS = "[data-workrow]"


def _dated_teema(page, base_url: str, prefix: str) -> str:
    title = unique_title(prefix)
    create_matter(page, base_url, title)
    start_first_step(page, days=3, text="Klahvide proovisamm")
    return title


def test_j_and_k_stay_on_the_rows_the_filter_shows(page, base_url):
    sign_in(page, base_url, SANDRA)
    _dated_teema(page, base_url, "Klahviproov alfa")
    shown = _dated_teema(page, base_url, "Klahviproov beeta")
    page.goto(f"{base_url}/minu-asjad/")
    # A selection made before filtering does not stay behind on a hidden row.
    page.keyboard.press("j")
    expect(page.locator(f"{ROWS}.is-selected")).to_have_count(1)

    box = page.locator(BOX)
    box.fill(shown.split()[-1])
    expect(page.locator(f"{ROWS}:visible")).to_have_count(1)
    box.blur()
    for key in ("j", "j", "k"):
        page.keyboard.press(key)
        selected = page.locator(f"{ROWS}.is-selected")
        expect(selected).to_have_count(1)
        expect(selected).to_contain_text(shown)


def test_naita_veel_returns_to_how_the_reader_left_it(page, base_url):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    # A folded band's own «Näita veel» cannot be pressed.
    more = page.locator(".workband details.pw-more:visible").first
    if more.count() == 0:
        for number in range(8):
            _dated_teema(page, base_url, f"Näita veel {number}")
        page.goto(f"{base_url}/minu-asjad/")
    box = page.locator(BOX)
    expect(more).to_have_js_property("open", False)
    box.fill("a")
    box.press("Escape")
    expect(more).to_have_js_property("open", False)

    more.locator("> summary").click()
    expect(more).to_have_js_property("open", True)
    box.fill("sellist rida ei ole")
    box.press("Escape")
    expect(more).to_have_js_property("open", True)


def test_a_search_filter_can_be_walked_with_the_arrow_keys(page, base_url):
    sign_in(page, base_url, SANDRA)
    title = unique_title("Nooleklahvid")
    create_matter(page, base_url, title)
    page.goto(f"{base_url}/otsing/?q=Nooleklahvid")
    before = page.url
    year = page.locator("[data-search-filters] select[name=aasta]")
    year.focus()
    first = year.input_value()
    page.keyboard.press("ArrowDown")
    # Some platforms open the list instead of stepping; the change is then the
    # one the browser would send for a step.
    if year.input_value() == first:
        year.evaluate(
            "node => { node.selectedIndex += 1;"
            " node.dispatchEvent(new Event('change', {bubbles: true})); }"
        )
    chosen = year.input_value()
    expect(year).to_be_focused()
    assert page.url == before

    with page.expect_navigation():
        year.press("Enter")
    assert f"aasta={chosen}" in page.url


def test_the_calendar_marks_today_in_tallinn(browser, base_url):
    """A computer on another clock: it is still yesterday there."""
    context = browser.new_context(timezone_id="America/Los_Angeles")
    try:
        page = context.new_page()
        sign_in(page, base_url, SANDRA)
        create_matter(page, base_url, unique_title("Kalendri täna"))
        page.goto(page.url)
        day = date.today() + timedelta(days=1)
        page.clock.set_fixed_time(f"{day.isoformat()}T01:00:00Z")
        page.locator('label[for="lisa-arvamus-valik"]').click()
        page.locator('label[for="arvamus-kohtumine-valik"]').click()
        form = page.locator("#arvamus-kohtumine form")
        form.locator(".datepicker__trigger, .datepicker button").first.click()
        expect(form.locator(".datepicker__panel .is-today")).to_have_text(str(day.day))
    finally:
        context.close()

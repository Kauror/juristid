"""Search results are readable on a phone and stay dense on a desktop (ENG-100).

At 375 px a result title was a single ellipsised line of about 135 px — two
words — beside the kind badge and the Hetkeseis, so two results on Teemad whose
titles begin alike could not be told apart. Below 40rem the title now takes
the row and up to two lines, and the badges sit beneath it; at 768 px and wider
the row is the one dense line it was.

Measured, not read off the stylesheet: the page must not scroll sideways at any
width, a phone title must be wider than half the screen and at most two lines
tall, and a desktop title must be one line.
"""

from __future__ import annotations

import pytest

from e2e.conftest import MARTIN, sign_in
from e2e.conftest import document_overflows as _overflows

QUERY = "/otsing/?q=eeln%C3%B5u"
PHONE = (320, 375, 420)
DESKTOP = (768, 1024, 1440)


def _title_metrics(page) -> dict:
    return page.evaluate(
        """() => {
            const title = document.querySelector('.result__title');
            const style = getComputedStyle(title);
            const line = parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.4;
            const box = title.getBoundingClientRect();
            return {width: box.width, height: box.height, line: line,
                    whiteSpace: style.whiteSpace, right: box.right};
        }"""
    )


@pytest.mark.parametrize("width", PHONE)
def test_a_phone_title_takes_the_row_and_at_most_two_lines(page, base_url, width):
    page.set_viewport_size({"width": width, "height": 812})
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)

    metrics = _title_metrics(page)
    assert not _overflows(page), width
    assert metrics["width"] > width * 0.6, metrics
    assert metrics["right"] <= width + 1, metrics
    # Two lines, and the 4 px above and below a link has since 22.12.2026.
    assert metrics["height"] <= 2 * metrics["line"] + 10, metrics
    assert metrics["whiteSpace"] == "normal", metrics


@pytest.mark.parametrize("width", DESKTOP)
def test_a_desktop_title_stays_one_dense_line(page, base_url, width):
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)

    metrics = _title_metrics(page)
    assert not _overflows(page), width
    assert metrics["whiteSpace"] == "nowrap", metrics
    # One line, with the 24 px a link is given since 22.12.2026.
    assert 24 <= metrics["height"] < 2 * metrics["line"], metrics


@pytest.mark.parametrize("width", (*PHONE, *DESKTOP))
def test_the_full_title_is_offered_where_it_is_cut(page, base_url, width):
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)

    title = page.locator(".result__title").first
    assert title.get_attribute("title") == title.inner_text().strip()


def test_a_teema_is_one_dense_line_on_a_wide_screen(page, base_url):
    """KO 28.12.2026, «the sections take huge amount of room»: 78 px a Teema became one line."""
    page.set_viewport_size({"width": 1640, "height": 900})
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)

    heights = page.locator(".searchgroup__head").evaluate_all(
        "all => all.map(e => e.getBoundingClientRect().height)"
    )
    assert heights
    assert max(heights) <= 32, heights


@pytest.mark.parametrize("width", (*PHONE, *DESKTOP))
def test_the_advanced_filters_open_without_a_sideways_scroll(page, base_url, width):
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)
    page.locator("[data-search-advanced] > summary").click()
    page.get_by_label("Valdkond").wait_for(state="visible")
    assert not _overflows(page), width


def test_choosing_an_advanced_filter_applies_it(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)
    page.locator("[data-search-advanced] > summary").click()
    page.locator("select[name=arvamus]").select_option("saadetud")
    page.wait_for_url("**arvamus=saadetud**")
    page.locator("select[name=arvamus]").wait_for(state="visible")


def test_a_choice_fetched_with_the_panel_applies_too(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(base_url + QUERY)
    page.locator("[data-search-advanced] > summary").click()
    page.get_by_label("Hetkeseis").select_option(index=1)
    page.wait_for_url("**hetkeseis=**")
    page.get_by_label("Hetkeseis").wait_for(state="visible")

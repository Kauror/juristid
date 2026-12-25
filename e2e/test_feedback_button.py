"""«Anna tagasisidet» in the bottom-left corner (docs/adr/0263, amended 25.12.2026).

It floats over the page, so what matters in a browser is that it is in view
wherever the page is scrolled, and that nothing has to stay under it: the end of
the page, and the end of the preview sheet on a phone, scroll clear of it.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, document_overflows, sign_in

pytestmark = pytest.mark.e2e

BUTTON = "[data-fbk-toggle]"
SIZES = [(1440, 900), (375, 812)]


def _box(locator):
    box = locator.bounding_box()
    assert box is not None
    return box


@pytest.mark.parametrize(("width", "height"), SIZES)
@pytest.mark.parametrize("path", ["/minu-asjad/", "/teemad/?olek=koik&kaupa=50"])
def test_the_button_stays_in_the_corner_and_the_page_ends_above_it(
    page, base_url, path, width, height
):
    page.set_viewport_size({"width": width, "height": height})
    sign_in(page, base_url, SANDRA)
    page.goto(base_url + path)
    button = page.locator(BUTTON)
    expect(button).to_have_count(1)
    expect(button).to_contain_text("Anna tagasisidet")
    for end in ("0", "document.documentElement.scrollHeight"):
        page.evaluate(f"window.scrollTo(0, {end})")
        box = _box(button)
        assert box["x"] <= 24
        assert height - 24 <= box["y"] + box["height"] <= height
    footer = _box(page.locator(".app__footer p"))
    assert footer["y"] + footer["height"] <= box["y"]
    assert not document_overflows(page)


def test_the_preview_sheet_on_a_phone_ends_above_the_button(page, base_url):
    page.set_viewport_size({"width": 375, "height": 500})
    sign_in(page, base_url, SANDRA)
    page.goto(base_url + "/saabunud/")
    page.locator("[data-mpreview-open]:visible").first.click()
    sheet = page.locator("[data-mpreview-panel]")
    expect(sheet.locator(".mpreview__fact").first).to_be_visible()
    sheet.evaluate("node => { node.scrollTop = node.scrollHeight; }")
    last = sheet.evaluate(
        """node => Math.max(...[...node.querySelectorAll("a, button, p, dd, dt, h2, h3")]
             .filter(part => part.getClientRects().length)
             .map(part => part.getBoundingClientRect().bottom))"""
    )
    assert last <= _box(page.locator(BUTTON))["y"]

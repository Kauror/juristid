"""The line on every open page before the site closes for an update (docs/adr/0275)."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, sign_in

pytestmark = pytest.mark.e2e

LINE = "Eelnõude töölaud sulgub uuendamiseks kell 14.20. Salvesta oma töö."


def test_the_line_appears_stays_between_pages_and_goes(page, base_url):
    sign_in(page, base_url, MARTIN)
    said = {"line": LINE}
    asked = []

    def answer(route):
        asked.append(route.request.url)
        route.fulfill(json=said)

    page.route("**/uuendamine/sulgemine/", answer)
    page.evaluate("sessionStorage.removeItem('closing-notice')")
    page.goto(f"{base_url}/minu-asjad/")
    notice = page.locator("[data-closing-notice]")
    expect(notice).to_be_visible()
    expect(notice).to_have_text(LINE)
    expect(page.locator(".messages", has_text=LINE)).to_have_count(0)
    assert len(asked) == 1

    # Within the minute the next page shows it at once, and asks nobody.
    page.goto(f"{base_url}/teemad/")
    expect(notice).to_have_text(LINE)
    assert len(asked) == 1

    said["line"] = ""
    page.evaluate("sessionStorage.removeItem('closing-notice')")
    page.goto(f"{base_url}/minu-asjad/")
    expect(notice).to_be_hidden()

"""An action that did not work is told where it was pressed.

Each of these is a request the page makes itself, outside HTMX: the × on a file
chosen on «Uus teema», the search for a Teema to link, «Kustuta» on a comment,
the preview of a web address and a chart's PNG. The answer is refused or replaced
in the browser, so nothing here depends on a broken server.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, SANDRA, create_matter, open_add_panel, sign_in, unique_title

pytestmark = pytest.mark.e2e

SIGN_IN_PAGE = "<!doctype html><title>Sisselogimine</title><form><input type=password></form>"


def _signed_out(page, pattern: str) -> None:
    """Answer ``pattern`` as a signed-out request ends: a redirect to a whole page."""
    page.route(
        "**/proovi-sisselogimine/",
        lambda route: route.fulfill(status=200, content_type="text/html", body=SIGN_IN_PAGE),
    )
    page.evaluate(
        """pattern => {
          const real = window.fetch;
          window.fetch = (url, options) => String(url).includes(pattern)
            ? real("/proovi-sisselogimine/").then(answer => {
                Object.defineProperty(answer, "redirected", {value: true});
                return answer;
              })
            : real(url, options);
        }""",
        pattern,
    )


def _staged(page, base_url: str):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/uus/")
    page.locator("#id_files").set_input_files(
        {"name": "lisa.txt", "mimeType": "text/plain", "buffer": b"Lisa 1. Pakendiaruande vorm."}
    )
    rows = page.locator("#intake-failid .dropzone__file")
    expect(rows).to_have_count(1)
    expect(page.locator("[data-intake-remove]")).to_be_visible()
    return rows


def test_a_file_that_was_not_taken_off_is_told(page, base_url):
    rows = _staged(page, base_url)
    address = page.locator("[data-intake-remove-url]").get_attribute("data-intake-remove-url")
    assert address
    page.route(f"**{address}", lambda route: route.fulfill(status=500, body="viga"))
    page.locator("[data-intake-remove]").click()
    notice = page.locator("#intake-failid + [data-request-failure]")
    expect(notice).to_contain_text("Serveris tekkis viga.")
    expect(rows).to_have_count(1)

    page.unroute(f"**{address}")
    page.locator("[data-intake-remove]").click()
    expect(rows).to_have_count(0)
    expect(page.locator("[data-request-failure]")).to_have_count(0)


def test_the_related_teema_search_never_shows_the_sign_in_page(page, base_url):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/uus/")
    picker = page.locator("[data-related-picker]")
    _signed_out(page, picker.get_attribute("data-related-picker"))
    box = picker.locator('input[type="search"]')
    box.evaluate("node => node.closest('details') && (node.closest('details').open = true)")
    box.fill("pakend")
    expect(picker.locator("[data-request-failure]")).to_contain_text("Sisselogimine on aegunud.")
    expect(picker.locator("input[type=password]")).to_have_count(0)


def test_a_comment_that_was_not_deleted_is_told(page, base_url):
    sign_in(page, base_url, MARTIN)
    # A page of its own: no other test's marker lies on this one's.
    create_matter(page, base_url, unique_title("Kommentaari leht"))
    # Without its picture: drawing one is no part of this.
    capture = page.locator("[data-fbk-root]").get_attribute("data-fbk-capture")
    page.route(f"**{capture}", lambda route: route.abort())
    page.locator("[data-fbk-toggle]").click()
    page.locator("main h1").first.click()
    page.locator(".fbk-panel__text").fill("Kommentaar, mida ei kustutata")
    page.locator(".fbk-panel").get_by_role("button", name="Salvesta").click()
    marker = page.locator("[data-fbk-comment]").last
    expect(page.locator(".fbk-panel")).to_have_count(0)
    marker.click()
    page.route("**/kustuta/", lambda route: route.fulfill(status=500, body="{}"))
    panel = page.locator(".fbk-panel")
    panel.get_by_role("button", name="Kustuta").click()
    expect(panel.locator(".fbk-panel__error")).to_have_text("Salvestamine ebaõnnestus.")

    page.unroute("**/kustuta/")
    panel.get_by_role("button", name="Kustuta").click()
    expect(panel).to_have_count(0)


def test_a_failed_address_preview_stops_saying_it_is_reading(page, base_url):
    sign_in(page, base_url, SANDRA)
    create_matter(page, base_url, unique_title("Eelvaade"))
    open_add_panel(page, "lisa-koduleht")
    form = page.locator("[data-publication-form]").first
    address = form.get_attribute("data-preview-url")
    page.route(f"**{address}", lambda route: route.fulfill(status=500, body="viga"))
    with page.expect_response(re.compile(re.escape(address))):
        form.locator("input[name=url]").fill("https://naide.invalid/leht")
    expect(form.locator("[data-publication-status]")).to_be_hidden()


def test_a_chart_picture_that_did_not_load_is_told(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/statistika/")
    page.route("**kuju=png**", lambda route: route.fulfill(status=500, body="viga"))
    menu = page.locator("details.statdownload:has([data-chart-png])").first
    menu.locator("summary").click()
    menu.get_by_role("button", name="PNG", exact=True).click()
    notice = page.locator("[data-chart-failure]")
    expect(notice).to_have_text("Sisu laadimine ebaõnnestus. Proovi uuesti.")
    expect(notice).to_be_visible()

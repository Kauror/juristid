"""Run 3 of the December 2026 bug fix plan, in the browser: what only a page can show."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import (
    MARTIN,
    SANDRA,
    create_matter,
    document_overflows,
    sign_in,
    unique_title,
)

pytestmark = pytest.mark.e2e


def test_one_header_box_is_open_at_a_time_and_a_click_elsewhere_closes_it(page, base_url):
    sign_in(page, base_url, SANDRA)
    create_matter(page, base_url, title=unique_title("Päise kastid"))
    boxes = page.locator("#teema-pais .metaline details.inlineedit")
    first, second = boxes.nth(0), boxes.nth(1)

    first.locator("summary").first.click()
    expect(first).to_have_attribute("open", "")
    page.keyboard.press("Escape")
    expect(first).not_to_have_attribute("open", "")

    first.locator("summary").first.click()
    second.locator("summary").first.click()
    expect(second).to_have_attribute("open", "")
    expect(first).not_to_have_attribute("open", "")

    second.get_by_role("button", name="Tühista").first.click()
    expect(second).not_to_have_attribute("open", "")

    first.locator("summary").first.click()
    page.locator("#praegune-pealkiri").click()
    expect(first).not_to_have_attribute("open", "")


def test_another_persons_open_page_is_named_and_goes_when_they_leave(page, browser, base_url):
    sign_in(page, base_url, SANDRA)
    create_matter(page, base_url, title=unique_title("Praegu avatud"))
    address = page.url.split("#")[0].split("?")[0]
    line = page.locator("[data-also-open]")
    expect(line).to_be_hidden()

    theirs = browser.new_context(base_url=base_url)
    try:
        other = theirs.new_page()
        sign_in(other, base_url, MARTIN)
        other.goto(address)
        expect(other.locator("[data-also-open]")).to_have_text(
            re.compile(r"^Praegu avatud ka: Sandra")
        )
        page.reload()
        expect(line).to_have_text(re.compile(r"^Praegu avatud ka: Martin"))

        # A second tab closed, and a move to another page of the Teema: still there.
        second = theirs.new_page()
        second.goto(address)
        expect(second.locator("[data-also-open]")).to_have_text(re.compile("Sandra"))
        second.close(run_before_unload=False)
        other.reload()
        expect(other.locator("[data-also-open]")).to_have_text(re.compile("Sandra"))
        page.reload()
        expect(line).to_have_text(re.compile(r"^Praegu avatud ka: Martin"))

        other.goto(f"{base_url}/teemad/")
        other.wait_for_load_state("networkidle")
        page.reload()
        page.wait_for_load_state("networkidle")
        expect(line).to_be_hidden()
    finally:
        theirs.close()


@pytest.mark.parametrize("address", ["/teemad/?olek=koik", "/osakond/", "/arvamused/", "/otsing/"])
def test_a_phone_shows_the_page_without_sideways_scrolling(browser, base_url, address):
    phone = browser.new_context(base_url=base_url, viewport={"width": 390, "height": 844})
    try:
        page = phone.new_page()
        sign_in(page, base_url, SANDRA)
        page.goto(f"{base_url}{address}")
        assert not document_overflows(page)
        expect(page.locator(".topbar__ctatext")).to_be_visible()
        assert page.evaluate(
            """() => [...document.querySelectorAll('.table--register, .table--cards, .tabs')]
              .every(box => box.scrollWidth <= box.clientWidth + 1)"""
        )
    finally:
        phone.close()


@pytest.mark.parametrize("width", [320, 375, 1280])
def test_a_signed_out_bell_is_told_at_the_top_of_the_page(browser, base_url, width):
    """It used to be squeezed into the bell's own box, one letter to a line."""
    context = browser.new_context(base_url=base_url, viewport={"width": width, "height": 800})
    try:
        page = context.new_page()
        sign_in(page, base_url, SANDRA)
        page.route(
            "**/teavitused/kell/**",
            lambda route: route.fulfill(
                status=401,
                headers={"X-Juristid-Failure": "sign-in", "X-Juristid-Sign-In": "/konto/"},
                body="",
            ),
        )
        for address in ("/teemad/", "/minu-asjad/", "/osakond/", "/statistika/"):
            page.goto(f"{base_url}{address}")
            notice = page.locator("main > [data-request-failure]")
            expect(notice).to_have_count(1)
            expect(notice).to_contain_text("Sisselogimine on aegunud.")
            expect(page.locator(".topbar [data-request-failure]")).to_have_count(0)

            box = notice.bounding_box()
            assert box is not None and box["width"] > width * 0.8 and box["height"] < 120, box
            assert page.evaluate("document.documentElement.scrollWidth") <= width, address
            # Nothing on the page lies over it: the way back in can be pressed.
            notice.get_by_role("link", name="Logi uuesti sisse").click(trial=True)
    finally:
        context.close()


def test_a_lost_connection_is_told_once_and_goes_when_the_bell_answers_again(page, base_url):
    sign_in(page, base_url, SANDRA)
    asked: list[bool] = []
    lost = True

    def answer(route):
        asked.append(lost)
        if lost:
            route.abort()
        else:
            route.continue_()

    page.route("**/teavitused/kell/**", answer)
    page.goto(f"{base_url}/teemad/")
    notice = page.locator("[data-request-failure]")
    expect(notice).to_have_count(1)

    ask_again = "() => document.body.dispatchEvent(new Event('notificationsChanged'))"
    with page.expect_event(
        "requestfailed", predicate=lambda request: "/teavitused/kell/" in request.url
    ):
        page.evaluate(ask_again)
    expect(notice).to_have_count(1)
    assert len(asked) == 2

    lost = False
    page.evaluate(ask_again)
    expect(notice).to_have_count(0)

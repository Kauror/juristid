"""Kiirklahvid in a real browser: the page, and two promises it makes.

* `/kiirklahvid/` is reached from Haldus → Rakendus beside Uuendused.
* The Lühikokkuvõte editor lost its «Ctrl + Enter salvestab · Esc katkestab»
  caption, so `Esc` needs a click equivalent on the screen: `Loobu` closes the
  box and posts nothing (AGENTS.md: every shortcut has a click equivalent).
* Minu asjad's `Enter` opens the selected row only from inside that row and
  only from something with no Enter of its own: on the row's ⋯ it opens the
  menu, not the Matter (2026-10-25 review, S2).
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from app.core.management.commands.seed_e2e_data import OPEN_TITLE
from e2e.conftest import SANDRA, open_matter, sign_in

pytestmark = pytest.mark.e2e


def test_haldus_rakendus_reaches_the_shortcut_page(page, base_url):
    sign_in(page, base_url, SANDRA)
    # Haldus is a row of the account menu behind the avatar (2026-11-16).
    page.locator(".topbar .settingsmenu__trigger").click()
    page.locator(".topbar").get_by_role("link", name="Haldus", exact=True).click()
    page.wait_for_url(f"{base_url}/haldus/")
    page.get_by_role("link", name="Kiirklahvid", exact=True).click()
    page.wait_for_url(f"{base_url}/kiirklahvid/")
    expect(page.get_by_role("heading", level=1, name="Kiirklahvid")).to_be_visible()
    expect(page.get_by_role("heading", level=2, name="Minu asjad")).to_be_visible()


def test_loobu_closes_the_summary_editor_without_saving(page, base_url):
    sign_in(page, base_url, SANDRA)
    url = open_matter(page, base_url, OPEN_TITLE)

    posts: list[str] = []
    page.on(
        "request",
        lambda request: (
            posts.append(request.url)
            if request.method == "POST" and "/luhikokkuvote/" in request.url
            else None
        ),
    )

    summary = page.locator("#teema-luhikokkuvote")
    editor = summary.locator("details.summary__edit")
    summary.locator(".summary__trigger").click()
    expect(editor).to_have_attribute("open", "")
    box = summary.locator("textarea")
    box.fill("SEDA-EI-SALVESTATA-4471")

    cancel = summary.get_by_role("button", name="Tühista", exact=True)
    expect(cancel).to_be_visible()
    cancel.click()

    expect(editor).not_to_have_attribute("open", "")
    expect(summary.locator(".summary__trigger")).to_be_focused()
    assert posts == []
    # Dropped, not parked: the box is back to what the server rendered.
    assert box.input_value() != "SEDA-EI-SALVESTATA-4471"

    page.goto(url)
    page.wait_for_load_state("networkidle")
    expect(page.locator("#teema-luhikokkuvote")).not_to_contain_text("SEDA-EI-SALVESTATA-4471")


def test_enter_on_a_rows_menu_opens_the_menu_not_the_matter(page, base_url):
    sign_in(page, base_url, SANDRA)  # lands on /minu-asjad/
    first = page.locator("[data-workrow]").first
    expect(first).to_be_visible()

    first.locator(".workrow2__link").focus()
    expect(first).to_have_class(re.compile(r"\bis-selected\b"))

    page.keyboard.press("Tab")
    trigger = first.locator("summary.rowmenu__trigger")
    expect(trigger).to_be_focused()
    page.keyboard.press("Enter")

    expect(first.locator("details.rowmenu")).to_have_attribute("open", "")
    assert page.url == f"{base_url}/minu-asjad/"


def test_enter_elsewhere_on_the_page_does_not_open_the_selected_row(page, base_url):
    """A selection left by J must not turn the bell's Enter into a jump."""
    sign_in(page, base_url, SANDRA)
    first = page.locator("[data-workrow]").first
    expect(first).to_be_visible()

    page.keyboard.press("j")
    expect(first).to_have_class(re.compile(r"\bis-selected\b"))

    # Off the row, on a header control with an Enter of its own:
    # the bell. (Until 2026-11-16 this was the theme switch in the account
    # menu; signed in, the switch is only on Haldus → Seaded now.) Its Enter
    # opens the notification panel, not the selected Matter.
    bell = page.locator("[data-notifbell-trigger]")
    bell.focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-notifpanel]")).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert page.url == f"{base_url}/minu-asjad/"
    expect(bell).to_have_attribute("aria-expanded", "true")

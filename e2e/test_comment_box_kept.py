"""A click beside the «Anna tagasisidet» box keeps the comment being written."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, create_matter, sign_in, unique_title

pytestmark = pytest.mark.e2e


def _begin_comment(page, base_url):
    sign_in(page, base_url, MARTIN)
    # A page of its own: no other test's marker lies on it.
    create_matter(page, base_url, unique_title("Kommentaari leht"))
    page.locator("[data-fbk-toggle]").click()
    page.locator("main h1").first.click()
    box = page.locator(".fbk-panel__text")
    expect(box).to_be_visible()
    return box


def test_a_click_beside_the_comment_box_keeps_what_was_written(page, base_url):
    box = _begin_comment(page, base_url)
    box.fill("Pooleli märkus")

    page.locator("main h1").first.click()
    expect(box).to_have_value("Pooleli märkus")
    page.locator("[data-fbk-toggle]").click()
    expect(box).to_have_value("Pooleli märkus")
    expect(box).to_be_focused()

    page.locator(".fbk-panel").get_by_role("button", name="Tühista").click()
    expect(page.locator(".fbk-panel")).to_have_count(0)


def test_an_empty_comment_box_still_follows_the_click(page, base_url):
    box = _begin_comment(page, base_url)
    page.locator("[data-fbk-toggle]").click()
    expect(box).to_have_count(0)

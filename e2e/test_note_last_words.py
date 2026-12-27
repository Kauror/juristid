"""Leaving the Teema while the note's autosave is still travelling."""

from __future__ import annotations

import uuid

import pytest

from e2e.conftest import MARTIN, await_post, open_matter, sign_in
from e2e.test_note_concurrency import NOTE_SAVE, OPEN_TITLE

pytestmark = pytest.mark.e2e

BOX = "textarea.railnote__area"


def _wait_until_stored(page, text: str) -> None:
    """Read the note in another tab until the server holds ``text``."""
    held = ""
    for _ in range(20):
        page.reload()
        page.wait_for_load_state("networkidle")
        held = page.locator(BOX).input_value()
        if held == text:
            return
    raise AssertionError(f"the server still holds {held!r}")


def test_the_last_words_are_kept_when_the_page_is_left_mid_save(browser, base_url):
    nonce = uuid.uuid4().hex[:8]
    earlier = f"Helista ministeeriumi [{nonce}]\nja küsi tähtaega"
    last = f"{earlier} enne reedet"
    context = browser.new_context()
    try:
        writer = context.new_page()
        reader = context.new_page()
        sign_in(writer, base_url, MARTIN)
        open_matter(writer, base_url, OPEN_TITLE)
        reader.goto(writer.url)

        # The save reaches the server; its answer never reaches the page.
        def answer_never_comes(route) -> None:
            route.fetch()

        writer.route(f"**{NOTE_SAVE}", answer_never_comes)
        writer.locator(BOX).fill(earlier)
        _wait_until_stored(reader, earlier)
        writer.unroute(f"**{NOTE_SAVE}")

        writer.locator(BOX).fill(last)
        writer.goto(f"{base_url}/teemad/")

        _wait_until_stored(reader, last)
    finally:
        context.close()


def test_a_page_that_stays_after_all_keeps_saving(page, base_url):
    """A download, or «stay on this page», fires the same event and unloads nothing."""
    nonce = uuid.uuid4().hex[:8]
    sign_in(page, base_url, MARTIN)
    open_matter(page, base_url, OPEN_TITLE)

    page.locator(BOX).fill(f"Esimene [{nonce}]")
    await_post(page, lambda: page.evaluate("dispatchEvent(new Event('beforeunload'))"), NOTE_SAVE)
    answer = await_post(page, lambda: page.locator(BOX).fill(f"Teine [{nonce}]"), NOTE_SAVE)

    assert answer.status == 200
    assert "Salvestatud" in page.locator("#teema-markme-seis").inner_text()
    _wait_until_stored(page, f"Teine [{nonce}]")

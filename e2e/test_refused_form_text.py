"""Text in a form the server refused stays when something else is saved.

A refusal draws the text again as the field's own value, so the page has to
remember that nobody saved it when the next save replaces the column.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from e2e.conftest import (
    MARTIN,
    create_matter,
    finish_current_action,
    open_add_panel,
    open_done_form,
    set_next_step,
    sign_in,
    unique_title,
    wait_for_htmx,
)

pytestmark = pytest.mark.e2e

MEETING = "#arvamus-kohtumine form"
VICTORY = "#marge-toovoit form"
WORDS = "Kohtumisel lepiti kokku uus ajakava."


def _save_victory(page, text: str) -> None:
    open_add_panel(page, "marge-toovoit")
    page.fill("#id_victory_change", text)
    page.locator(f"{VICTORY} button[type=submit]").click()
    wait_for_htmx(page)
    assert text in (page.locator("#ajajoon").text_content() or "")


def test_a_refused_form_keeps_its_text_through_another_save(page, base_url):
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, unique_title("Keeldutud vorm"))
    open_add_panel(page, "arvamus-kohtumine")
    page.locator(f"{MEETING} [name=summary]").fill(WORDS)
    page.locator(MEETING).get_by_role("button", name="Salvesta", exact=True).click()
    wait_for_htmx(page)
    expect(page.locator(MEETING)).to_contain_text("Sisesta kohtumise kuupäev.")

    _save_victory(page, "Teine salvestus")

    expect(page.locator(f"{MEETING} [name=summary]")).to_have_value(WORDS)
    # Once saved, it is an empty form again and nothing is carried any more.
    open_add_panel(page, "arvamus-kohtumine")
    page.locator(f"{MEETING} [name=occurred_on]").fill("1.12.2025")
    page.locator(MEETING).get_by_role("button", name="Salvesta", exact=True).click()
    wait_for_htmx(page)
    _save_victory(page, "Kolmas salvestus")
    expect(page.locator(f"{MEETING} [name=summary]")).to_have_value("")


def test_refused_text_about_a_finished_task_is_shown_for_copying(browser, base_url):
    """Its task was finished in another tab, so the form cannot be carried over."""
    context = browser.new_context()
    try:
        page = context.new_page()
        sign_in(page, base_url, MARTIN)
        url = create_matter(page, base_url, unique_title("Keeldutud samm"))
        day = date.today() + timedelta(days=5)
        set_next_step(page, "Helista ministeeriumi", f"{day.day}.{day.month}.{day.year}")
        wait_for_htmx(page)
        open_done_form(page)
        composer = page.locator("#praegune-tegevus .composer__body")
        composer.fill(WORDS)
        page.evaluate(
            """() => {
              const host = document.querySelector('#praegune-tegevus .composer__body')
                .closest('[data-draft-host]');
              const box = host.querySelector('.composer__body');
              box.defaultValue = box.value;
              host.setAttribute('data-draft-refused', '');
            }"""
        )
        other = context.new_page()
        other.goto(url)
        other.wait_for_load_state("networkidle")
        finish_current_action(other, "Teises aknas tehtud")
        other.close()

        _save_victory(page, "Pärast teist akent")

        expect(page.locator("section.unsaved")).to_contain_text(WORDS)
    finally:
        context.close()

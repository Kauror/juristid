"""«Nihuta kuupäeva» in a real browser (docs/adr/0143, amendment of 2026-10-26).

A Teema of its own, so the seeded rows other files read keep their days: the
step is dated a week out, moved by a week from its row's `⋯` menu, and the
page comes back on the same desk saying what changed. Choosing a move only
previews it; `Loobu` writes nothing.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from app.core.dates import format_estonian_date
from e2e.conftest import (
    MARTIN,
    create_matter,
    open_disclosure,
    sign_in,
    start_first_step,
    unique_title,
)

pytestmark = pytest.mark.e2e


def _row(page, text):
    return page.locator("[data-workrow]", has_text=text)


def _open_shift(page, row):
    # A band shows its first rows and folds the rest into «Näita veel»
    # (`details.pw-more`). Where this step lands depends on how many of Martin's
    # rows earlier tests on the same browser shard dated ahead of it, so open
    # the fold when the row is in one rather than assume it is above it.
    fold = row.locator("xpath=ancestor::details[contains(concat(' ', @class, ' '), ' pw-more ')]")
    if fold.count():
        open_disclosure(fold.first)
    row.locator(".rowmenu__trigger").click()
    row.get_by_text("Nihuta kuupäeva", exact=True).click()
    return row.locator("form.dateshift")


def test_a_step_is_moved_by_a_week_after_a_preview(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": 1440, "height": 1000})
    step = unique_title("Nihutatav samm")
    create_matter(page, base_url, unique_title("Nihutamise teema"), owner=MARTIN)
    start_first_step(page, days=7, text=step)
    page.goto(f"{base_url}/minu-asjad/?kalender=kuu")

    old = date.today() + timedelta(days=7)
    new = old + timedelta(days=7)
    form = _open_shift(page, _row(page, step))
    expect(form).to_be_visible()
    expect(form.locator(".dateshift__current")).to_contain_text(format_estonian_date(old))

    # Loobu writes nothing and folds the control away.
    form.get_by_text("+1 päev").click()
    form.get_by_role("button", name="Tühista").click()
    expect(form).to_be_hidden()

    form = _open_shift(page, _row(page, step))
    form.get_by_text("+1 nädal").click()
    expect(form.locator(".dateshift__preview")).to_contain_text(format_estonian_date(new))
    form.get_by_role("button", name="Salvesta").click()

    page.wait_for_url(re.compile(r"/minu-asjad/\?kalender=kuu$"))
    expect(page.locator(".messages")).to_contain_text(
        f"Kuupäev muudetud: {old.day}.{old.month} → {new.day}.{new.month}."
    )
    expect(_row(page, step)).to_have_count(1)


# ---------------------------------------------------------------------------
# The row menu's forms arrive when it opens (PERF-04 / UX-16)
# ---------------------------------------------------------------------------


def _focused_text(page):
    return page.evaluate("() => (document.activeElement.textContent || '').trim()")


def _tab_to(page, text, limit=12):
    for _ in range(limit):
        page.keyboard.press("Tab")
        if _focused_text(page) == text:
            return
    raise AssertionError(f"Tab never reached «{text}»")


def _keyboard_open_menu(page, row):
    fold = row.locator("xpath=ancestor::details[contains(concat(' ', @class, ' '), ' pw-more ')]")
    if fold.count():
        open_disclosure(fold.first)
    trigger = row.locator(".rowmenu__trigger")
    trigger.focus()
    page.keyboard.press("Enter")
    expect(row.locator("details.rowmenu")).to_have_js_property("open", True)
    return trigger


def test_the_row_menu_forms_load_on_first_open_and_work_from_the_keyboard(page, base_url):
    """Open, shift a date and save with the keyboard alone, on a menu whose forms
    were not on the page until it opened."""
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": 1440, "height": 1000})
    step = unique_title("Klaviatuuriga nihutatav")
    create_matter(page, base_url, unique_title("Klaviatuuri teema"), owner=MARTIN)
    start_first_step(page, days=7, text=step)
    page.goto(f"{base_url}/minu-asjad/?kalender=kuu")

    row = _row(page, step)
    # Nothing to fill until the menu opens: the page carries an empty slot.
    expect(row.locator("form.dateshift")).to_have_count(0)
    expect(row.locator("form.remindform")).to_have_count(0)

    _keyboard_open_menu(page, row)
    # The first open fetched both folds' forms, before either fold is reached.
    expect(row.locator("form.dateshift")).to_have_count(1)
    expect(row.locator("form.remindform")).to_have_count(1)

    _tab_to(page, "Nihuta kuupäeva")
    page.keyboard.press("Enter")
    form = row.locator("form.dateshift")
    expect(form).to_be_visible()
    old = date.today() + timedelta(days=7)
    new = old + timedelta(days=7)
    expect(form.locator(".dateshift__current")).to_contain_text(format_estonian_date(old))

    page.keyboard.press("Tab")
    expect(form.locator("input[value=paev]")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(form.locator("input[value=nadal]")).to_be_checked()
    expect(form.locator(".dateshift__preview")).to_contain_text(format_estonian_date(new))
    page.keyboard.press("Tab")
    expect(form.get_by_role("button", name="Salvesta")).to_be_focused()
    page.keyboard.press("Enter")

    page.wait_for_url(re.compile(r"/minu-asjad/\?kalender=kuu$"))
    expect(page.locator(".messages")).to_contain_text(
        f"Kuupäev muudetud: {old.day}.{old.month} → {new.day}.{new.month}."
    )


def test_escape_from_a_loaded_fold_closes_the_menu_and_a_reminder_saves(page, base_url):
    """Escape from inside a fetched form folds it, then closes the menu and
    returns focus to its `⋯` (A11Y-05); a reminder typed in the fetched form
    saves and lands back on the row (A11Y-16)."""
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": 1440, "height": 1000})
    step = unique_title("Meeldetuletuse samm")
    create_matter(page, base_url, unique_title("Meeldetuletuse teema"), owner=MARTIN)
    start_first_step(page, days=9, text=step)
    page.goto(f"{base_url}/minu-asjad/")

    row = _row(page, step)
    key = row.get_attribute("data-row-key")
    trigger = _keyboard_open_menu(page, row)
    _tab_to(page, "Lisa meeldetuletus")
    page.keyboard.press("Enter")
    remind = row.locator("details.rowmenu__remind")
    expect(remind).to_have_js_property("open", True)
    note = remind.locator("input[name=note]")
    page.keyboard.press("Tab")
    expect(remind.locator("input[name=remind_on]")).to_be_focused()
    # Escape in a form folds that form away first, to its own summary (JUX-007,
    # static/js/app.js); the next Escape closes the menu onto its ⋯ (A11Y-05).
    page.keyboard.press("Escape")
    expect(remind).to_have_js_property("open", False)
    expect(remind.locator("> summary")).to_be_focused()
    page.keyboard.press("Escape")
    expect(row.locator("details.rowmenu")).to_have_js_property("open", False)
    expect(trigger).to_be_focused()

    # Again, and this time save. The forms are already there: no second fetch.
    page.keyboard.press("Enter")
    expect(row.locator("form.remindform")).to_have_count(1)
    _tab_to(page, "Lisa meeldetuletus")
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    expect(remind.locator("input[name=remind_on]")).to_be_focused()
    page.keyboard.type((date.today() + timedelta(days=3)).strftime("%d.%m.%Y"))
    note.focus()
    page.keyboard.type("Klaviatuurilt")
    with page.expect_navigation():
        page.keyboard.press("Enter")
    page.wait_for_load_state("networkidle")
    expect(page.locator(".messages")).to_contain_text("Meeldetuletus lisatud")
    expect(page.locator(f'.workrow2[data-row-key="{key}"] .rowmenu__trigger')).to_be_focused()

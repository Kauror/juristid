"""`/uuendused/` in a real browser: reached from the footer, opened by hand.

Everything about *what* the page says is proved against the source in
`tests/test_release_notes.py`. What only a browser can show is whether the thing
works as a disclosure: whether the newest day really is expanded on arrival,
whether an older one opens when somebody activates it, whether the keyboard gets
there, and — the claim that decides whether this page needs any code at all —
whether all of that still happens with JavaScript switched off.

The last one is not a theoretical nicety. This repository has two accordion
implementations already; the argument for adding no third is that the browser
does it. A test that drove the page with scripting on would never notice the day
somebody wired one up anyway.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, sign_in

pytestmark = pytest.mark.e2e

URL = "/uuendused/"
DAY = ".relnotes__day"


def days(page):
    return page.locator(DAY)


def shown(page, day):
    """Open the month row a day is folded under, if any, so it can be clicked.

    Finished months fold under one shut row (owner's review 2026-11-18), so
    `days(page).nth(1)` can sit inside one when the newest month has one day.
    """
    month = day.locator("xpath=ancestor::details[contains(@class, 'relnotes__month')]")
    if month.count() and month.get_attribute("open") is None:
        month.locator(":scope > summary").click()
        expect(month).to_have_attribute("open", "")
    return day


def open_from_the_footer(page, base_url: str):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/")
    page.wait_for_load_state("networkidle")
    # The footer's one link: the build time when the image has one, else «Uuendused».
    page.locator(".app__footer").get_by_role("link").click()
    page.wait_for_load_state("networkidle")
    return page


# ---------------------------------------------------------------------------
# Getting there
# ---------------------------------------------------------------------------


def test_the_footer_link_opens_the_release_notes(page, base_url):
    open_from_the_footer(page, base_url)
    assert page.url.endswith(URL)
    expect(page.get_by_role("heading", name="Uuendused", exact=True)).to_be_visible()


def test_the_footer_names_the_organisation_and_links_uuendused(page, base_url):
    """Stage, environment and revision moved to Haldus → Rakendus (2026-10-28)."""
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/")
    footer = page.locator(".app__footer")
    expect(footer).to_contain_text("Eesti Kaubandus-Tööstuskoda")
    expect(footer).not_to_contain_text("versioon")
    expect(footer.get_by_role("link")).to_have_count(1)
    expect(footer.get_by_role("link")).to_have_attribute("href", URL)


# ---------------------------------------------------------------------------
# The disclosure
# ---------------------------------------------------------------------------


def test_the_newest_day_starts_expanded_and_the_rest_do_not(page, base_url):
    open_from_the_footer(page, base_url)
    assert days(page).count() >= 2, "the page needs at least two days to prove this"

    expect(days(page).first).to_have_attribute("open", "")
    for index in range(1, days(page).count()):
        assert days(page).nth(index).get_attribute("open") is None


def test_the_latest_release_note_is_the_open_day(page, base_url):
    """The newest committed entry is what a reader sees first, word for word.

    The functional half of the `uuendused` visual scenario: that scenario
    photographs the page's composition over fixed fixture days, so a release
    note added to `docs/release-notes/uuendused.toml` no longer needs a new
    baseline (audit 2026-10-28, E-02). Which entry is on top, and that each of
    its bullets is shown, is proved here against the file itself.
    """
    from app.core.release_notes import parse_release_notes, release_notes_path

    newest = parse_release_notes(release_notes_path().read_text(encoding="utf-8"))[0]
    open_from_the_footer(page, base_url)
    first = days(page).first
    expect(first).to_have_attribute("open", "")
    expect(first.locator(".accordion__title")).to_have_text(newest.heading)
    expect(first.locator(".accordion__summary")).to_have_text(newest.count_label)
    bullets = first.locator(".relnotes__list > li")
    expect(bullets).to_have_count(len(newest.changes))
    for index, change in enumerate(newest.changes):
        expect(bullets.nth(index)).to_have_text(change)
        expect(bullets.nth(index)).to_be_visible()


def test_the_open_day_shows_its_changes_and_a_shut_one_does_not(page, base_url):
    open_from_the_footer(page, base_url)
    expect(days(page).first.locator("li").first).to_be_visible()
    expect(days(page).nth(1).locator("li").first).to_be_hidden()


def test_an_older_day_opens_when_it_is_activated(page, base_url):
    open_from_the_footer(page, base_url)
    older = shown(page, days(page).nth(1))

    older.locator("summary").click()

    expect(older).to_have_attribute("open", "")
    expect(older.locator("li").first).to_be_visible()
    # Opening one does not shut another: this is a list of days, not a
    # single-selection control.
    expect(days(page).first).to_have_attribute("open", "")


def test_the_newest_day_closes_again(page, base_url):
    open_from_the_footer(page, base_url)
    newest = days(page).first

    newest.locator("summary").click()

    assert newest.get_attribute("open") is None
    expect(newest.locator("li").first).to_be_hidden()


def test_the_keyboard_reaches_a_day_and_opens_it(page, base_url):
    """A `<summary>` is focusable and Enter toggles it — for free, if nothing
    has taken the behaviour over."""
    open_from_the_footer(page, base_url)
    older = shown(page, days(page).nth(1))

    older.locator("summary").focus()
    page.keyboard.press("Enter")

    expect(older).to_have_attribute("open", "")


def test_the_day_is_named_in_words_and_the_count_is_beside_it(page, base_url):
    """The date is text a screen reader reads; the count is supplementary."""
    open_from_the_footer(page, base_url)
    summary = days(page).first.locator("summary")
    assert summary.inner_text().strip()
    expect(summary.locator(".accordion__title")).not_to_be_empty()
    expect(summary.locator(".accordion__summary")).to_contain_text("uuendus")


def test_the_count_matches_the_number_of_changes_under_it(page, base_url):
    open_from_the_footer(page, base_url)
    for index in range(days(page).count()):
        day = days(page).nth(index)
        stated = (day.locator(":scope > summary .accordion__summary").text_content() or "").split()[
            0
        ]
        assert int(stated) == day.locator("li").count()


# ---------------------------------------------------------------------------
# Without any scripting at all
# ---------------------------------------------------------------------------


def test_the_accordion_needs_no_javascript(browser, browser_context_args, base_url):
    """The whole argument for `<details>` over a third accordion component.

    A fresh context with JavaScript disabled, so `app.js` and `ux.js` never run.
    The session is carried in rather than signed in there: the development login
    is a plain form and would probably work, but this test is about the
    disclosure and should not fail for a reason that lives in the sign-in page.

    `browser_context_args` so both contexts are the viewport, locale and time
    zone the rest of the suite runs at.
    """
    context = browser.new_context(**browser_context_args)
    signed_in = context.new_page()
    sign_in(signed_in, base_url, SANDRA)
    state = context.storage_state()
    context.close()

    context = browser.new_context(
        **browser_context_args, java_script_enabled=False, storage_state=state
    )
    page = context.new_page()
    try:
        page.goto(f"{base_url}{URL}")
        expect(page.get_by_role("heading", name="Uuendused", exact=True)).to_be_visible()

        newest, older = page.locator(DAY).first, shown(page, page.locator(DAY).nth(1))
        expect(newest).to_have_attribute("open", "")
        expect(older.locator("li").first).to_be_hidden()

        older.locator("summary").click()
        expect(older.locator("li").first).to_be_visible()
    finally:
        context.close()


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [1440, 1280, 1024, 390])
def test_the_page_stays_usable_at_every_width(page, base_url, width):
    """Nothing overflows sideways, and the day is still operable.

    390px is not a supported workstation width and is included anyway: this is
    the one page somebody plausibly opens on a phone, and a horizontal scrollbar
    on a list of sentences would be a defect nowhere else in the product has.
    """
    open_from_the_footer(page, base_url)
    page.set_viewport_size({"width": width, "height": 900})
    page.wait_for_timeout(120)

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"{width}px: the page scrolls sideways by {overflow}px"

    # `shown`, like every other test here that opens the second day: a release
    # note in a new calendar month (r103's 2026-12-01 day) folds the previous
    # month, and the second day then sits inside a shut month row.
    older = shown(page, days(page).nth(1))
    older.locator("summary").click()
    expect(older.locator("li").first).to_be_visible()

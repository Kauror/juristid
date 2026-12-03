"""Teemad in a browser: the search that answers while you type.

Everything here is proved against the database elsewhere. What only a browser
can show is whether the *interaction* works — whether results move without
pressing Enter, whether the address bar keeps up, and whether Back lands where
the reader left. Those are properties of HTMX, history and a real keyboard, and
no server-side test observes any of them.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import ADMIN, MARTIN, sign_in

pytestmark = pytest.mark.e2e

#: Seeded by `manage.py seed_e2e_data`. Named here rather than queried: a
#: browser test with database access could read around an authorization bug in
#: the interface and never fail (e2e/conftest.py).
OPEN_TITLE = "Tavaline avatud teema kõigile nähtav"
ARCHIVE_TITLE = "Arhiiviteema 2014 sünteetiline registrikirje"
RESTRICTED_WORD = "konfidentsiaalne"
MINISTRY = "Näidisministeerium"


def open_register(page, base_url):
    """The whole register, not its first page.

    The v2 design set the default page size to twelve, so a row this suite
    seeded is on page one only until some other test files a thirteenth Matter.
    `?kaupa=koik` asks for the size control's own «kõik» (02-EKRAANID §C).
    """
    page.goto(f"{base_url}/teemad/?olek=koik&kaupa=koik")
    expect(page.get_by_role("heading", name="Teemad")).to_be_visible()


def show_all(page):
    """Ask the filtered register for every row, not its first page.

    `open_register` above already explains why this suite reads the whole
    register rather than page one. What it cannot do is survive `Filtreeri`:
    the advanced panel rebuilds the query string from its own fields, the size
    control is not one of them, and the answer therefore comes back at the
    default twelve rows however the reader arrived.

    That turns "did the filter keep the seeded Teema" into "did the rest of the
    browser suite file twelve Matters first", which is a question about how the
    partition happened to group the files (`ci_sharding.py`) and not about the
    filter. Asked again here, so the assertion after a filter means the same
    thing as the assertion before one.
    """
    page.goto(f"{page.url}&kaupa=koik")
    page.wait_for_load_state("networkidle")
    return page


def result_count(page) -> int:
    """The number the page itself is claiming, not the rows we can see."""
    text = page.locator(".registercount strong").inner_text()
    return int(text.strip())


def rows(page):
    """The register's rows, named by the register's own class.

    `.table--register` rather than `.table`, and the same everywhere below.
    Since docs/adr/0047 the Teemad page carries a second table — the Arvamused
    section under the register — so a bare `.table` is a strict-mode violation
    and, worse, would sometimes silently assert against the wrong list. The
    class was always on the markup; only the selector was vaguer than what it
    meant.
    """
    return page.locator(".table--register tbody tr")


def chip_text(page) -> str:
    """Every chip's text, joined.

    `.filterchip` legitimately matches several elements — one per active
    dimension, plus `Tühjenda kõik` — so asserting against the locator itself is
    a strict-mode violation the moment a second filter is applied. What the
    tests below actually mean is "this appears somewhere in the chip strip".
    """
    return " · ".join(page.locator("#teemad-tulemused .filterchip").all_inner_texts())


# -- the search box ----------------------------------------------------------


def test_the_register_carries_a_search_box(page, base_url, screenshots):
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)

    box = page.locator("#teemad-otsing")
    expect(box).to_be_visible()
    expect(box).to_have_attribute("type", "search")
    screenshots(page, "teemad-otsing")


def test_results_update_without_pressing_enter(page, base_url):
    """The whole point. A keystroke, a pause, a narrower list (brief 7)."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)

    before = result_count(page)
    assert before >= 2, "the seeded world is too small to narrow"

    page.locator("#teemad-otsing").press_sequentially("Tavaline", delay=40)

    expect(page.locator(".registercount")).to_contain_text("Tavaline")
    expect(rows(page)).to_have_count(1)
    expect(page.locator(".table--register")).to_contain_text(OPEN_TITLE)
    assert result_count(page) < before


def test_the_address_bar_keeps_up(page, base_url):
    """A search worth arguing about is one somebody can paste into a message."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)

    page.locator("#teemad-otsing").press_sequentially("Tavaline", delay=40)
    page.wait_for_url(re.compile(r"[?&]q=Tavaline"))


def test_a_pasted_search_url_renders_the_same_thing(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?olek=koik&q=Tavaline")

    expect(page.locator("#teemad-otsing")).to_have_value("Tavaline")
    expect(rows(page)).to_have_count(1)


def test_back_returns_to_the_previous_search(page, base_url):
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    unfiltered = result_count(page)

    page.locator("#teemad-otsing").press_sequentially("Tavaline", delay=40)
    page.wait_for_url(re.compile(r"[?&]q=Tavaline"))
    expect(rows(page)).to_have_count(1)

    page.go_back()
    expect(page.locator(".registercount strong")).to_have_text(str(unfiltered))

    page.go_forward()
    expect(rows(page)).to_have_count(1)


def test_enter_writes_one_history_entry(page, base_url):
    """One Enter, one place in the history (2026-10-23 bug-bounty, B-04).

    Chromium fires both `submit` and the search box's own `search` event on
    Enter, and the form listened for both — so a search written and sent with
    Enter pushed the same address twice, and the first Back went nowhere.
    """
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    unfiltered_url = page.url
    before = page.evaluate("history.length")

    box = page.locator("#teemad-otsing")
    box.fill("Tavaline")
    box.press("Enter")
    page.wait_for_url(re.compile(r"[?&]q=Tavaline"))
    expect(rows(page)).to_have_count(1)
    # Long enough for a second request to answer and push, had one been sent.
    page.wait_for_timeout(800)
    assert page.evaluate("history.length") == before + 1

    page.go_back()
    expect(page).to_have_url(unfiltered_url)
    expect(box).to_have_value("")


def test_enter_after_the_live_answer_writes_no_second_entry(page, base_url):
    """Typing, waiting for the answer, then Enter: still one place in history.

    The live search pushes `?q=…` after its 250 ms pause; an Enter pressed after
    that asks for the very same address, and pushing it again left two
    identical entries — the first Back stayed on the same search (2026-10-23
    bug-bounty, B-04 residue found by the verifier).
    """
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    unfiltered_url = page.url
    before = page.evaluate("history.length")

    box = page.locator("#teemad-otsing")
    box.press_sequentially("Tavaline", delay=40)
    page.wait_for_url(re.compile(r"[?&]q=Tavaline"))
    expect(rows(page)).to_have_count(1)
    assert page.evaluate("history.length") == before + 1
    searched_url = page.url

    with page.expect_response(lambda r: "q=Tavaline" in r.url):
        box.press("Enter")
    page.wait_for_load_state("networkidle")
    expect(page).to_have_url(searched_url)
    expect(rows(page)).to_have_count(1)
    assert page.evaluate("history.length") == before + 1

    page.go_back()
    expect(page).to_have_url(unfiltered_url)
    expect(box).to_have_value("")


def test_clearing_the_search_restores_the_register(page, base_url):
    sign_in(page, base_url, MARTIN)
    # Measured where `Tühjenda kõik` actually lands: it clears every register
    # parameter, `olek` included, so the register it restores is the default
    # one. Reading the count from `?olek=koik` first and comparing it to the
    # default scope afterwards compares two different populations.
    page.goto(f"{base_url}/teemad/?kaupa=koik")
    page.wait_for_load_state("networkidle")
    unfiltered = result_count(page)

    open_register(page, base_url)

    page.locator("#teemad-otsing").press_sequentially("Tavaline", delay=40)
    expect(rows(page)).to_have_count(1)

    # Scoped to the chip strip. The advanced panel has a `Tühjenda kõik` of its
    # own, it sits earlier in the document, and inside a closed `<details>` it is
    # not clickable — `.first` would find that one.
    page.locator("#teemad-tulemused .filterchip--clear").click()
    expect(page.locator(".registercount strong")).to_have_text(str(unfiltered))
    expect(page.locator("#teemad-otsing")).to_have_value("")


def test_a_search_with_no_answers_says_so(page, base_url):
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)

    page.locator("#teemad-otsing").press_sequentially("zzzpuuduvsõna", delay=30)
    expect(page.locator(".empty")).to_be_visible()
    expect(page.locator(".registercount strong")).to_have_text("0")


def test_the_count_is_announced_politely(page, base_url):
    """Assistive technology hears it without losing the caret (brief 35)."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)

    count = page.locator(".registercount")
    expect(count).to_have_attribute("role", "status")
    expect(count).to_have_attribute("aria-live", "polite")


# -- authorization -----------------------------------------------------------


def test_a_restricted_matter_reaches_neither_the_rows_nor_the_count(page, base_url):
    """The administrator may not see Sandra's restricted file, by either route.

    The count leaks its existence as surely as the title would (brief 2, 16).
    The administrator since docs/adr/0181: every business role reads it.
    """
    sign_in(page, base_url, ADMIN)
    open_register(page, base_url)

    page.locator("#teemad-otsing").press_sequentially(RESTRICTED_WORD, delay=30)
    expect(page.locator(".registercount strong")).to_have_text("0")
    # No rows, and no link to a Matter — the word itself is legitimately on the
    # page twice, in the box that was typed into and in the count echoing it.
    # «Laadi Excel» stays above an empty answer and its addresses start with
    # /teemad/eksport/ — downloads, not Matters, so they are not counted here.
    expect(page.locator(".table--register")).to_have_count(0)
    expect(
        page.locator("#teemad-tulemused a[href*='/teemad/']:not(.exportmenu__option)")
    ).to_have_count(0)


# -- Täpsem otsing -----------------------------------------------------------


def owner_box(page, name: str):
    """One person's box in Täpsem otsing's Vastutaja group (multi-valued since 2026-11-02)."""
    return (
        page.locator("label.checkline", has=page.locator("input[name='vastutaja']"))
        .filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*$"))
        .locator("input")
    )


def open_advanced(page):
    page.locator("summary", has_text="Täpsem otsing").click()
    expect(page.locator("input[name='vastutaja']").first).to_be_visible()


def open_group(page, key: str) -> None:
    """Open one of Täpsem otsing's disclosures (`asutused`, `muud`; UI-07)."""
    group = page.locator(f"#otsing-{key}")
    if not group.evaluate("node => node.open"):
        group.locator("> summary").click()
    expect(group).to_have_js_property("open", True)


def test_the_advanced_panel_opens(page, base_url, screenshots):
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    open_advanced(page)
    screenshots(page, "teemad-tapsem-otsing")


def test_the_owner_filter_narrows_the_register(page, base_url):
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    open_advanced(page)

    owner_box(page, MARTIN.short_name).check()
    page.get_by_role("button", name="Filtreeri").click()

    page.wait_for_url(re.compile(r"vastutaja="))
    assert "Vastutaja" in chip_text(page)
    show_all(page)
    expect(page.locator(".table--register")).to_contain_text(OPEN_TITLE)
    expect(page.locator(".table--register")).not_to_contain_text(ARCHIVE_TITLE)


def test_the_organisation_chooser_narrows_by_typing(page, base_url):
    """A server-backed chooser, because the real catalogue is hundreds long."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    open_advanced(page)
    open_group(page, "asutused")

    chooser = page.locator("#orgchooser-asutus")
    expect(chooser).to_be_visible()

    chooser.locator("input[type='search']").press_sequentially("Näidis", delay=40)
    expect(chooser.locator("select option", has_text=MINISTRY)).to_have_count(1)

    chooser.locator("select[name='asutus']").select_option(label=MINISTRY)
    page.get_by_role("button", name="Filtreeri").click()

    page.wait_for_url(re.compile(r"asutus="))
    assert MINISTRY in chip_text(page)
    show_all(page)
    expect(page.locator(".table--register")).to_contain_text(OPEN_TITLE)


def test_the_received_date_range_narrows_the_register(page, base_url):
    """Both ends inclusive, and the chip reads the way Estonians write dates."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    open_advanced(page)

    page.locator("input[name='saabus_alates']").fill("7.3.2024")
    page.get_by_role("button", name="Filtreeri").click()

    page.wait_for_url(re.compile(r"saabus_alates="))
    assert "7.3.2024" in chip_text(page)


def test_the_register_scope_segments_work(page, base_url):
    """ARCHIVE is a record mode, not merely "old" (brief 11A)."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)

    # Scoped to the register's own strip by its `aria-label`. `.segmented` is
    # no longer unique on this page: the Arvamused section carries one too, and
    # since ADR 0056 a specialist may read the archive, so its source tab is
    # rendered as well. That tab is now «Arhiivikirjad», so the two controls no
    # longer share a name — but the scoping stays. It is what makes this test
    # assert about the register's strip rather than about whichever `.segmented`
    # the DOM happened to put first.
    segments = page.locator('.segmented[aria-label="Kirje seis"]')
    # Avatud | Suletud | Kõik since UI-06; the archive is a Kirje liik.
    expect(segments.locator(".segmented__option")).to_have_count(3)
    expect(segments.get_by_role("link", name=re.compile(r"^Arhiiv\b"))).to_have_count(0)
    segments.get_by_role("link", name=re.compile(r"^Kõik")).click()
    page.wait_for_url(re.compile(r"olek=koik"))
    open_advanced(page)
    open_group(page, "muud")
    page.locator("input[type='checkbox'][name='liik'][value='ARCHIVE']").check()
    page.get_by_role("button", name="Filtreeri").click()
    page.wait_for_url(re.compile(r"liik=ARCHIVE"))
    expect(page.locator(".table--register")).to_contain_text(ARCHIVE_TITLE)
    expect(page.locator(".table--register")).not_to_contain_text(OPEN_TITLE)

    # A tab narrows what is on screen and keeps every other filter, so the
    # Kirje liik chip goes first; then Avatud is the ordinary open register.
    page.locator("#teemad-tulemused .filterchip", has_text="Kirje liik").click()
    page.wait_for_url(lambda url: "liik=" not in url)
    segments.get_by_role("link", name=re.compile(r"^Avatud")).click()
    page.wait_for_url(re.compile(r"olek=avatud"))
    expect(page.locator(".table--register")).to_contain_text(OPEN_TITLE)


def test_a_query_and_a_filter_mean_both(page, base_url):
    """The intersection, never either one (brief 10)."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url)
    open_advanced(page)

    owner_box(page, MARTIN.short_name).check()
    page.get_by_role("button", name="Filtreeri").click()
    page.wait_for_url(re.compile(r"vastutaja="))

    with_owner = result_count(page)
    page.locator("#teemad-otsing").press_sequentially("Tavaline", delay=40)

    expect(page.locator(".registercount")).to_contain_text("Tavaline")
    # Still filtered by owner: the chip is there and the URL still carries it.
    assert "Vastutaja" in chip_text(page)
    page.wait_for_url(re.compile(r"vastutaja="))
    assert result_count(page) <= with_owner


# -- chips -------------------------------------------------------------------


def test_a_query_and_a_filter_each_render_a_chip(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?olek=koik&q=Tavaline&menetlusliik=DOMESTIC")

    labels = chip_text(page)
    assert "Otsing:" in labels
    assert "Menetlusliik" in labels


def test_removing_one_chip_leaves_the_others(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?olek=koik&q=Tavaline&menetlusliik=DOMESTIC")

    page.locator("#teemad-tulemused .filterchip", has_text="Menetlusliik").click()

    page.wait_for_url(re.compile(r"q=Tavaline"))
    assert "menetlusliik=DOMESTIC" not in page.url
    expect(page.locator("#teemad-otsing")).to_have_value("Tavaline")


def test_clear_all_returns_to_the_bare_register(page, base_url):
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?olek=koik&q=Tavaline&menetlusliik=DOMESTIC")

    page.locator("#teemad-tulemused .filterchip--clear").click()

    expect(page.locator("#teemad-tulemused .filterchip")).to_have_count(0)
    expect(page.locator("#teemad-otsing")).to_have_value("")


def _hold_live_answers(page):
    """Hold every live-search answer: the page keeps the previous answer's links."""
    held = []

    def hold(route, request):
        if request.headers.get("hx-request"):
            held.append(route)
        else:
            route.continue_()

    page.route(lambda url: "/teemad/?" in url, hold)
    return held


@pytest.mark.parametrize("tab", ["Suletud", "Kõik"])
def test_a_tab_pressed_before_the_answer_keeps_the_typed_word(page, base_url, tab):
    """QA-02 review A2: the tab carries the word typed, not the last answer's."""
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?q=Arhiiviteema")
    expect(page.locator("#teemad-otsing")).to_have_value("Arhiiviteema")
    _hold_live_answers(page)

    box = page.locator("#teemad-otsing")
    box.fill("")
    box.press_sequentially("Tavaline", delay=20)
    page.locator("#teemad-olekud a", has_text=tab).click()

    page.wait_for_url(re.compile(r"[?&]q=Tavaline(&|$)"))
    expect(page.locator("#teemad-otsing")).to_have_value("Tavaline")


def test_filtreeri_pressed_before_the_answer_keeps_the_typed_word(page, base_url):
    """QA-02 review A2: «Täpsem otsing» submits the word typed, not the last answer's."""
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?q=Arhiiviteema")
    open_advanced(page)
    _hold_live_answers(page)

    box = page.locator("#teemad-otsing")
    box.fill("")
    box.press_sequentially("Tavaline", delay=20)
    page.locator("#tapsem-otsing").get_by_role("button", name="Filtreeri").click()

    page.wait_for_url(re.compile(r"[?&]q=Tavaline(&|$)"))
    expect(page.locator("#teemad-otsing")).to_have_value("Tavaline")

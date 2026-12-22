"""Teemad: tick rows, then act (UI cleanup items 15–16, KO 16.12.2026).

* Ticking a row brings up «N valitud · Laadi Excel · Anna üle… · Tühista valik»
  in place of the count; «Tühista valik» takes it away again.
* The head's box ticks the page; unticking one row leaves it mixed. «Vali kõik
  N» needs a narrowing longer than a page, which the seeded world (twelve
  Teemad) is not, so it is held in `tests/test_register_selection.py`.
* «Laadi Excel» with two rows ticked gives a table of those two rows.
* «Anna üle…» opens «Kellele» in place. Nothing is handed over here: the seeded
  world is shared with the other browser tests, and the hand-over itself is
  `tests/test_bulk_handover.py`.

The markup is `tests/test_register_selection.py`.
"""

from __future__ import annotations

import pytest
from openpyxl import load_workbook
from playwright.sync_api import expect

from e2e.conftest import HEAD, READER, sign_in

pytestmark = pytest.mark.e2e

LIST = "/teemad/?olek=koik&kaupa=12"


def _open(page, base_url, persona=HEAD):
    sign_in(page, base_url, persona)
    page.goto(base_url + LIST)
    expect(page.locator("tr[data-matter-row]").first).to_be_visible()


def _row_boxes(page):
    return page.locator("input[data-regselect-row]")


def _bar(page):
    return page.locator("[data-regselect-bar]")


def test_ticking_brings_up_the_bar_and_tuhista_valik_takes_it_away(page, base_url):
    _open(page, base_url)
    bar = _bar(page)
    expect(bar).to_be_hidden()
    expect(page.locator('summary[aria-label="Laadi Excel"]')).to_be_visible()

    _row_boxes(page).nth(0).check()
    _row_boxes(page).nth(1).check()

    expect(bar).to_be_visible()
    expect(bar.locator("[data-regselect-count]")).to_have_text("2")
    expect(page.locator(".registercount")).to_be_hidden()

    bar.get_by_role("button", name="Tühista valik").click()
    expect(bar).to_be_hidden()
    expect(page.locator("input[data-regselect-row]:checked")).to_have_count(0)
    expect(page.locator(".registercount")).to_be_visible()


def test_the_head_box_ticks_the_page_and_one_untick_leaves_it_mixed(page, base_url):
    _open(page, base_url)
    rows = _row_boxes(page).count()

    page.locator("input[data-regselect-page]").check()
    bar = _bar(page)
    expect(bar.locator("[data-regselect-count]")).to_have_text(str(rows))
    expect(page.locator("input[data-regselect-row]:checked")).to_have_count(rows)

    _row_boxes(page).nth(0).uncheck()
    expect(bar.locator("[data-regselect-count]")).to_have_text(str(rows - 1))
    expect(page.locator("input[data-regselect-page]")).to_have_js_property("indeterminate", True)

    # A mixed box ticks the rest of the page, as a browser's own does.
    page.locator("input[data-regselect-page]").check()
    expect(bar.locator("[data-regselect-count]")).to_have_text(str(rows))
    page.locator("input[data-regselect-page]").uncheck()
    expect(bar).to_be_hidden()


def test_laadi_excel_gives_the_ticked_rows(page, base_url, tmp_path):
    _open(page, base_url)
    rows = page.locator("tr[data-matter-row]")
    # Three rows with three different titles. A shard that ran
    # `test_qa_audit_back_resubmit` first holds two Teemad deliberately named
    # alike, and an untouched row sharing a ticked row's title would be in
    # the workbook for the ticked one's sake.
    shown = min(rows.count(), 8)
    every = [rows.nth(n).locator(".table__titlelink").inner_text().strip() for n in range(shown)]
    picked = []
    for n, title in enumerate(every):
        if title not in (every[m] for m in picked) and every.count(title) == 1:
            picked.append(n)
        if len(picked) == 3:
            break
    assert len(picked) == 3, every
    first, middle, last = picked
    titles = [every[first], every[last]]
    untouched = every[middle]
    _row_boxes(page).nth(first).check()
    _row_boxes(page).nth(last).check()

    with page.expect_download() as download:
        _bar(page).get_by_role("button", name="Laadi Excel").click()
    target = tmp_path / "valitud.xlsx"
    download.value.save_as(target)

    cells = {
        str(value).strip()
        for sheet in load_workbook(target, read_only=True).worksheets
        for row in sheet.iter_rows(values_only=True)
        for value in row
        if value is not None
    }
    for title in titles:
        assert title in cells
    assert untouched not in cells


def test_anna_ule_opens_kellele_in_place(page, base_url):
    _open(page, base_url)
    _row_boxes(page).nth(0).check()
    bar = _bar(page)

    bar.get_by_role("button", name="Anna üle…").click()
    kellele = page.locator("#regselect-kellele")
    expect(kellele).to_be_visible()
    expect(kellele.get_by_label("Kellele")).to_be_focused()
    expect(kellele.get_by_role("button", name="Anna üle 1 teema")).to_be_visible()

    kellele.get_by_role("button", name="Tühista").click()
    expect(kellele).to_be_hidden()
    expect(bar).to_be_visible()


def test_a_reader_gets_the_download_but_no_hand_over(page, base_url):
    _open(page, base_url, READER)
    _row_boxes(page).nth(0).check()
    bar = _bar(page)
    expect(bar.get_by_role("button", name="Laadi Excel")).to_be_visible()
    expect(bar.get_by_role("button", name="Anna üle…")).to_have_count(0)


def test_ticks_survive_sorting_and_go_with_a_new_filter(page, base_url):
    """KO 22.12.2026: a sort kept nothing ticked, so a selection had to be made again."""
    _open(page, base_url)
    box = _row_boxes(page).nth(0)
    ticked = box.get_attribute("value")
    box.check()

    page.goto(base_url + LIST + "&jarjestus=title", referer=base_url + "/teemad/")
    expect(_bar(page).locator("[data-regselect-count]")).to_have_text("1")

    # A shorter page that may not hold the row: the tick still goes with the form.
    page.goto(base_url + LIST + "&jarjestus=-title", referer=base_url + "/teemad/")
    expect(_bar(page).locator("[data-regselect-count]")).to_have_text("1")
    assert page.locator("#regselect").evaluate("form => new FormData(form).getAll('teemad')") == [
        ticked
    ]

    page.goto(base_url + "/teemad/?olek=avatud", referer=base_url + "/teemad/")
    expect(_bar(page)).to_be_hidden()

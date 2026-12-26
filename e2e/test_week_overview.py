"""The week records pages in a real browser (r97), and the restored pages (r100).

r100 (owner's decision of 2026-11-29) removed «Selle nädala ülevaade» from Minu asjad
and Osakond and keeps it dormant; the records pages behind its figures still answer
on their own. What the Python suite cannot show: a records page survives Back /
Forward / refresh; removing a preset leaves saved state alone; a chart column of
Minu statistika is a real, keyboard-operable link; the department's records are the
head's (403 for anybody else); a genuinely restricted Teema — the seeded
«Konfidentsiaalne …», owned by Sandra — never reaches Martin through any of it; and
neither restored page shows the band, at desktop or phone width.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from e2e.conftest import HEAD, MARTIN, SANDRA, create_matter, sign_in
from e2e.titles import unique_title

RESTRICTED = "Konfidentsiaalne"
PRESETS = (
    "tehtud",
    "ule-vaadatud",
    "edasi-lukatud",
    "tahtaega-muudetud",
    "asendatud",
    "tuhistatud",
    "tegemata",
    "saadetud-arvamused",
    "uued-teemad",
    "taitmata-nouded",
    "tahtaja-ulatanud",
    "kuupaev-saabunud",
    "eesolevad-joustumised",
    "ligikaudsed-joustumised",
)


def test_a_records_page_keeps_its_rows_through_back_forward_and_refresh(
    page: Page, base_url: str
) -> None:
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/minu-asjad/nadal/?naitaja=tegemata")
    expect(page.get_by_role("heading", level=1)).to_have_text(re.compile("^Tegemata"))
    rows = page.locator("table.wk__table tbody tr")
    counted = rows.count()

    page.goto(f"{base_url}/minu-asjad/")
    page.go_back()
    expect(page).to_have_url(re.compile(r"naitaja=tegemata"))
    expect(rows).to_have_count(counted)
    page.go_forward()
    expect(page).to_have_url(re.compile(r"/minu-asjad/$"))
    page.go_back()
    page.reload()
    expect(rows).to_have_count(counted)


def test_removing_a_preset_returns_to_the_page_and_leaves_saved_state_alone(
    page: Page, base_url: str
) -> None:
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?olek=avatud")
    before_url = page.url
    before_state = page.evaluate(
        "JSON.stringify([localStorage, document.cookie.split(';').length])"
    )
    page.goto(f"{base_url}/minu-asjad/nadal/?naitaja=tehtud")
    page.get_by_role("link", name="Eemalda eelseadistus").click()
    expect(page).to_have_url(re.compile(r"/minu-asjad/$"))
    page.reload()
    expect(page).to_have_url(re.compile(r"/minu-asjad/$"))  # nothing came back
    page.goto(f"{base_url}/teemad/?olek=avatud")
    assert page.url == before_url
    assert page.evaluate("JSON.stringify([localStorage, document.cookie.split(';').length])") == (
        before_state
    )


def test_the_department_records_are_the_heads_and_nobody_elses(page: Page, base_url: str) -> None:
    sign_in(page, base_url, HEAD)
    page.goto(f"{base_url}/minu-asjad/nadal/?naitaja=tehtud&ulatus=osakond")
    expect(page.get_by_role("heading", level=1)).to_have_text(re.compile("osakond"))

    sign_in(page, base_url, MARTIN)
    response = page.goto(f"{base_url}/minu-asjad/nadal/?naitaja=tehtud&ulatus=osakond")
    assert response is not None and response.status == 403


def test_a_restricted_teema_never_reaches_martin_through_the_overview(
    page: Page, base_url: str
) -> None:
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    expect(page.get_by_text(RESTRICTED).first).to_be_visible()  # the fixture is real

    sign_in(page, base_url, MARTIN)
    for path in ("/minu-asjad/", *(f"/minu-asjad/nadal/?naitaja={kind}" for kind in PRESETS)):
        page.goto(f"{base_url}{path}&alates=2011-01-01" if "?" in path else f"{base_url}{path}")
        assert RESTRICTED not in page.content(), path


def test_a_chart_column_opens_its_days_and_clearing_keeps_the_period(
    page: Page, base_url: str
) -> None:
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, unique_title("Valitud tulp"), owner=MARTIN)
    page.goto(f"{base_url}/minu-asjad/statistika/arvud/?naitaja=uued")
    column = page.locator("a.mystats__colbtn").first
    expect(column).to_be_visible()
    # A link to assistive technology too, inside a list that still has its items
    # (r99 QA: `role="listitem"` on the <a> itself erased its link role).
    columns = page.locator(".mystats__cols")
    expect(columns.get_by_role("link")).to_have_count(page.locator("a.mystats__colbtn").count())
    expect(columns.get_by_role("listitem")).to_have_count(
        page.locator(".mystats__cols .statcol").count()
    )
    column.focus()
    page.keyboard.press("Enter")  # a real link: the keyboard opens it
    expect(page).to_have_url(re.compile(r"valik=\d{4}-\d{2}-\d{2}"))
    expect(page.locator("a.mystats__colbtn.is-selected")).to_have_count(1)
    page.get_by_role("link", name="Eemalda valik").click()
    expect(page).not_to_have_url(re.compile("valik="))
    assert "periood=" in page.url and "naitaja=uued" in page.url


@pytest.mark.parametrize("width", [1440, 390])
def test_the_restored_pages_show_no_week_overview(page: Page, base_url: str, width: int) -> None:
    """r100: Minu asjad and Osakond are the pre-r97 pages again, at any width."""
    page.set_viewport_size({"width": width, "height": 900})
    for who, path in ((MARTIN, "/minu-asjad/"), (HEAD, "/osakond/")):
        sign_in(page, base_url, who)
        page.goto(f"{base_url}{path}")
        expect(page.locator(".seis").first).to_be_visible()
        expect(page.get_by_label("Nädala ülevaade", exact=True)).to_have_count(0)
        expect(page.locator(".wo, table.wo__table")).to_have_count(0)
        expect(page.get_by_text(re.compile("Järgmised 7 päeva:"))).to_have_count(0)
        widths = page.evaluate(
            "() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]"
        )
        assert widths[0] <= widths[1] + 1, (path, widths)
    page.set_viewport_size({"width": 1440, "height": 900})

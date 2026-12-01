"""R7-01 in a real browser: a Teema whose entries were corrected can be deleted.

The scenario the owner asked for (r107): file several entries and deadlines,
correct some of them repeatedly, remove one, close and reopen the Teema, then
delete it permanently through «Kustuta teema» — and look for any trace of its
operational content in the register, the search, the Teema's own address and
the Minu asjad / activity surfaces.

Its own Matter, never a seeded one (`e2e/conftest.py`: the seeded world is
shared and never reset).
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from e2e.conftest import (
    HEAD,
    MARTIN,
    close_through_stage,
    create_matter,
    finish_current_action,
    open_kaik_row,
    set_next_step,
    sign_in,
)

pytestmark = pytest.mark.e2e


def _deadline(days: int) -> str:
    when = date.today() + timedelta(days=days)
    return f"{when.day}.{when.month}.{when.year}"


def _edit_row(page, row_text: str, new_text: str) -> None:
    page.reload()
    page.wait_for_load_state("networkidle")
    row = page.locator(".uxtl__entry", has_text=row_text).first
    row.wait_for(state="attached")
    open_kaik_row(row)
    row.locator(".uxtl__icon--edit").click()
    box = page.locator(".uxtl__editform textarea")
    box.wait_for()
    box.fill(f"<p>{new_text}</p>")
    with page.expect_response(
        lambda r: "/muuda/" in r.url and r.request.method == "POST"
    ) as answer:
        page.locator(".uxtl__editform button[type=submit]").click()
    assert answer.value.status == 200
    page.wait_for_load_state("networkidle")


def test_a_teema_with_corrected_and_removed_entries_deletes_and_leaves_nothing_visible(
    page, base_url
):
    token = uuid.uuid4().hex[:8]
    title = f"R107 kustutatav {token}"
    marker = f"r107{token}"

    sign_in(page, base_url, MARTIN)
    detail = create_matter(page, base_url, title)

    # Several entries, each with its own step and deadline.
    for n in range(1, 4):
        set_next_step(page, f"Samm {n} {marker}", _deadline(5 + n))
        finish_current_action(page, f"Märge {n} {marker}")
    set_next_step(page, f"Lahtine samm {marker}", _deadline(30))
    page.reload()
    page.wait_for_load_state("networkidle")
    expect(page.locator(".uxtl__entry")).to_have_count(3)

    # Edit several entries, one of them repeatedly.
    _edit_row(page, f"Märge 1 {marker}", f"Märge 1 parandatud {marker}")
    _edit_row(page, f"Märge 1 parandatud {marker}", f"Märge 1 uuesti parandatud {marker}")
    _edit_row(page, f"Märge 1 uuesti parandatud {marker}", f"Märge 1 kolmas {marker}")
    _edit_row(page, f"Märge 2 {marker}", f"Märge 2 parandatud {marker}")

    # Remove one entry through the product's own «Kustuta» on the row.
    row = page.locator(".uxtl__entry", has_text=f"Märge 3 {marker}").first
    open_kaik_row(row)
    row.locator(".uxtl__icon--remove").click()
    row.get_by_role("button", name="Eemalda", exact=True).click()
    page.wait_for_load_state("networkidle")
    expect(page.locator(".uxtl__entry")).to_have_count(2)

    # Close and reopen.
    close_through_stage(page)
    chooser = page.get_by_label("Uus hetkeseis")
    chooser.select_option(label="Idee")
    page.get_by_role("button", name="Ava uuesti", exact=True).click()
    page.wait_for_load_state("networkidle")
    expect(page.locator(".banner--closed")).to_have_count(0)

    # The head deletes it permanently through the ordinary route.
    sign_in(page, base_url, HEAD)
    page.goto(f"{detail}muuda/")
    page.wait_for_load_state("networkidle")
    page.get_by_role("link", name="Kustuta teema").click()
    page.wait_for_load_state("networkidle")
    dialog = page.get_by_role("alertdialog")
    expect(dialog).not_to_contain_text("ei saa kustutada")
    expect(dialog.get_by_role("button", name="Kustuta jäädavalt")).to_be_visible()
    expect(dialog).to_contain_text("Parandatud sissekannete varasem sõnastus")
    dialog.get_by_role("button", name="Kustuta jäädavalt").click()
    page.wait_for_url(re.compile(r"/teemad/$"))
    expect(page.locator(".messages")).to_contain_text("Teema kustutati.")

    # Nothing operational is visible anywhere.
    page.goto(detail)
    expect(page.locator("body")).to_contain_text("404")
    for path in (
        f"/teemad/?olek=koik&otsing={marker}",
        f"/teemad/?olek=koik&otsing={token}",
        f"/otsing/?q={marker}",
        "/minu-asjad/",
        "/",
    ):
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        body = page.locator("body").inner_text()
        if path.startswith("/otsing/"):
            # The page echoes the query back; what matters is that nothing answers it.
            assert "Vasteid ei leitud" in body, "search still finds the deleted Teema"
            continue
        assert marker not in body, f"{path} still shows deleted content"
        assert title not in body, f"{path} still shows the deleted Teema"
    page.goto(f"{detail}muudatused/")
    expect(page.locator("body")).to_contain_text("404")

"""Imported historical files read on the day they were added to OneNote, at any width.

The seeded Teema carries two files an import brought (`seed_e2e_data`): a
signed container whose source records when it was added to OneNote
(10.6.2019, `HISTORICAL_ADDED_AT`), and a text file whose source records no
time. They draw two honest rows, each named by its file (2026-11-05: the rows
said «Dokument lisatud OneNote'i» and «OneNote'i dokument — lisamise kuupäev
teadmata», which is what the importer did) — «<file> · 10.06.2019» and
«<file> · kuupäev teadmata» — and never a «lisas dokumendi» row dated the
import (docs/adr/0092 §6, amendment of 2026-10-20).
The dated row stands in the period of its own day (owner, 26.12.2026), which on
this Teema is the closed «Varasem tegevus»; the undated one stays with the import.
Opening each row reaches its file.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from app.core.management.commands.seed_e2e_data import (
    HISTORICAL_FILENAME,
    HISTORICAL_INLINE_FILENAME,
    OPEN_TITLE,
)
from e2e.conftest import KAIK_ROW, MARTIN, open_disclosure, sign_in

pytestmark = pytest.mark.e2e

DATED = HISTORICAL_FILENAME
UNDATED = HISTORICAL_INLINE_FILENAME


@pytest.mark.parametrize("width", [375, 1440])
def test_each_file_reads_on_its_onenote_day_and_opens_onto_it(page, base_url, width):
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/?olek=koik")
    page.get_by_role("link", name=re.compile(re.escape(OPEN_TITLE))).first.click()

    rows = page.locator(KAIK_ROW)
    expect(rows.filter(has_text="lisas dokumendi")).to_have_count(0)

    dated = rows.filter(has_text=DATED)
    expect(dated).to_have_count(1)
    expect(dated).to_contain_text("10.06.2019")
    earlier = page.locator("#ajalugu-loend details.kaikstage--unplaced")
    expect(earlier).to_contain_text("Varasem tegevus")
    open_disclosure(earlier)
    expect(earlier.locator("article.uxtl__item")).to_have_count(1)
    # A historical row is a native disclosure (`<details>`): its summary opens it.
    dated.locator("summary").first.click()
    # The «N fail · OneNote: …» source line left the row on 2026-12-16 (owner:
    # no duplicate links on historical rows); the file itself is the link.
    expect(dated.get_by_text(re.compile(r"1 fail · OneNote: "))).to_have_count(0)
    expect(
        dated.get_by_role("link", name=re.compile(re.escape(HISTORICAL_FILENAME))).first
    ).to_be_visible()

    undated = rows.filter(has_text=UNDATED)
    expect(undated).to_have_count(1)
    expect(undated).to_contain_text("kuupäev teadmata")
    undated.locator("summary").first.click()
    expect(
        undated.get_by_role("link", name=re.compile(re.escape(HISTORICAL_INLINE_FILENAME))).first
    ).to_be_visible()

    # Nothing pushes the page sideways on a phone.
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )

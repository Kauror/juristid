"""Statistika, in a browser.

Everything about what a number *means* is proved against the database in
`tests/test_reporting_*`. What only a browser shows is whether the workspace
works for a person: whether the filter survives a Back button, whether clicking
a bar reaches the records behind it, whether a chart is readable without seeing
it, and whether changing persona changes what the page is allowed to say.

Deliberately few, like the rest of the browser suite. These exist for the
failures that live between layers, and visual assertions cost more than they
catch (docs/adr/0010).
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from app.core.management.commands.seed_e2e_data import (
    OPEN_TITLE,
    OVERDUE_TITLE,
    RESTRICTED_TITLE,
)
from e2e.conftest import ADMIN, MARTIN, READER, SANDRA, go_to, sign_in, sign_out

pytestmark = pytest.mark.e2e


def open_statistics(page, base_url: str, tab: str = "seis/", period: str = "koik") -> None:
    """A catalogue tab of Statistika; by default «Seis», the counts page that was
    the first page until 2026-11-16 (docs/adr/0214 moved it to `/statistika/seis/`)."""
    page.goto(f"{base_url}/statistika/{tab}?periood={period}")
    page.wait_for_load_state("networkidle")


def headline(page) -> int:
    """The first metric card's number, as an integer."""
    return int(page.locator(".metric__value").first.inner_text().strip())


def test_statistika_is_a_destination_of_its_own(page, base_url, screenshots):
    """Not another tab on Ülevaade.

    Ülevaade answers "what needs attention now" and is a work surface; this
    answers "what does the corpus say" and is a reading surface. Overloading one
    page with both makes neither readable (Stage-2E brief 6).
    """
    sign_in(page, base_url, MARTIN)
    go_to(page, "Statistika")
    page.wait_for_url(f"{base_url}/statistika/")

    expect(page.get_by_role("heading", name="Statistika")).to_be_visible()
    # Scoped to the tab strip. `Teemad` is also a main-navigation item, and an
    # unscoped lookup matches both — which is Playwright telling us the two
    # surfaces really are distinct, exactly as intended.
    tabs = page.get_by_label("Statistika vaated")
    for tab in ("Ülevaade", "Seis", "Teemad", "Tegevus"):
        expect(tabs.get_by_role("link", name=tab, exact=True)).to_be_visible()
    # The data pages live under Haldus (owner, 2026-11-17).
    expect(tabs.get_by_role("link", name="Andmekvaliteet", exact=True)).to_have_count(0)

    screenshots(page, "statistika-ulevaade")


@pytest.mark.parametrize(
    ("tab", "heading_text"),
    [
        ("teemad/", "Jaotused"),
        ("tegevus/", "Näitajad"),
        ("ajalooline/", "Maht"),
        ("andmekvaliteet/", "Järjekorrad"),
    ],
)
def test_every_tab_renders(page, base_url, screenshots, tab, heading_text):
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, tab)
    expect(page.get_by_role("heading", name=heading_text, exact=True).first).to_be_visible()
    screenshots(page, f"statistika-{tab.strip('/')}")


def test_the_period_filter_changes_the_page_and_survives_the_back_button(page, base_url):
    """Filter state lives in the URL, so Back is a real undo.

    A saved-view framework is what a product invents when it cannot do this.
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")
    everything = headline(page)

    page.get_by_role("link", name="Käesolev aasta").click()
    page.wait_for_load_state("networkidle")
    assert "periood=kaesolev" in page.url

    page.go_back()
    page.wait_for_load_state("networkidle")
    assert "periood=koik" in page.url
    assert headline(page) == everything


def test_a_chart_segment_opens_the_records_behind_it(page, base_url, screenshots):
    """The promise every number on this workspace makes."""
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")

    # Blocks open as tables (KO 17.12.2026); the bars are one button away.
    block = page.locator("section.statview").filter(has=page.locator("a.barchart__row")).first
    block.get_by_role("button", name="Tulbad").click()
    bar = block.locator("a.barchart__row").first
    expected = bar.locator(".barchart__value").inner_text().strip()
    bar.click()
    page.wait_for_load_state("networkidle")

    expect(page.get_by_role("heading", name="Teemad")).to_be_visible()
    expect(page.locator(".topband__context")).to_contain_text(f"{expected} teemat")
    screenshots(page, "statistika-drillthrough")


def test_an_overdue_count_reaches_the_matter_that_is_late(page, base_url):
    """Only a DO with a deadline is late, and the link proves which one."""
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "tegevus/")

    card = page.locator(".metric").filter(has_text="Tähtaeg möödas").first
    card.locator("a.metric__value").click()
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("link", name=OVERDUE_TITLE)).to_be_visible()


def _bar_value(page, label: str) -> int:
    """One bar of the extraction-state chart, by the word on its label."""
    row = (
        page.locator("section[aria-labelledby='eraldamine-jaotus-heading'] .barchart__row")
        .filter(has_text=label)
        .first
    )
    return int(row.locator(".barchart__value").inner_text().strip())


def test_a_signed_container_is_never_shown_as_a_failure(page, base_url, screenshots):
    """ASiC-E is valid historical material that nothing will ever open.

    `Ei kohaldu` is the successful state for it, and the page has to keep that
    apart from a parse failure — otherwise an operator goes looking for a defect
    that is a deliberate decision (Stage-2E brief 31).

    **Asserted about the containers, not about the world.** This used to require
    the failure queue to be *empty*, which is a claim about every document any
    test in the shard had uploaded rather than about ASiC-E. Roughly a dozen
    browser files attach a stub such as `b"%PDF-1.4 arvamus"`, which no parser
    opens and which the extraction worker therefore records as a genuine
    failure — so this scenario passed only while the partition happened to keep
    it away from all of them, and went red the first time a file was added
    anywhere in `e2e/` and the shards were recomputed (`ci_sharding.py`,
    docs/adr/0094). A guard that depends on who it shares a runner with is not
    reporting on the thing it names.

    What it reports on now is the relation the brief is actually about: every
    signed container is counted under `Ei kohaldu`, so the bucket is at least as
    large as the number of them the historical page reports. A container
    misfiled as a failure would take the bucket below that count and be caught
    here, whatever else in the world failed for its own reasons.
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "andmekvaliteet/")

    states = page.locator("section[aria-labelledby='eraldamine-jaotus-heading']")
    expect(states).to_contain_text("Ei kohaldu")
    not_applicable = _bar_value(page, "Ei kohaldu")

    open_statistics(page, base_url, "ajalooline/")
    signed = page.locator(".metric").filter(has_text="Digiallkirjastatud materjale").first
    expect(signed).to_be_visible()
    # The card carries a count *and* says what the count is not. Asserting the
    # sentence rather than the absence of a word: the note names extraction
    # failure precisely in order to rule it out, so forbidding the word would
    # forbid the explanation.
    expect(signed).to_contain_text("ei kuulu kunagi eraldamise ebaõnnestumiste hulka")
    signed_count = int(signed.locator(".metric__value").inner_text().strip())
    assert signed_count >= 1
    assert not_applicable >= signed_count, (
        f"the extraction chart counts {not_applicable} under «Ei kohaldu» while the "
        f"historical page reports {signed_count} signed containers — at least one of "
        f"them is being counted somewhere else, and the only somewhere else is a failure"
    )
    screenshots(page, "statistika-allkirjastatud")


def test_the_reconciliation_queue_is_counted_for_nobody_who_reads_nothing(page, base_url):
    """The administrator reads no business content without a grant (ADR 0181).

    So Andmekvaliteet counts no reconciliation candidate for them and offers no
    row to follow, and the queue itself refuses them.
    """
    sign_in(page, base_url, ADMIN)
    open_statistics(page, base_url, "andmekvaliteet/")
    expect(page.locator(".queuerow").filter(has_text="Ajaloo sidumise vastuolud")).to_have_count(0)

    response = page.goto(f"{base_url}/haldus/ajaloo-ulevaatus/")
    assert response is not None and response.status == 403


def test_the_reconciliation_count_links_to_the_review_queue(page, base_url, admin_with_break_glass):
    """An administrator's surface, reached from the number that describes it.

    With the break-glass grant the queue's rows need (docs/adr/0181).
    """
    sign_in(page, base_url, admin_with_break_glass)
    open_statistics(page, base_url, "andmekvaliteet/")

    # The conflict candidate, because it is the one no other browser test
    # decides. This suite shares a single seeded database.
    row = page.locator(".queuerow").filter(has_text="Ajaloo sidumise vastuolud").first
    row.get_by_role("link").first.click()
    page.wait_for_load_state("networkidle")
    assert "/haldus/ajaloo-ulevaatus/" in page.url


def test_the_headline_agrees_with_the_register_for_each_persona(page, base_url):
    """Two views, one population, per reader.

    The Statistika card and the Teemad register compute their totals through
    entirely different code. If either forgot to scope, they would disagree —
    and every authorized internal user must see the same department, a READER
    as much as Sandra, while the technical administrator sees none of it
    (docs/adr/0181).

    Deliberately *not* an assertion on absolute numbers: this suite shares one
    seeded database with tests that create Matters. The exact arithmetic of
    "exactly one more" is proved against a controlled world in
    `tests/test_reporting_authorization.py`; what a browser adds is that the two
    surfaces agree and that the title never leaks.

    Like for like: Statistika publishes real data only, while the register shows
    TEST Teemad and narrows to real ones with «Andmed: Päris» (docs/adr/0024).
    Browser tests plant TEST Teemad through the product's services
    (e2e/test_a1_activity_and_history.py makes 30), so against the unnarrowed
    register this compared two populations and failed whenever such a file ran
    earlier in the same shard (FULL run 46403917979: 17 against 49).
    """
    totals = {}
    for persona in (READER, SANDRA, ADMIN):
        sign_in(page, base_url, persona)
        open_statistics(page, base_url, "teemad/")
        totals[persona.upn] = headline(page)
        if persona is ADMIN:
            assert RESTRICTED_TITLE not in page.content()

        page.goto(f"{base_url}/teemad/?olek=koik&andmed=paris")
        page.wait_for_load_state("networkidle")
        register = page.locator(".topband__context").inner_text()
        assert register.startswith(f"{totals[persona.upn]} "), (
            f"{persona.upn}: Statistika says {totals[persona.upn]}, register says {register}"
        )
        sign_out(page, base_url)

    assert totals[SANDRA.upn] == totals[READER.upn]
    assert totals[ADMIN.upn] == 0 < totals[SANDRA.upn]


def test_a_csv_export_respects_the_filter_that_was_on_screen(page, base_url):
    # A reader's export is every authorized user's export since docs/adr/0181;
    # what is asserted is that the period on screen is the period exported.
    sign_in(page, base_url, READER)
    open_statistics(page, base_url, "teemad/", period="kaesolev")

    with page.expect_download() as download:
        page.get_by_role("link", name="Laadi CSV").click()
    saved = download.value
    assert saved.suggested_filename == "teemad.csv"

    body = saved.path().read_bytes().decode("utf-8-sig")
    assert OPEN_TITLE in body


def test_a_definition_is_available_beside_every_number(page, base_url, screenshots):
    """The ⓘ after a card's title opens the reviewed definition in a popover.

    It replaced the «Kuidas arvutatakse?» fold under every card (owner,
    2026-12-16). On `Teemad` rather than on the overview, whose cards are
    tables.
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")

    info = page.locator("details.statinfo").first
    trigger = info.locator(":scope > summary")
    expect(trigger).to_have_attribute("title", "Kuidas arvutatakse?")
    trigger.click()
    panel = info.locator(".statinfo__body")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("Mida loetakse")
    expect(panel).to_contain_text("Mis kuupäeva järgi")
    screenshots(page, "statistika-definitsioon")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()


def test_a_bar_is_as_long_as_its_number(page, base_url):
    """The defect a screenshot found and no count-based test could.

    Django localizes numbers rendered through a template, so `width:25,0%`
    reached the browser, which dropped the declaration — and every bar filled
    its track while the number printed beside it stayed correct. Four bars
    reading 1, 0, 0 and 0 were all the same length.

    So this measures pixels: the largest bar is wider than a zero one.
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "ajalooline/")

    chart = page.locator("section.chart").filter(has_text="Materjalide ülekandmise seis").first
    chart.get_by_role("button", name="Tulbad").click()
    rows = chart.locator(".barchart__row")
    widths = []
    for index in range(rows.count()):
        row = rows.nth(index)
        value = int(row.locator(".barchart__value").inner_text().strip())
        box = row.locator(".barchart__fill").bounding_box()
        widths.append((value, box["width"] if box else 0.0))

    assert widths, "the materialisation chart drew no bars"
    largest = max(widths, key=lambda pair: pair[0])
    for value, width in widths:
        if value == 0:
            assert width < largest[1], f"a bar of 0 is as wide as one of {largest[0]}"


def test_a_chart_can_be_read_as_a_table(page, base_url):
    """Nobody has to estimate a value from the length of a bar."""
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")

    # A *composition* chart: the trend's fallback table is period and count,
    # with no share column, and it is the first one on the page.
    # Every block opens as its table since KO 17.12.2026.
    chart = page.locator("section.chart").filter(has_text="Teemad hetkeseisu järgi").first

    table = chart.locator("table.data-table")
    expect(table).to_be_visible()
    expect(table.locator("th", has_text="Osakaal")).to_be_visible()


def test_the_charts_carry_a_name_and_a_description_for_a_screen_reader(page, base_url):
    """On a tab that still has charts.

    The overview has none since the v2 rebuild — it is tables and counts — and
    the sub-tabs it deliberately did not redesign still draw them
    (02-EKRAANID §E).
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")

    page.locator("section.statview").filter(has=page.locator("svg.trend")).first.get_by_role(
        "button", name="Joon"
    ).click()
    trend = page.locator("svg.trend:visible").first
    # A11Y-12 (r103 PK-05, #766): the trend holds focusable point links, and the
    # children of `role="img"` are presentational, so the SVG is a named and
    # described `group`. The name and the description must still resolve to text.
    expect(trend).to_have_attribute("role", "group")
    labelled_by = trend.get_attribute("aria-labelledby")
    described_by = trend.get_attribute("aria-describedby")
    assert labelled_by and described_by
    for reference in (*labelled_by.split(), *described_by.split()):
        assert (page.locator(f"[id='{reference}']").text_content() or "").strip(), reference
    expect(trend).to_have_accessible_name(re.compile(r"\S"))
    expect(trend).to_have_accessible_description(re.compile(r"\S"))
    # The defect itself: no Tab stop inside anything the tree treats as an image.
    expect(page.locator("[role='img'] a[href], [role='img'] [tabindex]")).to_have_count(0)

    for section in page.locator("section.chart").all()[:3]:
        assert section.get_attribute("aria-labelledby")


def test_the_workspace_is_operable_from_the_keyboard(page, base_url):
    """Focus the first bar and open it with Enter."""
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")

    block = page.locator("section.statview").filter(has=page.locator("a.barchart__row")).first
    switch = block.get_by_role("button", name="Tulbad")
    switch.focus()
    switch.press("Enter")
    expect(switch).to_have_attribute("aria-pressed", "true")
    first_bar = block.locator("a.barchart__row").first
    first_bar.focus()
    expect(first_bar).to_be_focused()
    first_bar.press("Enter")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("heading", name="Teemad")).to_be_visible()


def test_a_submission_number_reaches_the_submission_list(page, base_url):
    """«Saadetud arvamusi» opens the list of every opinion it counted, from the
    one reader (docs/adr/0214 §6): the seeded opinion's Teema is in it."""
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "tegevus/")

    card = page.locator(".metric").filter(has_text="Saadetud arvamusi").first
    card.locator("a.metric__value").click()
    page.wait_for_load_state("networkidle")

    expect(page.get_by_role("heading", name="Välja saadetud arvamused")).to_be_visible()
    expect(page.get_by_text(OPEN_TITLE).first).to_be_visible()


# ---------------------------------------------------------------------------
# Statistics 2.0
#
# Four things only a browser proves about this pass: that the landing page's
# five groups are actually there and in order, that a wide matrix scrolls
# instead of pushing the page sideways, that the comparison card reads as text
# rather than as a colour, and that a register-only lawyer's name survives all
# the way to the screen.
# ---------------------------------------------------------------------------


def test_the_landing_page_answers_its_questions_in_order(page, base_url, screenshots):
    """A strip, three tables, and a column of counts beside them.

    The v2 design took the charts off this page: every number that was a bar is
    a row now, and every row still opens the records it counted. Order still
    matters — how many are there, then by month, then by subject, then by kind
    (02-EKRAANID §E).
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url)

    expect(page.locator(".seis .seis__figure").first).to_be_visible()
    assert page.locator("svg.trend").count() == 0
    assert page.locator(".barchart").count() == 0

    headings = page.locator(".ovbody__main h2.ovsection__title")
    rendered = [headings.nth(i).inner_text().strip().lower() for i in range(headings.count())]
    assert rendered == [
        "eelnõude töölaual loodud uued teemad kuude kaupa",
        "teemad valdkondade järgi",
        "teemad menetlusliigi järgi",
    ]

    # A figure either opens the rows it counted or offers nothing at all. It
    # never offers an empty destination: `[href]` matches href="" too, so the
    # equality this test used to assert was satisfied by the very defect it was
    # written to catch — /statistika/ was serving `<a href="">` for «teemat kõik
    # aastad», which is measured on the arrival date and so cannot open the
    # register's reporting-year list (app/reporting/selectors/activity.py,
    # `new_native_full_matters`). Asserted on the value now, not on the
    # attribute's presence.
    links = page.locator(".seis .seis__figure[href]")
    assert links.count() >= 1
    for index in range(links.count()):
        assert links.nth(index).get_attribute("href"), (
            "a figure links to nowhere; a linkless figure is a <span>"
        )
    assert page.locator('.seis .seis__figure[href=""]').count() == 0
    screenshots(page, "statistika-ulevaade-2")


def test_the_two_long_trends_start_in_different_years(page, base_url):
    """The register begins in 2011 and the archive in 2020.

    A reader must be able to see that the archive chart simply has no earlier
    bars, rather than a run of zeros implying Koda sent nothing before 2020.
    """
    sign_in(page, base_url, MARTIN)
    # On `Tegevus`: the overview has no charts since the v2 rebuild, and this is
    # where the archive trend is drawn (02-EKRAANID §E).
    open_statistics(page, base_url, "tegevus/")

    archive = page.locator("section.chart").filter(has_text="Arvamuste arhiiv aastate kaupa")
    expect(archive).to_be_visible()
    years = archive.locator("table.data-table tbody th").all_inner_texts()
    assert years, "the archive trend drew no years"
    assert all(int(year.strip()) >= 2020 for year in years)
    assert "2011" not in years


# The two comparison-card browser tests that stood here are gone with the cards.
#
# `Muutus eelmise aastaga` was a section of the Statistika overview, and the v2
# design replaced that page with a strip, three tables and a column of counts —
# no charts, no comparison cards (02-EKRAANID §E). The two metric definitions
# behind them are untouched in the catalogue and are still computed and asserted
# where the rules actually live: both sides cut at the same date, and a previous
# period of zero yielding no percentage rather than an infinity
# (tests/test_reporting_archive_trends.py).
#
# The surface itself is an open item, not a silent deletion
# (app/core/development_status.py, DS-21).


def test_the_responsibility_matrix_is_a_real_table_that_scrolls(page, base_url, screenshots):
    """Semantic table, headed rows and columns, inside its own scroll container.

    The failure a browser catches: a wide grid that widens the page instead of
    scrolling, which makes every other section unreadable on a laptop.
    """
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "teemad/")

    section = page.locator("section.chart").filter(has_text="Teemad aastate ja vastutaja kaupa")
    expect(section).to_be_visible()
    table = section.locator("table.matrix")
    expect(table).to_be_visible()
    expect(table.locator("thead th[scope='col']").first).to_be_visible()
    expect(table.locator("tbody th[scope='row']").first).to_be_visible()
    expect(table.locator("tfoot")).to_be_visible()

    body_width = page.evaluate("document.body.scrollWidth")
    viewport = page.evaluate("window.innerWidth")
    assert body_width <= viewport + 1, f"the page scrolls sideways: {body_width} > {viewport}"
    screenshots(page, "statistika-maatriks")


# A browser test for the register-only lawyer would need a seeded Matter whose
# VASTUTAJA names somebody with no account. Adding one moved the register, the
# dashboard and the search baselines — pages this branch does not own — because
# the browser suite shares a single seeded world with the visual suite. The rule
# is proved against a controlled world in
# `tests/test_reporting_responsibility.py` instead, and perturbing another
# agent's baselines to restate it here would cost more than it is worth.


def test_the_archive_block_is_kept_apart_from_the_canonical_one(page, base_url, screenshots):
    """Two headings, two date bases, and nothing that invites adding them up."""
    sign_in(page, base_url, MARTIN)
    open_statistics(page, base_url, "tegevus/")

    # Scoped to `h2.sectionlabel`: a chart's own `h3` title can carry similar
    # words, and what this test is about is the two *sections* being separate.
    sections = page.locator("h2.sectionlabel")
    rendered = [
        sections.nth(index).inner_text().strip().lower() for index in range(sections.count())
    ]
    assert "saadetud arvamused" in rendered
    assert "arvamuste arhiiv ajas" in rendered

    archive_section = page.locator("section").filter(has=page.locator("h2#tegevus-arhiiv-heading"))
    assert "failinimest" in archive_section.first.inner_text()
    screenshots(page, "statistika-arhiiv-ajas")


@pytest.mark.parametrize("width", [1440, 1024])
def test_the_management_sections_render_without_widening_the_page(
    page, base_url, screenshots, width
):
    """docs/adr/0160: the deadline, comparison and composition sections.

    The seeded e2e world is not changed for this (it is shared with the visual
    suite); the counting rules are proved in tests/test_reporting_management.py.
    Here the browser checks what only a browser can: the sections exist where
    the ADR places them, the tables are real tables, and nothing scrolls the
    page sideways.
    """
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})

    open_statistics(page, base_url, "tegevus/")
    expect(page.locator("h2#tegevus-tahtajad-heading")).to_have_text("Arvamuse tähtajad")
    expect(page.locator("h2#tegevus-vordlus-heading")).to_be_visible()
    expect(
        page.locator("section.chart").filter(has_text="Saadetud arvamused kuude ja aastate kaupa")
    ).to_be_visible()
    assert page.evaluate("document.body.scrollWidth") <= width + 1

    open_statistics(page, base_url, "teemad/")
    expect(page.locator("h2#teemad-koosseis-heading")).to_be_visible()
    for title in ("ELiga seotud teemad aastate kaupa", "Koja algatused aastate kaupa"):
        section = page.locator("section.chart").filter(has_text=title)
        expect(section).to_be_visible()
        expect(section.locator("table.matrix thead th[scope='col']").last).to_contain_text(
            "osakaal"
        )
    assert page.evaluate("document.body.scrollWidth") <= width + 1
    screenshots(page, f"statistika-koosseis-{width}")


def test_no_statistics_page_calls_a_count_a_workload(page, base_url):
    """The wording rule, checked where a reader actually meets it.

    Deliberately not a search for *edetabel*: a definition panel is allowed to
    say a table is "not a league table", and whether a collapsed `<details>`
    counts as rendered text is a browser detail rather than a product rule. The
    catalogue test covers the hedged wording properly; these four have no
    innocent reading.
    """
    sign_in(page, base_url, MARTIN)
    for tab in ("", "teemad/", "tegevus/"):
        open_statistics(page, base_url, tab)
        body = page.locator("body").inner_text().lower()
        for forbidden in ("produktiivsus", "parim jurist", "kõige tootlikum", "tulemusreiting"):
            assert forbidden not in body, f"{tab}: {forbidden}"


@pytest.mark.parametrize("width", [1440, 1280, 1024])
def test_the_workspace_survives_a_narrower_laptop(page, base_url, screenshots, width):
    """Charts reflow; the matrix scrolls inside itself; nothing overflows.

    The widths are the ones the shell's own visual baselines cover. Below 1024
    the application's chrome overflows on every page, which is a product-wide
    decision rather than something this branch introduced or should assert on.
    """
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    open_statistics(page, base_url, "teemad/")

    body_width = page.evaluate("document.body.scrollWidth")
    assert body_width <= width + 1, f"{width}px: page scrolls sideways ({body_width})"
    screenshots(page, f"statistika-teemad-{width}")

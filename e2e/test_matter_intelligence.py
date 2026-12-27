"""Structured Matter facts, in a browser.

What a milestone, a commencement or a work victory *means* is proved against the
database in `tests/test_intelligence_*`. What only a browser shows is whether a
lawyer can capture one in seconds, whether the precision control actually
narrows to the fields that answer needs, whether an approximate period survives
the round trip to the screen, and whether the register filters really are
generated rather than typed.

**On the surfaces a person has.** `+ Jõustumine` and `+ Töövõit` are composer panels on
the Teema page, `Oluline tähtaeg` and every correction have a page of their own, and a
candidate a machine proposed is confirmed from Haldus → Osakonna töökorraldus. The
standing facts panel left the Teema page with docs/adr/0074, and its two add forms and
its fragment left the product on 2026-12-27.

Deliberately few, like the rest of the suite: these exist for the failures that
live between layers (docs/adr/0010).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from app.core.management.commands.seed_e2e_data import (
    MACHINE_CANDIDATE,
    OPEN_TITLE,
    RESTRICTED_TITLE,
)
from e2e.conftest import (
    ADMIN,
    HEAD,
    KAIK_ROW,
    MARTIN,
    READER,
    SANDRA,
    await_post,
    create_matter,
    go_to,
    open_add_panel,
    open_commencement_correction,
    open_kaik_row,
    sign_in,
)
from e2e.test_process_strip import add_a_commencement

pytestmark = pytest.mark.e2e

#: Added by the tests below rather than by the seed, so each one owns the record
#: it changes and the file's tests do not depend on each other's order.
CORRECTED = "Parandatud sõnastusega tähtaeg"


#: The one add form that still has a page of its own.
ADD_IMPORTANT_DATE = "olulised-tahtajad/lisa/"


#: The last Matter this page was on, so the add form's address can be built from it.
#: Captured rather than passed, because the tests reach a Matter two different ways:
#: through the register and through `Uus teema`.
_MATTER_URL: dict[str, str] = {}

_MATTER_PATH = re.compile(r"^(.*/teemad/[0-9a-fA-F-]{36})/?$")


def remember_matter(page) -> str:
    """Record the Matter page the browser is on, and return its address."""
    match = _MATTER_PATH.match(page.url.split("?")[0].split("#")[0])
    assert match, f"not on a Matter page: {page.url}"
    _MATTER_URL["current"] = match.group(1)
    return match.group(1)


def matter_url(page) -> str:
    return _MATTER_URL["current"]


def open_the_matter(page, base_url: str, title: str) -> None:
    """The Matter itself, and remember where it is."""
    page.goto(f"{base_url}/teemad/")
    page.get_by_role("link", name=title).first.click()
    page.wait_for_load_state("networkidle")
    remember_matter(page)


def expect_chip(page, label: str):
    """The `LISA TEEMALE` panel that records this fact on the Teema page.

    `+ Jõustumine` and `+ Töövõit` are closed disclosures in the add-to-matter
    launcher (docs/adr/0075 §2).
    """
    panel = {"+ Jõustumine": "#marge-joustumine", "+ Töövõit": "#marge-toovoit"}[label]
    return expect(page.locator(panel))


def open_register(page, base_url: str, query: str = "") -> None:
    """Teemad, narrowed by the structured facts this file is about.

    The three generated department pages this used to open are retired: a
    Teema is found in the register now, and `Töövõit` and `Jõustumine` narrow
    it like any other dimension (docs/adr/0071).
    """
    page.goto(f"{base_url}/teemad/{query}")
    page.wait_for_load_state("networkidle")


# -- the Matter page --------------------------------------------------------


def test_the_teema_page_reads_its_facts_and_records_them_from_the_composer(
    page, base_url, screenshots
):
    """**The three standing sections are not on the Teema page.**

    A dated milestone reads on the process strip and, once it has happened, in
    the chronology; a commencement and a win are recorded from composer panels
    saved by the one `Salvesta` (TEEMA_TARGET_SPEC §A, docs/adr/0074 §15).
    """
    sign_in(page, base_url, MARTIN)
    open_the_matter(page, base_url, OPEN_TITLE)

    for gone in ("Olulised tähtajad", "Töövõidud"):
        expect(page.get_by_role("heading", name=gone)).to_have_count(0)
    expect(page.locator(".factspanel")).to_have_count(0)
    expect(page.locator(".tl-strip")).to_be_visible()
    expect_chip(page, "+ Jõustumine").to_have_count(1)
    expect_chip(page, "+ Töövõit").to_have_count(1)
    screenshots(page, "teema-struktuursed-faktid")


# -- the forms that have a page of their own -------------------------------


def fact_form(page):
    """The form on its own page.

    `.factform` rather than `form`: the shell has a sign-out and a search form too.
    """
    form = page.locator("form.factform")
    expect(form).to_be_visible()
    return form


def open_important_date_form(page):
    page.goto(f"{matter_url(page)}/{ADD_IMPORTANT_DATE}")
    page.wait_for_load_state("networkidle")
    return fact_form(page)


def test_an_exact_milestone_can_be_added_in_a_few_fields(page, base_url):
    """Four fields and a save — the claim this file exists to keep honest."""
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Täpse tähtajaga teema")
    remember_matter(page)

    form = open_important_date_form(page)
    form.get_by_label(re.compile(r"^Mis on oodata(?!\w)")).fill("Kooskõlastusringi lõpp")
    # A month from today, never a literal. The strip draws watched dates that
    # are still ahead (`facts.upcoming_dates`), and the `30.09.2026` this used
    # to type stopped being one on 1 October 2026 (ENG-002).
    ahead = date.today() + timedelta(days=30)
    form.get_by_label("Kuupäev", exact=True).fill(f"{ahead.day:02d}.{ahead.month:02d}.{ahead.year}")
    form.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    # It landed, and the route brought the reader back to the Matter.
    assert page.url.startswith(matter_url(page))
    # **Onto the process strip, and that is new.**
    #
    # This asserted the opposite: that the strip draws major procedural acts
    # and a watched date is not one of them in either direction
    # (docs/adr/0074 §12.1). What that produced was a date a lawyer recorded
    # through `+ Märge → Oluline tähtaeg` saving with a 200, closing its panel,
    # and then appearing on the Matter nowhere at all — not on the strip, not
    # in `Teema käik`, not in the header. A date beyond `Minu asjad`' horizon
    # was in the technical audit log and in no working surface, and the only
    # proof the save had worked was that log (QA-001).
    #
    # **And off it again since docs/adr/0131 §13**: the rail keeps the procedure
    # and Koda's sent opinions, and a watched date reads in `Teema käik` as
    # «Eesolev tähtaeg» — the place QA-001's answer has lived since.
    #
    # **And back on it since docs/adr/0172 §6, as an event**: the owner wants a
    # file's dated events on its timeline, marked as what they are and never as
    # a stage of the procedure.
    marker = page.locator(".tl-step--event", has_text="Kooskõlastusringi lõpp")
    expect(marker).to_have_count(1)
    # Its kind is no longer written above an upcoming one (owner's UX review
    # of 2026-10-26, docs/adr/0100); the diamond and its title say it.
    expect(marker.locator(".tl-step__type")).to_have_count(0)
    expect(page.locator("#ajalugu-loend")).to_contain_text("Kooskõlastusringi lõpp")


def test_a_quarter_is_captured_and_rendered_as_a_quarter(page, base_url, screenshots):
    """The precision control narrows to the fields that answer needs, and the
    period survives the round trip as a period rather than as its anchor day."""
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Kvartali täpsusega tähtajaga teema")
    remember_matter(page)

    form = open_important_date_form(page)
    form.get_by_label(re.compile(r"^Mis on oodata(?!\w)")).fill("Riigikogu esimene lugemine")
    form.get_by_label("Kvartali täpsusega").check()

    # Narrowed: the day is gone and the quarter is there.
    expect(form.get_by_label("Kuupäev", exact=True)).to_be_hidden()
    expect(form.get_by_label("Kvartal", exact=True)).to_be_visible()
    screenshots(page, "teema-tahtaja-vorm")

    form.get_by_label("Kvartal", exact=True).select_option("1")
    # Next year, so it is still ahead whenever this runs (ENG-002).
    next_year = date.today().year + 1
    form.get_by_label("Aasta", exact=True).fill(str(next_year))
    form.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    # «I kvartal 2027», never «1.1.2027»: rendering the stored anchor would
    # manufacture a day nobody named (master specification 3.5).
    marker = page.locator(".tl-step--event", has_text="Riigikogu esimene lugemine")
    expect(marker).to_contain_text(f"I kvartal {next_year}")
    expect(page.locator("#teema-vaade")).not_to_contain_text(f"01.01.{next_year}")


def test_a_general_order_form_hides_the_date_control(page, base_url):
    """«Jõustub üldises korras» is an answer, and it is not a date — so the
    control that would ask for one is not there to be half-filled."""
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Üldises korras jõustuva teema")
    remember_matter(page)

    add_a_commencement(page, what="Pakendiseaduse muudatused", when=f"1.1.{date.today().year + 1}")
    form = open_commencement_correction(page, base_url, matter_url(page))
    form.get_by_label("Jõustub üldises korras").check()

    expect(form.get_by_label("Kuupäev", exact=True)).to_be_hidden()


def test_a_refused_commencement_comes_back_with_what_was_typed(page, base_url):
    """A refusal is not a blank form. What the person wrote is still in it."""
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Tagasi lükatud jõustumisega teema")
    remember_matter(page)

    add_a_commencement(page, what="Pakendiseadus", when=f"1.1.{date.today().year + 1}")
    form = open_commencement_correction(page, base_url, matter_url(page))
    form.get_by_label(re.compile(r"^Mis jõustub(?!\w)")).fill("Pakendiseaduse muudatused")
    # A known date with no date is the refusal this form makes.
    form.get_by_label("Kuupäev", exact=True).fill("")
    form.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.get_by_label(re.compile(r"^Mis jõustub(?!\w)"))).to_have_value(
        "Pakendiseaduse muudatused"
    )


# -- work victories ---------------------------------------------------------


def test_a_person_adding_a_victory_gets_a_confirmed_one(page, base_url, screenshots):
    """One save, and the row is what the person said it was.

    Not a candidate awaiting somebody's agreement: a colleague who may write on
    this Matter has already made that judgement, and the second step asked them
    to seek approval for a decision they had just taken.
    """
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Käsitsi lisatud töövõiduga teema")
    remember_matter(page)

    open_add_panel(page, "marge-toovoit")
    page.locator("#marge-toovoit [name=victory_change]").fill("Erisus jäi eelnõusse sisse")
    await_post(page, page.locator("#marge-toovoit button[type=submit]").first.click)
    page.wait_for_load_state("networkidle")
    screenshots(page, "teema-toovoit-kohapeal")

    # It reads on the Matter as an ordinary win, with no proposal state on it.
    # Its words are the row's sub-line, behind the row's toggle: a `Teema käik`
    # row arrives closed as its one line (docs/adr/0074 §14, amended 2026-09-27).
    open_kaik_row(page.locator(KAIK_ROW).filter(has_text="Erisus jäi eelnõusse sisse").first)
    expect(page.get_by_text("Erisus jäi eelnõusse sisse").first).to_be_visible()
    expect(page.locator(".victorystate")).to_have_count(0)


def test_a_specialist_has_no_confirmation_control(page, base_url):
    """Adding is theirs; adjudicating somebody else's candidate is not."""
    sign_in(page, base_url, MARTIN)
    open_the_matter(page, base_url, OPEN_TITLE)
    expect(page.locator("#teema-vaade")).to_be_visible()
    expect(page.get_by_role("link", name="Kinnita töövõiduks")).to_have_count(0)

    # And the page the head confirms from is not theirs.
    answer = page.goto(f"{base_url}/haldus/osakond/")
    assert answer is not None and answer.status == 404
    expect(page.get_by_role("link", name="Kinnita töövõiduks")).to_have_count(0)


def test_the_department_head_confirms_a_proposed_candidate(page, base_url, screenshots):
    """The review path, on the kind of row that still arrives as a candidate.

    Seeded rather than created here: the manual form no longer produces a
    candidate, so the only honest source of one is a machine or an import.
    """
    sign_in(page, base_url, HEAD)
    page.goto(f"{base_url}/haldus/osakond/")
    row = page.get_by_role("listitem").filter(has_text=MACHINE_CANDIDATE)
    row.get_by_role("link", name="Kinnita töövõiduks").click()
    page.wait_for_load_state("networkidle")

    expect(page.get_by_role("heading", name="Kinnita töövõiduks")).to_be_visible()
    expect(page.get_by_text(MACHINE_CANDIDATE)).to_be_visible()
    page.get_by_role("button", name="Kinnita töövõiduks").click()
    page.wait_for_load_state("networkidle")
    screenshots(page, "teema-kinnitatud-toovoit")

    # Reviewed, so it stops being a proposal: nothing waits, and it reads on its Teema.
    expect(page.locator("#teema-vaade")).to_contain_text(MACHINE_CANDIDATE)
    page.goto(f"{base_url}/haldus/osakond/")
    expect(page.get_by_role("heading", name="Osakonna vaated")).to_be_visible()
    expect(page.get_by_text(MACHINE_CANDIDATE)).to_have_count(0)


def test_a_reader_is_offered_no_way_to_record_a_fact(page, base_url):
    """A reader gets no `LISA TEEMALE` at all, so neither panel exists."""
    sign_in(page, base_url, READER)
    open_the_matter(page, base_url, OPEN_TITLE)

    expect(page.locator("#lisa-teemale")).to_have_count(0)
    expect_chip(page, "+ Jõustumine").to_have_count(0)
    expect_chip(page, "+ Töövõit").to_have_count(0)


# -- finding these facts in the register ------------------------------------
#
# The three generated department pages are gone. What they answered — which
# files carry a Töövõit, which carry a Jõustumine, and when — is answered by the
# register, where it composes with every other dimension a lawyer already knows
# (docs/adr/0071).
#
# Deliberately few, like the rest of this suite. The populations, the period
# semantics and the authorization are proved against the database in
# `tests/test_teemad_consolidation.py`; what only a browser shows is that the
# controls are on the panel, that choosing one navigates, and that the chip
# above the rows says what was chosen.


def test_the_panel_offers_both_facts_as_filters(page, base_url, screenshots):
    sign_in(page, base_url, MARTIN)
    go_to(page, "Teemad")
    page.wait_for_url(f"{base_url}/teemad/")

    panel = page.locator("#tapsem-otsing")
    panel.locator("summary.filterpanel__trigger").click()
    # «Muud tunnused», shut on arrival since UI-07.
    panel.locator("#otsing-muud > summary").click()

    # Located by the parameter each control submits rather than by its
    # accessible name, and not for convenience: every field in this panel wraps
    # its `<select>` inside the `<label>`, so the computed name is the legend
    # *plus every option's text* — `get_by_label("Töövõit", exact=True)` matches
    # nothing and the loose form matches by accident. The visible legend is
    # asserted separately below, which is the half a reader actually reads.
    expect(panel.locator("select[name='toovoit']")).to_be_visible()
    expect(panel.locator("select[name='joustumine']")).to_be_visible()
    expect(panel.locator("input[name='joustub_alates']")).to_be_visible()
    expect(panel.locator("input[name='joustub_kuni']")).to_be_visible()
    expect(panel.get_by_text("Töövõit", exact=True).first).to_be_visible()
    expect(panel.get_by_text("Jõustumine", exact=True).first).to_be_visible()
    screenshots(page, "teemad-struktuursed-filtrid")


def test_choosing_toovoit_narrows_the_register_and_says_so(page, base_url):
    """The whole round trip a reader makes: choose, submit, read the chip."""
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url, "?olek=koik")

    panel = page.locator("#tapsem-otsing")
    panel.locator("summary.filterpanel__trigger").click()
    panel.locator("#otsing-muud > summary").click()
    panel.locator("select[name='toovoit']").select_option("on")
    panel.get_by_role("button", name="Filtreeri").click()
    page.wait_for_load_state("networkidle")

    assert "toovoit=on" in page.url
    # The chip above the rows, which is how a reader knows what narrowed them.
    chip = page.locator(".filterbar--chips .filterchip").filter(has_text="Töövõit")
    expect(chip.first).to_contain_text("Töövõiduga")
    expect(page.get_by_role("link", name=OPEN_TITLE).first).to_be_visible()


def test_a_register_row_still_opens_its_matter(page, base_url):
    sign_in(page, base_url, MARTIN)
    open_register(page, base_url, "?joustumine=on&olek=koik")

    page.get_by_role("link", name=OPEN_TITLE).first.click()
    page.wait_for_load_state("networkidle")

    expect(page.get_by_role("heading", name=OPEN_TITLE)).to_be_visible()


# -- authorization ----------------------------------------------------------


@pytest.mark.parametrize("query", ["?toovoit=on", "?joustumine=on"])
def test_a_restricted_matters_facts_never_reach_the_register_filters(page, base_url, query):
    """Not the row, not the title, not the Matter behind it.

    The technical administrator reads no business content (docs/adr/0181), so
    nothing about it may appear — and, crucially, its *absence* from `puudub`
    must not disclose it either. The filter scopes the child table before the
    existence test contributes anything (Stage-2G brief 31, docs/adr/0071).
    """
    sign_in(page, base_url, ADMIN)
    open_register(page, base_url, f"{query}&olek=koik")

    expect(page.get_by_text("Konfidentsiaalne")).to_have_count(0)
    expect(page.get_by_text(RESTRICTED_TITLE)).to_have_count(0)


def test_the_owner_does_see_her_own_restricted_facts(page, base_url):
    sign_in(page, base_url, SANDRA)
    open_register(page, base_url, "?joustumine=on&olek=koik")

    expect(page.get_by_role("link", name=RESTRICTED_TITLE).first).to_be_visible()


def test_a_technical_administrator_sees_no_restricted_facts(page, base_url):
    """Technical administration is not business access (specification 5.2)."""
    sign_in(page, base_url, ADMIN)
    open_register(page, base_url, "?joustumine=on&olek=koik")

    expect(page.get_by_text(RESTRICTED_TITLE)).to_have_count(0)


def test_an_administrator_reaches_no_matter_to_write_on(page, base_url):
    """No write controls, because no Matter at all (docs/adr/0181).

    Until then the administrator read NORMAL Teemad and was shown no add
    control on them; technical administration now reads no business content,
    so even the ordinary Teema is not in their register.
    """
    sign_in(page, base_url, ADMIN)
    page.goto(f"{base_url}/teemad/?olek=koik")
    page.wait_for_load_state("networkidle")

    expect(page.get_by_role("link", name=OPEN_TITLE)).to_have_count(0)
    expect(page.get_by_role("link", name="+ Lisa tähtaeg")).to_have_count(0)
    expect(page.get_by_role("link", name="+ Lisa töövõit")).to_have_count(0)


def test_the_department_head_sees_restricted_facts_by_role(page, base_url):
    sign_in(page, base_url, HEAD)
    open_register(page, base_url, "?joustumine=on&olek=koik")

    expect(page.get_by_role("link", name=RESTRICTED_TITLE).first).to_be_visible()


def test_an_important_deadline_is_on_its_owners_own_page(page, base_url, screenshots):
    """The third fact, on the surface it moved to.

    There is no department-wide deadline list any more. An `Oluline tähtaeg`
    belongs to whoever owns the file, so it is on that person's Minu asjad and
    on nobody else's (docs/adr/0071).
    """
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    page.wait_for_load_state("networkidle")
    # Other tests in the same shard may give Sandra earlier rows in the same
    # group, putting this one under «Näita veel»: still on her page, so the
    # folds are opened rather than the row's position assumed.
    page.locator("details.pw-more").evaluate_all("folds => folds.forEach(f => { f.open = true; })")

    expect(page.get_by_text("Konfidentsiaalne tähtaeg").first).to_be_visible()
    screenshots(page, "minu-asjad-oluline-tahtaeg")

    sign_in(page, base_url, ADMIN)
    page.goto(f"{base_url}/minu-asjad/")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_text("Konfidentsiaalne tähtaeg")).to_have_count(0)


def test_the_register_row_names_a_milestone_as_the_next_step(page, base_url):
    """With no step open, the row says what the Teema page says (RULE-01).

    A new Teema starts no `NextAction`, so the only thing it is waiting for is
    the milestone recorded below — and the register row must name it rather
    than claim «Järgmine samm puudub» about a file `?tegevus=puudub` leaves out.
    """
    title = "Registris tähtajaga teema"
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, title)
    remember_matter(page)

    form = open_important_date_form(page)
    form.get_by_label(re.compile(r"^Mis on oodata(?!\w)")).fill("Ministeeriumi vastus registrisse")
    ahead = date.today() + timedelta(days=30)
    form.get_by_label("Kuupäev", exact=True).fill(f"{ahead.day:02d}.{ahead.month:02d}.{ahead.year}")
    form.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    page.goto(f"{base_url}/teemad/?olek=koik")
    page.wait_for_load_state("networkidle")
    row = page.locator("tr", has=page.get_by_role("link", name=title)).first
    cell = row.locator("td.table__action")
    expect(cell).to_contain_text("Oluline tähtaeg")
    expect(cell).to_contain_text("Ministeeriumi vastus registrisse")
    expect(cell).not_to_contain_text("Järgmine tegevus puudub")

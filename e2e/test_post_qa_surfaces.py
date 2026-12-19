"""The post-QA round's browser-only halves, and the responsive pass behind them.

Four of the eight findings in this round are interactions, and an interaction is
only true in a browser:

* **R2-10** — the picker's results panel had no way to close except Escape or
  emptying the box, so a reader who searched, chose, and tabbed on left a list
  of institutions standing open over the next field.
* **R2-11** — `N valitud` counted the checkbox group and nothing else, so a body
  named through `+` was visibly chosen and invisibly uncounted.
* **R2-12** — `Muuda teemat` now asks the Organisation question through the same
  control `Uus teema` asks it with. What a POST leaves on the Matter is pinned
  in `tests/test_post_qa_read_surfaces.py`; what is here is that the control on
  the page really is that control, searching, folding and committing the way the
  create form's does.
* **§17** — 1440, 1024 and 420, with 420 exercised rather than reasoned about.

R2-06 through R2-09, R2-13 and R2-14 are server-rendered facts and are pinned
against real HTML in `tests/test_post_qa_read_surfaces.py`. They are not
repeated here: a browser adds nothing to «the page prints this string», and the
one thing it would add is one more file the visual job has to run.
"""

from __future__ import annotations

import re
import uuid

import pytest
from playwright.sync_api import expect

from e2e.conftest import HEAD, MARTIN, create_matter, sign_in

pytestmark = pytest.mark.e2e

CREATE_PATH = "/teemad/uus/"

MINISTRY = "Näidisministeerium"
MINISTRY_ALIAS = "NÄIDISMIN"

PLACEHOLDER = "Otsi või lisa asutus…"

#: The picker ids each page uses. `Uus teema` and `Muuda teemat` are the same
#: control twice, so every helper below takes one of these and nothing else
#: distinguishes the two pages.
CREATE_SENDER = "saatja"
#: `Uus teema` has no Adressaat picker any more (docs/adr/0090 §5), so the
#: two-picker claims below are made on `Muuda teemat`, which draws both.
EDIT_SENDER = "muuda-saatja"
EDIT_ADDRESSEE = "muuda-adressaat"

VIEWPORTS = {
    "wide": {"width": 1440, "height": 900},
    "laptop": {"width": 1024, "height": 800},
    "phone": {"width": 420, "height": 900},
}


def a_new_name() -> str:
    """A body the catalogue provably does not hold yet.

    Unique per call: this suite shares one database, so a fixed name is in the
    catalogue the moment this file has run once and «`+` proposed a new body»
    would correctly stop being true.
    """
    return f"Euroopa Näidisamet {uuid.uuid4().hex[:8]}"


def box(page, field: str):
    return page.locator(f"#{field}-otsi")


def add_button(page, field: str):
    return page.locator(f"#{field}-valik [data-orgfind-add]")


def results(page, field: str):
    return page.locator(f"#{field}-tulemused")


def search(page, field: str, term: str) -> None:
    control = box(page, field)
    control.click()
    control.fill("")
    control.type(term, delay=20)


def chosen_names(page, field: str) -> list[str]:
    """Every institution currently answered in one picker.

    The blank «Määramata» radio is checked whenever nothing else is, so it is
    excluded by value rather than by label.
    """
    return page.locator(f"#{field}-valik label.chip").evaluate_all(
        "nodes => nodes"
        ".filter(node => { const i = node.querySelector('input');"
        " return i && i.checked && (!i.name || i.value !== ''); })"
        ".map(node => { const n = node.querySelector('.chip__name');"
        " return (n ? n.textContent : '').replace(/\\s*×$/, '').trim(); })"
    )


def selected_count(page) -> str:
    return (page.locator('[data-chipcount-for="source_organisations"]').inner_text() or "").strip()


def count_after(before: str) -> str:
    """The badge one more selection would show, from the one it shows now."""
    current = int(before.split(" ")[0]) if before else 0
    return f"{current + 1} valitud"


def create_form(page, base_url) -> None:
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size(VIEWPORTS["wide"])
    page.goto(f"{base_url}{CREATE_PATH}")
    page.wait_for_load_state("networkidle")


#: The one Matter this whole file works on, created on first use and reused.
#:
#: **This suite shares one database and this file must not grow it.** That is
#: the rule `e2e/test_unified_organisation_picker.py` states about the
#: institution catalogue, and the register is tighter than the catalogue:
#: `e2e/test_register_columns.py` reads the first row that carries a link to
#: prove that clicking a cell filters by it, and asserts that a `Hetkeseis`
#: filter returns fewer rows than no filter — against a seeded world of twelve
#: Matters on a page that holds twelve. One new row costs that file nothing;
#: fifteen fill its first page with rows whose `Hetkeseis` and `Vastutaja`
#: cells hold no link at all, and it then fails for reasons that have nothing
#: to do with either file. Which of them notices depends on how CI sharded.
#:
#: So: one Matter, made the way `e2e.conftest.create_matter` makes one — title
#: only, no stage, no owner — because a row with no `Hetkeseis` is *excluded*
#: from every stage bucket that file counts, where a row carrying the seeded
#: stage would be the twelfth in one. Every test below works on that Matter, and
#: the three that save are written to be true whatever order they run in: each
#: asserts that what it just recorded is *among* what the page holds, never that
#: it is the only thing there.
_WORKING_MATTER: dict[str, str] = {}


def working_matter(page, base_url) -> str:
    """This file's Matter, signed in and ready, created at most once."""
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size(VIEWPORTS["wide"])
    if "url" not in _WORKING_MATTER:
        _WORKING_MATTER["url"] = create_matter(
            page, base_url, f"Post-QA parandatav teema {uuid.uuid4().hex[:8]}"
        )
    return _WORKING_MATTER["url"]


def edit_form(page, base_url, persona=None) -> str:
    """Open `Muuda teemat` on this file's Matter, as `persona` if one is named."""
    detail = working_matter(page, base_url)
    if persona is not None:
        sign_in(page, base_url, persona)
        page.set_viewport_size(VIEWPORTS["wide"])
    page.goto(f"{detail}muuda/")
    page.wait_for_load_state("networkidle")
    return detail


def save_edit(page) -> None:
    page.get_by_role("button", name="Salvesta").click()
    page.wait_for_url(re.compile(r"/teemad/[0-9a-f-]{36}/$"))


# ---------------------------------------------------------------------------
# R2-10 — the results panel closes when focus leaves the picker
# ---------------------------------------------------------------------------


def test_the_results_panel_closes_when_focus_leaves_the_picker(page, base_url):
    """The defect: a list of ministries standing open over the next field.

    Tabbing out of a combobox is the ordinary way to be finished with one, and
    it was the one exit this control did not have.
    """
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Näidis")
    expect(results(page, CREATE_SENDER)).to_be_visible()

    page.locator("#id_title").click()

    expect(results(page, CREATE_SENDER)).to_be_hidden()
    expect(box(page, CREATE_SENDER)).to_have_attribute("aria-expanded", "false")


def test_leaving_the_picker_closes_its_list(page, base_url):
    """A list left open over the rest of the form is a list nobody dismissed.

    This drove two pickers against each other, which is what `Muuda teemat`
    drew until docs/adr/0097 §4 withdrew the Matter-level `Kellele`. One
    picker, so the blur is proved against the control the focus goes *to* —
    the title box, which is on every render of this page.
    """
    edit_form(page, base_url)
    search(page, EDIT_SENDER, "Näidis")
    expect(results(page, EDIT_SENDER)).to_be_visible()

    page.locator("#id_title").click()

    expect(results(page, EDIT_SENDER)).to_be_hidden()


def test_clicking_a_result_still_selects_it(page, base_url):
    """The blur fix must not close the list out from under the click.

    This is the regression the naive `blur` handler causes: `mousedown` fires
    before `click`, so a panel that closed on blur removed the option the
    pointer was on its way to.
    """
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Näidismin")
    results(page, CREATE_SENDER).get_by_role("option", name=MINISTRY, exact=True).click()

    assert chosen_names(page, CREATE_SENDER) == [MINISTRY]


def test_pressing_add_still_commits_a_new_name(page, base_url):
    """`+` is inside the picker, so focus moving to it is not focus leaving."""
    create_form(page, base_url)
    name = a_new_name()
    search(page, CREATE_SENDER, name)
    add_button(page, CREATE_SENDER).click()

    assert chosen_names(page, CREATE_SENDER) == [name]


def test_keyboard_selection_still_works(page, base_url):
    """Arrow to a result, Enter to take it. No submit, no duplicate body."""
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Näidismin")
    box(page, CREATE_SENDER).press("ArrowDown")
    expect(box(page, CREATE_SENDER)).to_have_attribute("aria-activedescendant", re.compile(r".+"))
    box(page, CREATE_SENDER).press("Enter")

    assert chosen_names(page, CREATE_SENDER) == [MINISTRY]
    expect(page).to_have_url(re.compile(r"/teemad/uus/$"))


def test_escape_still_closes_the_list(page, base_url):
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Näidis")
    expect(results(page, CREATE_SENDER)).to_be_visible()

    box(page, CREATE_SENDER).press("Escape")

    expect(results(page, CREATE_SENDER)).to_be_hidden()


def test_focus_returning_to_a_held_query_reopens_the_list(page, base_url):
    """Closing on blur must not turn a search somebody came back to into a dead
    control."""
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Näidis")
    page.locator("#id_title").click()
    expect(results(page, CREATE_SENDER)).to_be_hidden()

    box(page, CREATE_SENDER).click()

    expect(results(page, CREATE_SENDER)).to_be_visible()


# ---------------------------------------------------------------------------
# R2-11 — `N valitud` counts what is visibly chosen
# ---------------------------------------------------------------------------


def test_a_provisional_body_is_counted(page, base_url):
    """0 existing + 1 provisional → «1 valitud». It read nothing at all."""
    create_form(page, base_url)
    name = a_new_name()
    search(page, CREATE_SENDER, name)
    add_button(page, CREATE_SENDER).click()

    assert selected_count(page) == "1 valitud"


def test_an_existing_and_a_provisional_body_count_as_two(page, base_url):
    """1 existing + 1 provisional → «2 valitud». It read «1 valitud»."""
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Näidismin")
    results(page, CREATE_SENDER).get_by_role("option", name=MINISTRY, exact=True).click()
    assert selected_count(page) == "1 valitud"

    search(page, CREATE_SENDER, a_new_name())
    add_button(page, CREATE_SENDER).click()

    assert selected_count(page) == "2 valitud"


def test_typing_without_committing_counts_nothing(page, base_url):
    """Typing is not selecting, and the count must keep saying so."""
    create_form(page, base_url)
    search(page, CREATE_SENDER, "Mingi kirjutamata asutus")

    assert selected_count(page) == ""


def test_clearing_the_provisional_chip_takes_it_off_the_count(page, base_url):
    create_form(page, base_url)
    search(page, CREATE_SENDER, a_new_name())
    add_button(page, CREATE_SENDER).click()
    assert selected_count(page) == "1 valitud"

    # `click`, not `uncheck`: the `×` is `aria-hidden` decoration over the chip's
    # own checkbox, and unticking that checkbox *removes the chip* — letting go
    # of a typed name takes the chip with it rather than leaving an unticked one
    # (`bindOrganisationPickers` `syncProvisional`). `uncheck` would then wait
    # for an unchecked state on a node that no longer exists.
    page.locator(f"#{CREATE_SENDER}-valik [data-orgfind-provisional-input]").click()
    expect(page.locator(f"#{CREATE_SENDER}-valik [data-orgfind-provisional]")).to_have_count(0)

    assert selected_count(page) == ""


# ---------------------------------------------------------------------------
# R2-12 — Muuda teemat asks the question with the same control
# ---------------------------------------------------------------------------


def test_the_edit_page_carries_the_unified_picker_for_the_one_it_asks(page, base_url):
    """`Saatja`, and that is the whole list — the same as `Uus teema`.

    It carried two until docs/adr/0097 §4. One picker each is the sameness
    docs/adr/0096 §1 wanted and the withdrawal finally produced.
    """
    edit_form(page, base_url)

    expect(box(page, EDIT_SENDER)).to_be_visible()
    expect(box(page, EDIT_ADDRESSEE)).to_have_count(0)
    expect(box(page, EDIT_SENDER)).to_have_attribute("placeholder", PLACEHOLDER)
    expect(box(page, EDIT_SENDER)).to_have_attribute("role", "combobox")


def test_the_edit_page_searches_the_catalogue_by_name(page, base_url):
    edit_form(page, base_url)
    search(page, EDIT_SENDER, "Näidismin")

    expect(
        results(page, EDIT_SENDER).get_by_role("option", name=MINISTRY, exact=True)
    ).to_be_visible()


def test_the_edit_page_searches_by_recorded_alias(page, base_url):
    """«NÄIDISMIN» finds the ministry, which is the one signal not on a label."""
    edit_form(page, base_url)
    search(page, EDIT_SENDER, MINISTRY_ALIAS)

    expect(
        results(page, EDIT_SENDER).get_by_role("option", name=MINISTRY, exact=True)
    ).to_be_visible()


def test_the_edit_page_folds_case_and_diacritics(page, base_url):
    """`naidismin` is the ministry too. Normalisation is the picker's, shared."""
    edit_form(page, base_url)
    search(page, EDIT_SENDER, "naidismin")

    expect(
        results(page, EDIT_SENDER).get_by_role("option", name=MINISTRY, exact=True)
    ).to_be_visible()


def test_the_edit_page_prepopulates_the_current_sender(page, base_url):
    """Choose, save, reopen: the answer comes back visibly chosen.

    `in` rather than `==`, because this file works one Matter and another test
    may already have named a body on it. What is being proved is that a saved
    sender returns as a *visible* chip rather than hiding in the searchable
    tail, and that is true of it whatever else the Matter names.
    """
    detail = edit_form(page, base_url)
    search(page, EDIT_SENDER, "Näidismin")
    results(page, EDIT_SENDER).get_by_role("option", name=MINISTRY, exact=True).click()
    save_edit(page)

    page.goto(f"{detail}muuda/")
    page.wait_for_load_state("networkidle")

    assert MINISTRY in chosen_names(page, EDIT_SENDER)


def test_the_edit_page_commits_a_new_body_with_plus(page, base_url):
    """`+` on this page creates the body the catalogue did not hold, on save."""
    edit_form(page, base_url)
    name = a_new_name()
    search(page, EDIT_SENDER, name)
    add_button(page, EDIT_SENDER).click()
    assert name in chosen_names(page, EDIT_SENDER)

    save_edit(page)

    expect(page.locator("#teema-andmed")).to_contain_text(name)


def test_pressing_add_on_an_existing_name_selects_that_body(page, base_url):
    """The duplicate the QA risk names: an exact name typed and `+` pressed.

    It has to be visible *before* the save, or the person spends the next minute
    wondering whether they have just made a second ministry.
    """
    edit_form(page, base_url)
    search(page, EDIT_SENDER, MINISTRY)
    add_button(page, EDIT_SENDER).click()

    assert MINISTRY in chosen_names(page, EDIT_SENDER)
    assert page.locator(f"#{EDIT_SENDER}-valik [data-orgfind-provisional]").count() == 0
    assert page.locator(f"#{EDIT_SENDER}-uus").input_value() == ""


def test_pressing_add_on_an_alias_selects_the_canonical_body(page, base_url):
    edit_form(page, base_url)
    search(page, EDIT_SENDER, MINISTRY_ALIAS)
    add_button(page, EDIT_SENDER).click()

    assert MINISTRY in chosen_names(page, EDIT_SENDER)
    assert page.locator(f"#{EDIT_SENDER}-uus").input_value() == ""


def test_enter_in_the_edit_search_box_never_submits_the_form(page, base_url):
    """A search box inside a long form. An unguarded Enter would save it."""
    edit_form(page, base_url)
    search(page, EDIT_SENDER, "Näidis")
    box(page, EDIT_SENDER).press("Enter")

    expect(page).to_have_url(re.compile(r"/muuda/$"))


def test_choosing_a_sender_on_the_edit_page_does_not_answer_the_addressee(page, base_url):
    """§11. Ticking a sender here may not touch the addressee.

    It never may anywhere now. `Uus teema`'s sender→addressee default went with
    the question (docs/adr/0090 §5), and the Matter-level `Kellele` itself went
    with docs/adr/0097 §4 — so the strongest form of this claim is that the
    page carries no addressee control to answer and that the script which used
    to write one has nothing to bind to.

    The stored value is read off the page's own dataset rather than off a
    control, because there is no control: what must not happen is that ticking
    a sender changes what the record holds.
    """
    edit_form(page, base_url)

    search(page, EDIT_SENDER, "Näidismin")
    results(page, EDIT_SENDER).get_by_role("option", name=MINISTRY, exact=True).click()

    expect(page.locator('[name="addressee_organisation"]')).to_have_count(0)
    expect(page.locator('[name="addressee_name"]')).to_have_count(0)
    expect(page.locator("[data-sender-chips]")).to_have_count(0)


def test_the_edit_page_counts_a_provisional_sender_too(page, base_url):
    """One picker, one count rule, on whichever page renders it.

    Measured as the increment rather than as an absolute, because this file
    works one Matter and another test may have left a sender on it. The defect
    was that `+` moved the count by nothing at all.
    """
    edit_form(page, base_url)
    before = selected_count(page)

    search(page, EDIT_SENDER, a_new_name())
    add_button(page, EDIT_SENDER).click()

    assert selected_count(page) == count_after(before)


# ---------------------------------------------------------------------------
# §17 — 1440, 1024 and 420
# ---------------------------------------------------------------------------


def no_horizontal_overflow(page) -> None:
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"the page scrolls sideways by {overflow}px"


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_the_create_picker_fits_every_width(page, base_url, size):
    create_form(page, base_url)
    page.set_viewport_size(VIEWPORTS[size])
    search(page, CREATE_SENDER, "Näidis")

    expect(results(page, CREATE_SENDER)).to_be_visible()
    no_horizontal_overflow(page)


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_the_edit_picker_fits_every_width(page, base_url, size):
    edit_form(page, base_url)
    page.set_viewport_size(VIEWPORTS[size])
    search(page, EDIT_SENDER, "Näidis")

    expect(results(page, EDIT_SENDER)).to_be_visible()
    expect(box(page, EDIT_SENDER)).to_be_visible()
    no_horizontal_overflow(page)


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_teema_andmed_with_oigusakt_and_muu_fits_every_width(page, base_url, size):
    """The two new read surfaces, at the widths §17 names.

    `Õigusakt` with `Muu` and its free text is the longest value this card can
    carry, and `Valdkond` now holds the canonical areas *and* the free text —
    which is exactly the pair that would push a metaline into a sideways scroll.
    """
    detail = edit_form(page, base_url)
    # Two `Muu` chips on this page, and each reveals its own box.
    #
    # `Valdkonnad`'s is `#valdkond-muu`, a checkbox that is not a `PolicyArea`;
    # `Õigusakt`'s are real vocabulary rows — two of them since the reviewed
    # list split the escape hatch into `Muu siseriiklik` and `Muu ELi dokument`
    # (docs/adr/0090 §3) — and either reveals the same box. Both blocks are
    # drawn at rest since docs/adr/0096 §2, but each free-text box is still
    # revealed by its chip, so both have to be ticked before either can be
    # filled. Scoped by fieldset rather than by `.first`, because «the first
    # `chip--other` on the page» is a position and positions move.
    #
    # The same save at every width, which is idempotent: it writes the values it
    # then reads, so running it three times leaves the Matter where one run
    # would have.
    page.locator("#valdkond-muu input").check()
    oigusakt = page.locator('fieldset:has(input[name="legal_instruments"])')
    oigusakt.locator("label.chip--other input").first.check()
    page.fill("#id_legal_instrument_other", "Rohepöörde tegevuskava ja selle rakendusaktid")
    page.fill("#id_policy_area_other", "Ringmajandus ja kliimaneutraalsus")
    save_edit(page)

    page.set_viewport_size(VIEWPORTS[size])
    page.goto(detail)
    page.wait_for_load_state("networkidle")

    expect(page.locator("#teema-andmed")).to_contain_text("Õigusakt")
    expect(page.locator("#teema-pais")).to_contain_text("Ringmajandus ja kliimaneutraalsus")
    no_horizontal_overflow(page)


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_the_empty_deadline_editor_fits_every_width_and_starts_blank(page, base_url, size):
    detail = working_matter(page, base_url)

    page.set_viewport_size(VIEWPORTS[size])
    page.goto(detail)
    page.wait_for_load_state("networkidle")
    page.get_by_text("+ Arvamuse tähtaeg").click()

    editor = page.locator('.inlineedit__form input[name="response_deadline"]')
    expect(editor).to_be_visible()
    assert editor.input_value() == ""
    no_horizontal_overflow(page)


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_the_filtered_documents_view_fits_every_width(page, base_url, size):
    detail = working_matter(page, base_url)

    page.set_viewport_size(VIEWPORTS[size])
    page.goto(f"{detail}dokumendid/?roll=arvamus")
    page.wait_for_load_state("networkidle")

    no_horizontal_overflow(page)


# ---------------------------------------------------------------------------
# docs/adr/0096 — `Kustuta teema`, and the visibility control that is gone
# ---------------------------------------------------------------------------
#
# Here rather than in a file of its own, deliberately. `ci_sharding.partition`
# splits the browser suite by file, so a new one re-partitions every shard and
# changes which scenarios share a world — a cost this round has no reason to
# pay when the page these belong to is the page this file already drives.
#
# What a browser adds over `tests/test_teema_live_audit_round_2.py`: that the
# destructive control is *seen* apart from `Salvesta`, that the confirmation is
# a dialog a person reads rather than a `confirm()` they dismiss, and that both
# fit a phone. What a POST does is the server suite's, and is not repeated.
#
# **Deleting is the department head's since docs/adr/0165** (owner decision
# D6): MARTIN, a specialist, files the Matters here and is not offered the
# control; HEAD is the one who deletes.


def test_muuda_teemat_shows_no_visibility_control(page, base_url):
    """The chip row that stood beside `Sildid` is gone from the page itself."""
    edit_form(page, base_url)

    form = page.locator("form.createform")
    expect(form).not_to_contain_text("Nähtavus")
    assert page.locator('[name="visibility"]').count() == 0


def test_the_teema_page_offers_no_visibility_control_either(page, base_url):
    """The ⋯ menu carried the product's one Matter-visibility control."""
    detail = working_matter(page, base_url)
    page.goto(detail)
    page.wait_for_load_state("networkidle")

    assert page.locator('[name="visibility"]').count() == 0
    assert page.locator('form[hx-post*="vali/visibility"]').count() == 0


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_the_delete_offer_is_separated_from_salvesta(page, base_url, size):
    """Visible, red, below the rule — and never in the row that saves.

    The distance is the design: the control that ends a record must not be
    reachable by the muscle memory that saves one (docs/adr/0096 §4.3).
    """
    edit_form(page, base_url, persona=HEAD)
    page.set_viewport_size(VIEWPORTS[size])

    save = page.get_by_role("button", name="Salvesta")
    delete = page.get_by_role("link", name="Kustuta teema")
    expect(save).to_be_visible()
    expect(delete).to_be_visible()

    save_box = save.bounding_box()
    delete_box = delete.bounding_box()
    assert save_box is not None and delete_box is not None
    # Below it, and far enough that one is not the other's neighbour.
    assert delete_box["y"] > save_box["y"] + save_box["height"] + 16
    # And outside the form, so Enter in a text box cannot reach it.
    assert delete.evaluate("node => node.closest('form') === null")
    no_horizontal_overflow(page)


@pytest.mark.parametrize("size", list(VIEWPORTS))
def test_the_confirmation_is_a_dialog_that_names_the_teema(page, base_url, size):
    """A dialog, not a `confirm()`: it says which record, and what goes with it.

    Reached from the offer rather than by navigating to the address, because
    the affordance being *followable* is half of what is being asserted
    (docs/adr/0165 §3: «Kustuta teema» → dialog → «Seda tegevust ei saa tagasi
    võtta.» → «Loobu» / «Kustuta jäädavalt»).
    """
    detail = edit_form(page, base_url, persona=HEAD)
    title = page.locator("#id_title").input_value()

    page.set_viewport_size(VIEWPORTS[size])
    page.get_by_role("link", name="Kustuta teema").click()
    page.wait_for_load_state("networkidle")

    dialog = page.get_by_role("alertdialog", name="Kas kustutada see teema jäädavalt?")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(title)
    expect(dialog).to_contain_text("Seda tegevust ei saa tagasi võtta.")
    expect(dialog.get_by_role("button", name="Kustuta jäädavalt")).to_be_visible()
    expect(dialog.get_by_role("link", name="Tühista")).to_be_visible()
    # The safe answer has the focus, so a reflexive Enter cancels.
    expect(dialog.get_by_role("link", name="Tühista")).to_be_focused()
    no_horizontal_overflow(page)

    # And `Loobu` really is the way back — to the Teema, with the record
    # untouched. It used to land on `Muuda teemat`, which put a reader who had
    # just declined to delete anything into a form they never asked for
    # (QA-017).
    page.get_by_role("link", name="Tühista").click()
    page.wait_for_load_state("networkidle")
    assert page.url.rstrip("/") == detail.rstrip("/"), page.url
    expect(page.locator("#teema-pais")).to_contain_text(title)


def test_loobu_in_the_dialog_deletes_nothing(page, base_url):
    """`Loobu` is a way back to the Teema, and the Teema is still there."""
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size(VIEWPORTS["wide"])
    title = f"Alles jääv teema {uuid.uuid4().hex[:8]}"
    detail = create_matter(page, base_url, title)

    sign_in(page, base_url, HEAD)
    page.set_viewport_size(VIEWPORTS["wide"])
    page.goto(f"{detail}kustuta/")
    page.wait_for_load_state("networkidle")
    page.get_by_role("alertdialog").get_by_role("link", name="Tühista").click()
    page.wait_for_load_state("networkidle")

    assert page.url.rstrip("/") == detail.rstrip("/"), page.url
    expect(page.locator("#teema-pais")).to_contain_text(title)


def test_deleting_a_teema_removes_it_from_the_register(page, base_url):
    """The whole act, on a Matter this test files for the purpose.

    **Its own record, never the file's working Matter.** Everything above
    depends on that one surviving, and a browser suite that deleted a row other
    scenarios read would fail somewhere else entirely — which is the worst
    shape a failure can take in a suite that shares one world.

    **Half of QA-017 was disproved before it was fixed.** The finding reported
    the delete as landing on the register «without feedback». It did not: this
    test's own `Teema kustutati.` assertion is on `a46fa5a` unchanged, and
    running it against that revision passes. The half that was true was
    `Loobu`, and only that moved — the test above reads its new destination.
    """
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size(VIEWPORTS["wide"])
    title = f"Kustutatav teema {uuid.uuid4().hex[:8]}"
    detail = create_matter(page, base_url, title)

    # The specialist who filed it is not offered the deletion, and the address
    # refuses them (docs/adr/0165).
    page.goto(f"{detail}muuda/")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("link", name="Kustuta teema")).to_have_count(0)
    refused = page.goto(f"{detail}kustuta/")
    assert refused is not None and refused.status == 403

    sign_in(page, base_url, HEAD)
    page.set_viewport_size(VIEWPORTS["wide"])
    page.goto(f"{detail}muuda/")
    page.wait_for_load_state("networkidle")
    page.get_by_role("link", name="Kustuta teema").click()
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="Kustuta jäädavalt").click()
    page.wait_for_url(re.compile(r"/teemad/$"))

    expect(page.locator(".messages")).to_contain_text("Teema kustutati.")

    # Gone from the register's own search, at once.
    page.goto(f"{base_url}/teemad/?otsing={title.split()[-1]}")
    page.wait_for_load_state("networkidle")
    expect(page.locator("main")).not_to_contain_text(title)

    # And the address it had answers nothing.
    page.goto(detail)
    expect(page.locator("body")).to_contain_text("404")

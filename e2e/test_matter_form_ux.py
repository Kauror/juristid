"""Uus teema, read the way a lawyer reads it.

The database-level guarantees — cardinality, derived date meanings, the
canonical record a POST produces — are asserted in
`tests/test_matter_form_controls.py` and `tests/test_uus_teema_redesign.py`.
What only a browser shows is whether the page *reads* as those guarantees:
whether ticking a second Hetkeseis clears the first, whether a stage explains
itself on hover and on focus, and whether three rows of chips wrap instead of
taking the page sideways.

Both disclosures are gone with the redesign, so most of what used to be
"open the panel, then assert" is now "assert". What replaced them is a page
that shows everything at once, which is a stronger claim and a narrower one:
nothing here may need a click to become true.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from e2e.conftest import (
    MARTIN,
    SANDRA,
    VALDKONNAD_FIELD,
    go_to,
    open_hetkeseis,
    open_valdkond,
    sign_in,
    start_first_step,
    unique_title,
)
from e2e.conftest import document_overflows as _document_overflows

pytestmark = pytest.mark.e2e

CREATE_PATH = "/teemad/uus/"


def create_form(page, base_url) -> None:
    page.goto(f"{base_url}{CREATE_PATH}")
    page.wait_for_load_state("networkidle")


def typed_date(days: int) -> str:
    """A date `days` from today, written the way a lawyer types one.

    Relative rather than a literal, for the reason `e2e/test_date_ux.py::typed`
    gives about `Arvamuse tähtaeg` — and `next-target_date` is the sharper
    case of it. Both tests below save a Matter whose next step carries this
    date, and a DO whose date has passed *is* the department's late work
    (app/matters/work_items.py). `1.9.2026` was eight days ahead when it was
    written here and eight days behind by the time anybody looked, at which
    point every run of this file filed two genuinely overdue Matters into the
    world the rest of the browser suite reads: «üle tähtaja» on `/osakond/`
    counts 3 after this file where the seeded world puts 1.
    """
    on = date.today() + timedelta(days=days)
    return f"{on.day}.{on.month}.{on.year}"


# ---------------------------------------------------------------------------
# Hetkeseis
# ---------------------------------------------------------------------------
#
# `track` and `addressee_organisation` were parametrised here and are not
# controls on this page any more: `Menetlusliik` is read off `Õigusakt` and
# `Adressaat` is asked where the decision to answer is made (docs/adr/0090
# §4, §5). Both are still visible chips on `Muuda teemat`, which
# `e2e/test_post_qa_surfaces.py` drives.


@pytest.mark.parametrize("field", ["stage"])
def test_the_procedural_fields_are_visible_choices_not_dropdowns(page, base_url, field):
    """For a department of four, a select is a click spent finding out what the
    options even are.

    And no longer behind "+ Täpsusta teema andmeid": the procedural half of the
    page is on the page. `attached` rather than `visible` for the radio, because
    the chip control hides the input and shows the label — which is the next
    test's subject.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    expect(page.locator(f'select[name="{field}"]')).to_have_count(0)
    expect(page.locator(f'input[type="radio"][name="{field}"]').first).to_be_attached()
    expect(page.locator("summary", has_text="Täpsusta teema andmeid")).to_have_count(0)


def test_the_chip_hides_the_box_and_keeps_the_control(page, base_url):
    """The chip is a skin, not a replacement.

    The native input is still there, still focusable and still the thing a
    click lands on — it covers its chip at zero opacity rather than being
    shrunk to nothing, because a control with no box is a control a browser
    reports as invisible and a driver refuses to touch. What moved is that the
    label carries the state instead of a 13px box beside it
    (Uus teema redesign §4, static/css/app.css `.chip__input`).
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    # A Vastutaja chip: since docs/adr/0130 §1 Saatja comes first, and its
    # `quiet` picker's chips are hidden until a search reveals them.
    chip = page.locator('.chip:has(input[name="owner"])').first
    box = chip.locator("input")
    expect(box).to_be_attached()

    painted = box.evaluate(
        """node => {
             const style = getComputedStyle(node);
             const own = node.getBoundingClientRect();
             const chip = node.closest('.chip').getBoundingClientRect();
             return {
               opacity: style.opacity,
               covers: Math.abs(own.width - chip.width) < 2
                       && Math.abs(own.height - chip.height) < 2,
             };
           }"""
    )
    assert painted["opacity"] == "0", painted
    assert painted["covers"], painted

    expect(chip.locator(".chip__name")).to_be_visible()

    # And clicking the chip is clicking the control. The click lands on the
    # input, which is what covering it is for — a driver asked to click the
    # *name* is correctly told that something else is in front of it.
    chip.click()
    expect(box).to_be_checked()


@pytest.mark.parametrize("field", ["stage"])
def test_choosing_a_second_value_replaces_the_first(page, base_url, screenshots, field):
    """The cardinality promise, seen rather than inferred.

    `Matter.stage` holds one value. A control that let two stay ticked would be
    promising something the model cannot keep — and a checkmark on a card is
    decoration on a radio, not a second checkbox.

    `track` was the other parameter and is not a control on this page any more
    (docs/adr/0090 §4).
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    options = page.locator(f'input[type="radio"][name="{field}"]')
    if options.count() < 3:
        pytest.skip(f"this world offers fewer than two real {field} values")

    # Two picks in a row, with nothing opened or dismissed between them. The
    # control was a menu that shut itself once answered, so this needed a
    # reopen; drawn at rest it needs nothing, which is what the pair of
    # `check()` calls below is now saying (docs/adr/0096 §2).
    open_hetkeseis(page)
    options.nth(1).check()
    expect(options.nth(1)).to_be_checked()

    options.nth(2).check()

    expect(options.nth(2)).to_be_checked()
    expect(options.nth(1)).not_to_be_checked()
    if field == "stage":
        screenshots(page, "teema-hetkeseisu-valik")


def test_several_policy_areas_can_be_ticked_at_once(page, base_url):
    """The inverse promise: a Matter really can belong to several areas."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    # Drawn at rest since docs/adr/0096 §2, so this only scrolls the block into
    # view — and asserts, in every file that files a Teema, that the chips are
    # reachable without anything being opened.
    open_valdkond(page)

    boxes = page.locator('input[type="checkbox"][name="policy_areas"]')
    if boxes.count() < 2:
        pytest.skip("this world has fewer than two policy areas")

    boxes.nth(0).check()
    boxes.nth(1).check()
    expect(boxes.nth(0)).to_be_checked()
    expect(boxes.nth(1)).to_be_checked()


# ---------------------------------------------------------------------------
# The sender control
# ---------------------------------------------------------------------------


def test_the_catalogue_list_does_not_repeat_the_shortlist_above_it(page, base_url):
    """ "Muu / lisa saatja" used to reopen the same list, which read as a second
    sender control disagreeing with the first. It is no longer behind a
    disclosure, and it still must not repeat the chips (docs/adr/0063)."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    frequent = page.locator('input[type="checkbox"][name="source_organisations"]')
    # Attached rather than visible: since docs/adr/0088 the shortlist is
    # offered to the search rather than drawn under the box. What this test is
    # about — that the two fields never name the same body twice — is a
    # property of the markup and is unchanged by which of it is on screen.
    expect(frequent.first).to_be_attached()
    assert frequent.count(), "the shortlist field offers nothing at all"
    chips = set(frequent.evaluate_all("nodes => nodes.map(node => node.value)"))

    rest = page.locator('input[type="checkbox"][name="source_organisations_other"]')
    listed = set(rest.evaluate_all("nodes => nodes.map(node => node.value)"))

    assert chips.isdisjoint(listed), "the catalogue list repeats the chips above it"


def test_the_whole_catalogue_is_searchable_from_the_one_box(page, base_url):
    """Searchable, and reachable — which is not the same as permanently on screen.

    This requirement has been made three ways and it is worth keeping the
    history, because each round changed the *shape* and none of them changed
    what was being asked. It first required the search to be permanently
    visible; ADR 0067 put it back behind «Vali nimekirjast», on the grounds that
    the shortlist is filled to eight from the bodies this department actually
    works with and answers the question on almost every visit; docs/adr/0073
    removed the door entirely and made the search the first control in the
    field, because the person still had to decide which of three controls they
    were on before typing.

    The requirement throughout: the whole catalogue must be reachable, and the
    search must reach it — including bodies the quick row does not show.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    box = page.locator("#saatja-otsi")
    expect(box).to_be_visible()
    expect(box).to_have_attribute("placeholder", "Otsi või lisa asutus…")

    # Every institution is a control in the document, which is what lets the
    # search select a row rather than describe one (task §24).
    offered = page.locator(
        '#saatja-valik input[name="source_organisations"],'
        ' #saatja-valik input[name="source_organisations_other"]'
    )
    assert offered.count() >= 1

    name = (
        (page.locator("#saatja-valik label.chip").first.inner_text() or "")
        .strip()
        .rstrip("×")
        .strip()
    )
    box.click()
    box.fill(name[:5])
    expect(
        page.locator("#saatja-tulemused").get_by_role("option", name=name, exact=True)
    ).to_be_visible()


def test_the_form_answers_a_missing_institution_instead_of_redirecting_it(page, base_url):
    """It used to say «tuleb asutus enne lisada asutuste alla» and mean it.

    The sentence described a workflow — leave the Teema, create the body under
    Asutused, come back and find your place — that nobody performed; they filed
    the Teema with no sender. The answer to «it is not here» is now a box on the
    page, and the sentence is gone with the rule it stated (docs/adr/0063).

    And naming one is reachable without opening anything. That is the half of
    every round since which has survived: the answer to "the body I need is not
    on this page" may not itself be behind a click, or the workflow this
    replaced comes back. It is the `+` attached to the search box now, and it is
    the same box — one control for finding and for naming (docs/adr/0073).
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    assert "asutuste alla" not in page.content()
    expect(page.get_by_role("button", name="Lisa uus saatja", exact=True)).to_be_visible()


# ---------------------------------------------------------------------------
# Arvamuse tähtaeg, which is the one date the page asks for
# ---------------------------------------------------------------------------
#
# A `Järgmiseks` panel stood here: a free-text box, a `Millal?` row of four
# quick spans, and an exact-date disclosure. Every scenario in this section used
# to drive it — the spans writing the server's own arithmetic into the submitted
# field, the two refusals, the owner inheriting into the step.
#
# The block is off this page (docs/adr/0094 §6). None of those rules went with
# it: they belong to the Teema composer, which still asks both questions behind
# the same controls, and `e2e/test_simplified_next_action.py` drives them there.
# Restating them here would be asserting about a page that no longer has them.
#
# What is left is this page's own claim: one date, at the end of the form, which
# records the obligation and establishes the file's first step.


def test_the_page_asks_for_one_date_and_no_next_step(page, base_url, screenshots):
    """Every control the retired panel drew, by name."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    panel = page.locator("#arvamuse-tahtaeg")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("Arvamuse tähtaeg")
    expect(page.locator('input[name="response_deadline"]')).to_have_count(1)

    expect(page.locator("#jargmine-tegevus")).to_have_count(0)
    for gone in ("next-text", "next-target_date", "next-responsible"):
        expect(page.locator(f'[name="{gone}"]')).to_have_count(0)
    for word in ("Järgmiseks", "Millal?", "Täna", "Homme", "+1 nädal", "+2 nädalat"):
        expect(page.get_by_text(word, exact=True)).to_have_count(0)
    expect(page.locator("[data-quickdate]")).to_have_count(0)

    # And the two sentences that explained which of two date boxes was which.
    expect(page.get_by_text("tekib teemale järgmine tegevus")).to_have_count(0)
    expect(page.get_by_text("Mis kuupäevaks Koja arvamuse koostad")).to_have_count(0)

    screenshots(page, "arvamuse-tahtaeg")


def test_the_date_box_starts_empty(page, base_url):
    """A blank form must not silently contain a commitment nobody stated.

    `Saabus` beside it legitimately holds today, which is what makes this a
    measurement rather than a page with no dates on it (docs/adr/0078 §2).
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    expect(page.locator("#id_response_deadline")).to_have_value("")
    expect(page.locator("#id_received_date")).not_to_have_value("")


def test_the_deadline_opens_the_arrival_row(page, base_url):
    """Order, measured rather than read off the DOM.

    A row can be a later sibling and still paint above, and where somebody reads
    it is the decision. `Arvamuse tähtaeg` was the last question (docs/adr/0094
    §4); it now shares a row with `Saabus`, which comes first since 2026-10-13 —
    `Menetluse link` left the page on 2026-10-12 — and the action bar ends the
    form (docs/adr/0130 §1 and its amendments).
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    def box(selector: str) -> dict:
        found = page.locator(selector).first.bounding_box()
        assert found is not None, selector
        return found

    deadline = box("#arvamuse-tahtaeg")
    received = box("#id_received_date")
    files = box("#failid")
    actions = box(".createform__actions")
    assert received["x"] < deadline["x"], (received, deadline)
    # The deadline's box is its labelled field, Saabus's its input: same row.
    assert abs((deadline["y"] + deadline["height"]) - (received["y"] + received["height"])) < 10, (
        deadline,
        received,
    )
    assert deadline["y"] < files["y"] < actions["y"], (deadline, files, actions)
    expect(page.locator("#menetluse-link")).to_have_count(0)


def test_the_typed_deadline_is_the_obligation_and_starts_nothing(page, base_url):
    """One box, one fact: the obligation (docs/adr/0133 §8).

    The date is `Matter.response_deadline` and it reads in the header and on the
    current step's secondary line once there is one. It no longer establishes
    `Koostan arvamuse`: a new Teema opens with no step and one suggestion
    (docs/adr/0141), and the lawyer writes the first one.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    wanted = typed_date(21)
    page.fill("#id_title", unique_title("Üks kuupäev brauserist"))
    page.locator('input[name="owner"]').first.check()
    page.fill("#id_response_deadline", wanted)
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#praegune-tegevus .curact__empty")).to_have_text(
        "Järgmine tegevus on määramata"
    )
    expect(page.locator(".curact__suggesttext")).to_have_text("Tutvu materjaliga")
    expect(page.locator(".metaline").first).to_contain_text(wanted)
    start_first_step(page)
    # The deadline is the header's, not repeated under the task (owner's
    # compact round, 2026-10-07).
    expect(page.locator(".metaline").first).to_contain_text(wanted)
    expect(page.locator("#praegune-tegevus")).not_to_contain_text("Arvamuse tähtaeg")


def test_a_blank_deadline_leaves_the_file_with_no_step(page, base_url):
    """A form that shows a field is not thereby a form that requires it.

    A synthetic first step invented to satisfy the layout would be a record of
    an intention nobody had.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", unique_title("Ilma tähtajata brauserist"))
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#praegune-tegevus")).to_contain_text("Järgmine tegevus on määramata")


def test_the_step_takes_the_owner_chosen_on_the_same_form(page, base_url):
    """Nobody should have to name the same colleague twice on one form.

    The row itself no longer prints the responsible person — on a Matter page
    the owner is already in the header meta line — so it is checked where it is
    visible: the step appears in that person's own queue.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    title = unique_title("Vastutaja pärandub sammule")
    page.fill("#id_title", title)
    page.locator('input[name="owner"]').first.check()
    page.fill("#id_response_deadline", typed_date(21))
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")
    # The first step is started from the plan (docs/adr/0133 §8), and it is
    # the owner's like any other.
    start_first_step(page)

    expect(page.locator("#praegune-tegevus .curact__text")).to_have_text("Tutvu materjaliga")
    go_to(page, "Minu asjad")
    # Counted, not looked at: since `Uus teema` makes its creator the owner
    # (docs/adr/0150 §1) every Teema this suite files lands on a desk, and a
    # long desk folds its later rows behind «Näita veel». In the queue is the
    # claim; on the first screen of it is not.
    expect(page.locator(".workrow2").filter(has_text=title)).to_have_count(1)


# ---------------------------------------------------------------------------
# Hetkeseis explains itself
# ---------------------------------------------------------------------------


def _open_bubbles(page):
    return page.evaluate(
        """() => [...document.querySelectorAll('.stagehelp')]
              .filter(node => getComputedStyle(node).display !== 'none')
              .map(node => ({
                id: node.id,
                text: node.textContent.trim(),
                clipped: node.getBoundingClientRect().right
                           > document.documentElement.clientWidth + 1
                         || node.getBoundingClientRect().left < -1,
              }))"""
    )


def test_a_stage_explains_itself_on_hover(page, base_url, screenshots):
    """Which of `Kooskõlastusringil` and `Valitsuses` a file is in depends on an
    event that has or has not happened, and the department wrote a sentence per
    stage saying which (Uus teema redesign §8)."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    # The chips are inside the `Hetkeseis` menu since docs/adr/0094 §2, and a
    # bubble on a chip nobody can see is not a bubble anybody can hover.
    open_hetkeseis(page)

    assert _open_bubbles(page) == []

    # By the radio's accessible name, not by a substring of the chip's text.
    # `has_text` is a case-insensitive substring, and the Idee explanation
    # contains "kooskõlastusringile" — so the first chip *containing* the word
    # is the wrong one. The name is the three words on the chip, which is what
    # moving the bubble out of the label restored.
    radio = page.get_by_role("radio", name="Kooskõlastusringil", exact=True)
    radio.hover()
    page.wait_for_timeout(120)

    shown = _open_bubbles(page)
    assert len(shown) == 1, shown
    assert shown[0]["text"].startswith("Seaduse või määruse eelnõu kooskõlastusringile")
    assert not shown[0]["clipped"]
    screenshots(page, "hetkeseisu-selgitus")

    page.mouse.move(0, 0)
    page.wait_for_timeout(150)
    assert _open_bubbles(page) == []


def test_each_stage_shows_its_own_text_and_only_its_own(page, base_url):
    """One chip, one bubble. A row that opened two would be a row explaining
    something other than what the pointer is on."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    open_hetkeseis(page)

    chips = page.locator(".chip--explained")
    assert chips.count() >= 5

    for index in range(chips.count()):
        # Hovering the input rather than the wrapper: the input covers its chip
        # and is what the pointer meets, and the wrapper also contains the
        # bubble, whose own box a hover would otherwise land in.
        chips.nth(index).locator("input").hover()
        page.wait_for_timeout(60)
        shown = _open_bubbles(page)
        assert len(shown) == 1, (index, shown)
        assert not shown[0]["clipped"], shown[0]["id"]


def test_the_explanation_reaches_a_keyboard_and_a_screen_reader(page, base_url):
    """Hover is not the only way in.

    Focus opens the same bubble, Escape closes it, and the radio points at it
    with `aria-describedby` — which is what makes the text part of the option's
    accessible description rather than a hint only a mouse can find.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    open_hetkeseis(page)

    radio = page.locator('input[name="stage"][aria-describedby]').first
    described = radio.get_attribute("aria-describedby")
    assert described

    radio.focus()
    page.wait_for_timeout(120)
    shown = _open_bubbles(page)
    assert [node["id"] for node in shown] == [described], shown

    page.keyboard.press("Escape")
    page.wait_for_timeout(120)
    assert _open_bubbles(page) == []


@pytest.mark.parametrize("width", [1440, 1280, 1024, 768, 375, 320])
def test_a_stage_tooltip_never_opens_off_the_screen(page, base_url, width):
    """The chips wrap, so the last one on a row sits against the right edge.

    Its bubble slides back inside the window rather than widening the document,
    which is the difference between a tooltip and a horizontal scrollbar — and
    on a phone it must not slide off the *left* edge instead, which is what the
    first version did: at 320px and 375px the bubble was anchored to the right
    edge of a chip in the middle of the screen and started up to 189px off it
    (live QA, 9 October 2026). `_open_bubbles` checks both edges.
    """
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    create_form(page, base_url)
    open_hetkeseis(page)

    chips = page.locator(".chip--explained")
    for index in range(chips.count()):
        chips.nth(index).locator("input").hover()
        page.wait_for_timeout(60)
        shown = _open_bubbles(page)
        assert shown and not shown[0]["clipped"], (width, index, shown)
        assert not _document_overflows(page), f"a tooltip widened the page at {width}px"


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("width", [375, 320])
def test_a_stage_tooltip_fits_a_phone_from_the_keyboard_too(page, base_url, width, theme):
    """Focus opens the same bubble as hover, so it has to fit the same window.

    Every explained stage, reached by focus rather than by the pointer, in both
    themes: the whole bubble inside the window, its first word readable, and the
    page no wider than before.
    """
    page.add_init_script(
        f"try {{ window.localStorage.setItem('juristid-theme', '{theme}') }} catch (e) {{}}"
    )
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 800})
    create_form(page, base_url)
    open_hetkeseis(page)
    assert page.evaluate("() => document.documentElement.dataset.theme") == theme

    radios = page.locator('input[name="stage"][aria-describedby]')
    assert radios.count() >= 5
    for index in range(radios.count()):
        radio = radios.nth(index)
        radio.focus()
        page.mouse.move(0, 0)
        page.wait_for_timeout(60)
        shown = _open_bubbles(page)
        assert [node["id"] for node in shown] == [radio.get_attribute("aria-describedby")], shown
        assert not shown[0]["clipped"], (width, theme, shown[0])
        assert not _document_overflows(page), f"a tooltip widened the page at {width}px"


# ---------------------------------------------------------------------------
# Narrow windows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [1440, 1280, 1024, 768, 420])
def test_the_form_survives_a_narrow_window(page, base_url, width):
    """Two chip rows and two menu triggers, and nothing hidden behind anything.

    Vastutaja, Saatja, ten Õigusakt chips, and the `Valdkonnad` and `Hetkeseis`
    triggers with twenty-two and eleven chips behind them. A chip that refused to
    wrap would take the whole page sideways with it, and at 1024 the paired rows
    have to stop being pairs.

    The `Millal?` row is gone from this list because it is gone from the page
    (docs/adr/0094 §6). The menus replace it as the thing most likely to break a
    narrow window, and they are measured *open* in
    `e2e/test_uus_teema_menus.py`, where an overlay wider than its row is the
    failure that height cannot see.
    """
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    create_form(page, base_url)
    page.wait_for_load_state("networkidle")

    assert not _document_overflows(page), f"the create form scrolls sideways at {width}px"

    # The controls a narrow window most easily strands: the compact date at the
    # edge of the arrival row, the file chooser at the end of the form, and the
    # action that submits it (docs/adr/0130 §1).
    expect(page.locator("#id_response_deadline")).to_be_visible()
    expect(page.locator("#id_received_date")).to_be_visible()
    expect(page.locator("label.dropzone__choose")).to_be_visible()
    expect(page.get_by_role("button", name="Salvesta", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [1440, 1280, 1024])
def test_the_whole_form_is_reachable_without_opening_anything(page, base_url, width):
    """The claim the redesign is built on: everything is on screen at load.

    Not "everything fits on one screen" — it does not, and the design says so.
    What must hold is that no field needs a click to *exist*, so a reader who
    scrolls has seen the whole form.

    The `Valdkonnad` and `Hetkeseis` chips are counted on the same rule: a shut
    `<details>` keeps its contents in the document, they post exactly as they
    did, and the element opens with scripting off — which is why the menus are
    one (docs/adr/0094 §2). `to_be_attached` rather than `to_be_visible` for the
    groups, as it already was, because that is the claim.
    """
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    create_form(page, base_url)

    for name in (
        "title",
        "notes",
        "files",
        "received_date",
        "response_deadline",
        "policy_area_other_selected",
    ):
        expect(page.locator(f'[name="{name}"]')).to_have_count(1)
    for group in (
        "owner",
        "source_organisations",
        "policy_areas",
        "stage",
        "legal_instruments",
        "track",
    ):
        expect(page.locator(f'[name="{group}"]').first).to_be_attached()
    # And the questions this page stopped asking: `Adressaat` (docs/adr/0090
    # §5; `Menetlusliik` is asked again, docs/adr/0254), `Järgmiseks` and the
    # procedural link's source (docs/adr/0094 §3, §6).
    for gone in (
        "addressee_organisation",
        "addressee_name",
        "addressee_is_manual",
        "next-text",
        "next-target_date",
        "menetlus-kind",
        "arvamus-prepare_by",
        # `Millest teema räägib` and the link's `Nimetus` (docs/adr/0130 §2, §3).
        "brief_summary",
        "menetlus-label",
        # `Menetluse link` and the initiative checkbox (owner's decision of
        # 2026-10-12, docs/adr/0130 and 0151 amendments).
        "menetlus-url",
        "koda_initiative",
    ):
        expect(page.locator(f'[name="{gone}"]')).to_have_count(0)

    expect(page.get_by_role("button", name="Salvesta", exact=True)).to_be_visible()


def test_the_submit_reads_inactive_without_becoming_unusable(page, base_url):
    """The flat fill is a hint, not a claim.

    `disabled` would strand a browser with scripting off, and `aria-disabled`
    would tell a screen reader the button is unavailable while the server is
    perfectly willing to answer it. Pressing it with no title has to produce the
    refusal beside the field (Uus teema redesign §7, §15).
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    button = page.get_by_role("button", name="Salvesta", exact=True)
    expect(button).to_have_attribute("data-inactive", "true")
    expect(button).to_be_enabled()
    assert button.get_attribute("aria-disabled") is None

    page.fill("#id_title", "Nüüd on pealkiri")
    expect(button).to_have_attribute("data-inactive", "false")


def test_a_refused_save_hides_nothing_it_was_given(page, base_url):
    """A refusal must not cost somebody the fields they filled in — and must
    not need a click to show them what went wrong."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_notes", "Mida see teema ettevõtjatele tähendab.")
    open_valdkond(page)
    area = page.locator('input[name="policy_areas"]').first
    area.check()
    page.locator("form.createform").evaluate("form => form.noValidate = true")
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#id_notes")).to_have_value("Mida see teema ettevõtjatele tähendab.")
    expect(page.locator('input[name="policy_areas"]').first).to_be_checked()
    expect(page.locator(".field__error").first).to_be_visible()

    # «and must not need a click to show them what went wrong» — the half
    # docs/adr/0088 and docs/adr/0094 each had to answer for their own shape.
    # With the vocabulary drawn at rest there is nothing left to answer: the
    # chips come back on the page, the one that was ticked comes back ticked,
    # and the count beside the label says so without anything being pressed
    # (docs/adr/0096 §2).
    block = page.locator(VALDKONNAD_FIELD).first
    expect(block).to_be_visible()
    assert block.locator("summary").count() == 0
    expect(page.locator('[data-chipcount-for="policy_areas"]')).to_contain_text("1")


@pytest.mark.parametrize("width", [1024, 420])
def test_the_seis_strip_survives_a_narrow_window(page, base_url, width):
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{base_url}/osakond/")
    page.wait_for_load_state("networkidle")

    # The KPI cards became a one-line strip with the work-surface rebuild.
    # What is asserted is unchanged: the figures are still there and the page
    # still does not scroll sideways.
    expect(page.locator(".seis__figure").first).to_be_visible()
    assert not _document_overflows(page), f"Ülevaade scrolls sideways at {width}px"


def test_the_choice_cards_are_real_controls_with_real_labels(page, base_url):
    """No click-only divs. Every chip is a label bound to an input, which is
    what makes the row keyboard-reachable and readable to a screen reader."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    for name in ("stage", "owner", "policy_areas", "legal_instruments"):
        inputs = page.locator(f'input[name="{name}"]')
        expect(inputs.first).to_be_attached()
        # Wrapped in their own <label>, so the whole chip is the hit area and
        # the accessible name is the chip's text.
        wrapped = inputs.first.evaluate("node => node.closest('label') !== null")
        assert wrapped, f"{name} chips are not inside a label"


# ---------------------------------------------------------------------------
# `Sarnased teemad` — what the register already holds, while the form is typed
# ---------------------------------------------------------------------------
#
# These live here rather than in a file of their own, and the reason is CI
# rather than taste. `ci_sharding.partition` weights the browser suite from the
# committed timings table, so adding a *file* repartitions all six shards —
# measured here, eight files would have changed shard — and a file that moves
# shard meets a different world, which is how three rounds were spent after the
# workspace rebuild. Adding tests to a file that already has a `Measurement`
# changes nothing until the timings are refreshed, which is a deliberate,
# measured event rather than a surprise inside a feature PR.
#
# They belong here anyway: this is the Uus teema browser file, and what they
# assert is that the form is still the form after a suggestion arrives. The
# engine's own rules are held by `tests/test_similar_matters.py`.

#: The region the suggestion fragment lands in. Empty until something is typed.
SIMILAR_REGION = "#sarnased-teemad"
SIMILAR_SECTION = ".draftsimilar"

#: A subject the seeded world genuinely holds — `OPEN_TITLE` is about
#: «pakendiseaduse ... muutmise seaduse eelnõu», so the named-act signal clears
#: the threshold on its own and the section is not empty for a reason that has
#: nothing to do with the wiring.
SIMILAR_SUBJECT = "Pakendiseaduse muutmise eelnõu"


def _settle_suggestions(page) -> None:
    """Let the 600ms debounce fire, then the request land.

    `networkidle` alone is not enough: when the keystroke returns the trigger
    has not been scheduled yet, so a page idle since load is idle for the wrong
    reason. Waiting past the debounce first is what makes the subsequent idle
    mean «the suggestion request finished».
    """
    page.wait_for_timeout(800)
    page.wait_for_load_state("networkidle")


def test_an_untouched_form_suggests_nothing_at_all(page, base_url):
    """No heading, no empty box, no spinner — the page ends at the actions."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    expect(page.locator(SIMILAR_REGION)).to_be_attached()
    expect(page.locator(SIMILAR_SECTION)).to_have_count(0)
    assert page.locator(SIMILAR_REGION).inner_html().strip() == ""


def test_a_generic_title_still_suggests_nothing(page, base_url):
    """«Eelnõu kooskõlastamine» is a title half the register shares."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", "Eelnõu kooskõlastamine")
    _settle_suggestions(page)

    expect(page.locator(SIMILAR_SECTION)).to_have_count(0)


def test_a_real_subject_brings_the_similar_section(page, base_url):
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)

    expect(page.locator(SIMILAR_SECTION)).to_be_visible()
    cards = page.locator(f"{SIMILAR_SECTION} .relatedcard")
    expect(cards.first).to_be_visible()
    assert cards.count() <= 5, "the section showed more than five candidates"


def test_a_suggestion_never_touches_what_is_typed(page, base_url):
    """The claim the whole surface stands on.

    Every control the person answered still holds its answer, and the one they
    are in the middle of still has the caret. A suggestion that cost a lawyer a
    half-written note would be worse than no suggestion at all.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    page.fill("#id_notes", "Ministeerium saatis kooskõlastusringile.")
    page.focus("#id_notes")
    _settle_suggestions(page)

    expect(page.locator("#id_title")).to_have_value(SIMILAR_SUBJECT)
    expect(page.locator("#id_notes")).to_have_value("Ministeerium saatis kooskõlastusringile.")
    assert page.evaluate("() => document.activeElement.id") == "id_notes"


@pytest.mark.parametrize("height", [768, 900, 1300])
def test_the_control_being_aimed_at_stays_put_when_suggestions_arrive(page, base_url, height):
    """F-10 (QA-03 B2; QA-04 closeout D2 for the laptop and tall screens).

    The title is typed, then the pointer moves onto the first control below the
    suggestion region before the answer lands. That control must stay where it
    is on the screen, also on a tall screen where a short page cannot scroll by
    the whole growth, and the title keeps its text.
    """
    page.set_viewport_size({"width": 1366, "height": height})
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.click("#id_title")
    page.keyboard.type(SIMILAR_SUBJECT)
    below = page.locator(f"{SIMILAR_REGION} ~ *").locator("input, select, textarea, button").first
    box = below.bounding_box()
    assert box is not None
    if box["y"] + box["height"] > height - 20:  # a person aims only at what is on the screen
        scrolled_from = page.evaluate("() => window.scrollY")
        page.mouse.wheel(0, box["y"] + box["height"] - height + 60)
        page.wait_for_function("y => window.scrollY > y", arg=scrolled_from)
        box = below.bounding_box()
        assert box is not None
    page.mouse.move(box["x"] + 4, box["y"] + 4)
    _settle_suggestions(page)

    expect(page.locator(SIMILAR_SECTION)).to_have_count(1)
    after = below.bounding_box()
    assert after is not None
    assert abs(after["y"] - box["y"]) <= 1, (box["y"], after["y"])
    expect(page.locator("#id_title")).to_have_value(SIMILAR_SUBJECT)


def test_the_similar_section_offers_one_unticked_box_per_card(page, base_url):
    """No button, and one `Seo uue teemaga` box per card, unticked: a ticked
    card is linked by `Loo teema` in the same save (owner's round, 2026-10-07)."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)

    expect(page.locator(SIMILAR_SECTION)).to_be_visible()
    assert page.locator(f"{SIMILAR_SECTION} button").count() == 0
    cards = page.locator(f"{SIMILAR_SECTION} .relatedcard").count()
    boxes = page.locator(f"{SIMILAR_SECTION} input[type=checkbox][name=seo_teemaga]")
    assert boxes.count() == cards
    assert page.locator(f"{SIMILAR_SECTION} input:checked").count() == 0


def test_a_similar_candidate_opens_in_a_new_tab(page, base_url):
    """The form behind it is unsaved, so the link may not navigate this one."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)

    link = page.locator(f"{SIMILAR_SECTION} .relatedcard__title").first
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    # And it says so, for somebody who cannot see that it will.
    assert "avaneb uues aknas" in link.inner_html().lower()


def test_the_similar_reasons_are_a_named_list(page, base_url):
    """«Miks seda näidatakse» — the explanation is the point of the card."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)

    reasons = page.locator(f"{SIMILAR_SECTION} .relatedcard__reasons").first
    expect(reasons).to_have_attribute("aria-label", "Miks seda näidatakse")
    assert reasons.locator("li").count() >= 1
    # The score is internal, on this surface as on the Matter page.
    assert "%" not in page.locator(SIMILAR_SECTION).inner_text()


def test_the_similar_card_is_reachable_from_the_keyboard(page, base_url):
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)

    link = page.locator(f"{SIMILAR_SECTION} .relatedcard__title").first
    link.focus()
    assert page.evaluate("() => document.activeElement.className") == "relatedcard__title"


def test_the_similar_section_survives_a_narrow_screen(page, base_url):
    """420px: the cards stack and the page does not scroll sideways."""
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": 420, "height": 900})
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)

    expect(page.locator(SIMILAR_SECTION)).to_be_visible()
    assert not _document_overflows(page), "Uus teema scrolls sideways at 420px"


# ---------------------------------------------------------------------------
# …and after the browser puts a finished form back on the screen
# ---------------------------------------------------------------------------
#
# QA-11. `Sarnased teemad` is recomputed by the fields that decide the answer,
# which is right while somebody is typing and silent at the one moment the
# warning matters most: a lawyer files a Teema, presses Back, and the browser
# hands the whole form back with every value in it. The region comes back
# empty, because the server renders it empty and only a swap ever fills it —
# so the page says «nothing resembles this» about the file that was created
# seconds ago, and pressing `Loo teema` again files it twice. A Teema cannot be
# deleted, so that is durable data nobody meant to create.
#
# Measured before the fix, in Chromium 151 against this application: the
# restore fires `pageshow` with `persisted=false`, because this page is
# `no-store` and therefore not BFCache-eligible at all. So the fix gates on the
# form's contents rather than on `event.persisted`, and these tests assert the
# behaviour rather than the mechanism.
#
# **Nothing here may touch a field after the Back.** No `fill`, no keystroke,
# no dispatched `input`, no click on a neighbouring control: any of those would
# fire one of the ordinary triggers, and the test would then pass against the
# defect it exists to hold.


def _coined_subject() -> str:
    """A title the register cannot already hold, twice over.

    Unique per run, so «there was nothing before the create» stays true however
    many times this file has run against the same seeded world — the browser
    suite shares one, and an earlier run's Matter would otherwise answer this
    run's question. Two distinctive subject words, so it qualifies on
    `W_TITLE_STRONG` under the engine exactly as it stands: no weight, cap or
    threshold is touched to make this deterministic (docs/adr/0087 §2).

    **Letters only, and that is load-bearing.** `uuid4().hex` on its own is not
    safe here: `app/related_materials/text.py` splits a word at its digits, so
    a token ending in one leaves «seaduse» standing alone — a generic word the
    subject filter drops — and the title then carries a *single* subject term,
    which is `W_TITLE_TERM` 1.5 against a threshold of 3.5. The first CI run
    drew such a token and both restore tests failed for a reason that had
    nothing to do with a restore. Mapping the digits onto letters keeps the
    token unique and keeps the term count at two whatever is drawn.
    """
    token = uuid4().hex[:10].translate(str.maketrans("0123456789", "gjklmnprst"))
    return f"Katselise {token}seaduse muutmise eelnõu"


def _draft_requests(page) -> list[str]:
    """Every suggestion request the page makes from now on, in order."""
    seen: list[str] = []
    page.on(
        "request",
        lambda request: (
            seen.append(request.url) if "/teemad/uus/sarnased/" in request.url else None
        ),
    )
    return seen


def test_back_after_creating_brings_the_warning_back(page, base_url):
    """The reported defect, end to end, with nothing touched after the Back.

    Create the Teema through the form, press Back, touch nothing — and the
    Teema just created must be named under `Sarnased teemad` before the button
    could be pressed a second time.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    subject = _coined_subject()

    page.fill("#id_title", subject)
    _settle_suggestions(page)
    # The precondition the whole test rests on: the register holds nothing like
    # this yet, so anything that appears later appeared because of the create.
    expect(page.locator(SIMILAR_SECTION)).to_have_count(0)

    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")
    assert "/teemad/uus/" not in page.url, "the Teema was not created"

    page.go_back()
    page.wait_for_load_state("networkidle")
    # The form came back exactly as the person left it.
    expect(page.locator("#id_title")).to_have_value(subject)
    _settle_suggestions(page)

    expect(page.locator(SIMILAR_SECTION)).to_be_visible()
    expect(page.locator(f"{SIMILAR_SECTION} .relatedcard").first).to_be_visible()
    assert subject in page.locator(SIMILAR_REGION).inner_text(), (
        "the Teema just created is not named in the restored warning"
    )


def test_the_restored_warning_needs_no_keystroke(page, base_url):
    """The same restore, asserted as a request rather than as a rendering.

    A card could in principle arrive because something else woke the region up.
    This counts what the page asks for: exactly one suggestion request between
    the Back and the cards, with no field touched in between.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    subject = _coined_subject()

    page.fill("#id_title", subject)
    _settle_suggestions(page)
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    asked = _draft_requests(page)
    page.go_back()
    page.wait_for_load_state("networkidle")
    _settle_suggestions(page)

    assert len(asked) == 1, f"the restore asked {len(asked)} times, not once"
    expect(page.locator(SIMILAR_SECTION)).to_be_visible()


def test_a_restored_empty_form_asks_for_nothing(page, base_url):
    """Back onto a form nobody filled in costs no query and shows no box."""
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    page.goto(f"{base_url}/minu-asjad/")
    page.wait_for_load_state("networkidle")

    asked = _draft_requests(page)
    page.go_back()
    page.wait_for_load_state("networkidle")
    _settle_suggestions(page)

    assert asked == [], f"an empty restored form asked anyway: {asked}"
    expect(page.locator(SIMILAR_SECTION)).to_have_count(0)


def test_a_restored_draft_that_resembles_nothing_shows_nothing(page, base_url):
    """The warning is recomputed, not remembered.

    The form held a real subject and then a generic one. What comes back must
    be the answer to what is in the form now — silence — rather than the cards
    the region was last holding.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)
    expect(page.locator(SIMILAR_SECTION)).to_be_visible()
    page.fill("#id_title", "Eelnõu kooskõlastamine")
    _settle_suggestions(page)

    page.goto(f"{base_url}/minu-asjad/")
    page.wait_for_load_state("networkidle")
    asked = _draft_requests(page)
    page.go_back()
    page.wait_for_load_state("networkidle")
    _settle_suggestions(page)

    assert len(asked) == 1, f"the restore asked {len(asked)} times, not once"
    expect(page.locator(SIMILAR_SECTION)).to_have_count(0)
    assert page.locator(SIMILAR_REGION).inner_html().strip() == "", (
        "a stale card survived the restore"
    )


def test_back_and_forward_and_back_is_one_refresh_each(page, base_url):
    """No second handler, and no request storm.

    The listener is registered once per document and says one thing to one
    element, so three restores are three requests — not one, four or nine.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)
    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)
    page.goto(f"{base_url}/minu-asjad/")
    page.wait_for_load_state("networkidle")

    asked = _draft_requests(page)
    for _ in range(3):
        page.go_back()
        page.wait_for_load_state("networkidle")
        _settle_suggestions(page)
        expect(page.locator(SIMILAR_SECTION)).to_be_visible()
        page.go_forward()
        page.wait_for_load_state("networkidle")
        _settle_suggestions(page)

    assert len(asked) == 3, f"three restores asked {len(asked)} times"


def test_a_fresh_create_page_still_asks_for_nothing(page, base_url):
    """What the fix costs on the ordinary path: nothing.

    `load` would have asked the engine about every empty form. This asks about
    a form with something in it, so opening `Uus teema` is the round trip it
    always was.
    """
    sign_in(page, base_url, MARTIN)
    asked = _draft_requests(page)
    create_form(page, base_url)
    _settle_suggestions(page)

    assert asked == [], f"an untouched create page asked anyway: {asked}"
    expect(page.locator(SIMILAR_SECTION)).to_have_count(0)


def test_a_refused_save_still_says_what_the_form_resembles(page, base_url):
    """A refusal re-renders this page with the answers still in it.

    The region is server-rendered empty there as everywhere, so before this it
    came back blank too — the same untruth as the Back, reached by a different
    route. `Valdkond` «Muu» ticked without naming it is the refusal used here,
    because `Pealkiri` carries the HTML5 `required` attribute and so never
    reaches the server empty.
    """
    sign_in(page, base_url, MARTIN)
    create_form(page, base_url)

    page.fill("#id_title", SIMILAR_SUBJECT)
    _settle_suggestions(page)
    open_valdkond(page)
    page.locator("#valdkond-muu").click()
    # The box `Muu` reveals is outside the menu, so the refusal it produces is
    # readable without opening anything (docs/adr/0094 §2.3).
    page.keyboard.press("Escape")

    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")
    _settle_suggestions(page)

    expect(page.locator("#id_title")).to_have_value(SIMILAR_SUBJECT)
    expect(page.locator(SIMILAR_SECTION)).to_be_visible()


# ---------------------------------------------------------------------------
# The creator is the Vastutaja (docs/adr/0150 §1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("persona", [MARTIN, SANDRA], ids=["martin", "sandra"])
def test_the_page_opens_with_whoever_files_it_as_vastutaja(page, base_url, persona):
    """Rendered chosen by the server — visible at once, and no script needed."""
    sign_in(page, base_url, persona)
    create_form(page, base_url)

    owner = page.locator('fieldset:has(input[name="owner"])').get_by_role(
        "radio", name=persona.short_name, exact=True
    )
    expect(owner).to_be_checked()
    assert page.locator('input[name="owner"]:checked').count() == 1


# ---------------------------------------------------------------------------
# Seo olemasoleva teemaga (docs/adr/0150 §3)
# ---------------------------------------------------------------------------


def _file(page, base_url, title: str) -> str:
    create_form(page, base_url)
    page.fill("#id_title", title)
    page.fill("#id_response_deadline", typed_date(21))
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_url(re.compile(r"/teemad/[0-9a-f-]{36}/$"))
    start_first_step(page)
    return page.url


def _search_related(page, term: str) -> None:
    box = page.locator("#seotud-teema-otsing")
    box.fill(term)
    page.wait_for_selector("#seotud-teema-tulemused [data-related-pick], #seotud-teema-tulemused p")


def test_a_teema_found_by_hand_is_linked_when_the_new_one_is_saved(page, base_url):
    """Search by title and by reference, choose, take back, choose again, save."""
    sign_in(page, base_url, MARTIN)
    earlier_title = unique_title("Käsitsi leitav varasem teema")
    earlier_url = _file(page, base_url, earlier_title)
    reference = (page.locator("#teemaviide").text_content() or "").strip()
    assert re.fullmatch(r"\d{4}_\d+", reference), reference

    create_form(page, base_url)
    block = page.locator("#seo-olemasoleva-teemaga")
    expect(block).to_be_visible()

    # By title — and Enter searches rather than filing the Teema.
    _search_related(page, earlier_title.split()[-1])
    page.locator("#seotud-teema-otsing").press("Enter")
    assert page.url.endswith("/teemad/uus/")
    pick = page.locator("#seotud-teema-tulemused").get_by_role(
        "button", name=f"Vali seotud teemaks: {earlier_title}"
    )
    expect(pick).to_be_visible()
    pick.click()
    chosen = page.locator("[data-related-chosen] li")
    expect(chosen).to_have_count(1)
    expect(chosen.first).to_contain_text(earlier_title)
    expect(chosen.first).to_contain_text(reference)

    # Taken back, then found again by its reference.
    chosen.first.get_by_role("button").click()
    expect(chosen).to_have_count(0)
    _search_related(page, reference)
    page.locator("#seotud-teema-tulemused [data-related-pick]").first.click()
    expect(chosen).to_have_count(1)

    page.fill("#id_title", unique_title("Käsitsi seotud uus teema"))
    page.fill("#id_response_deadline", typed_date(21))
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_url(re.compile(r"/teemad/[0-9a-f-]{36}/$"))
    assert page.url != earlier_url
    expect(page.locator("#seotud-materjalid")).to_contain_text(earlier_title)


def test_a_refused_save_keeps_the_teema_chosen_by_hand(page, base_url):
    sign_in(page, base_url, MARTIN)
    earlier_title = unique_title("Valik jääb alles")
    _file(page, base_url, earlier_title)

    create_form(page, base_url)
    _search_related(page, earlier_title.split()[-1])
    page.locator("#seotud-teema-tulemused [data-related-pick]").first.click()
    page.locator("form.createform").evaluate("form => form.noValidate = true")
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.locator(".field__error").first).to_be_visible()
    chosen = page.locator("[data-related-chosen] li")
    expect(chosen).to_have_count(1)
    expect(chosen.first).to_contain_text(earlier_title)

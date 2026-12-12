"""Õigusakt on Uus teema, measured in a browser.

The record a POST produces is `tests/test_oigusakt_field.py`'s. What only a
browser can settle is here: that the row is the last of the classification rows
and full width at four widths, that ticking `Muu` opens the box and
untick­ing it closes it again, that the keyboard reaches and toggles a chip, and
that the page still does not scroll sideways with one more wrapping row on it.

The acceptance criteria this file works from are §15 of
`docs/oigusakt-uus-teema-design.md`. Where a criterion is about markup rather
than geometry — "the row contains exactly one fieldset", "no `details`" — it is
asserted here anyway, because a criterion split across two suites is a criterion
that gets half-checked.

**Its two neighbours left the page.** §15 placed the row between Menetlusliik
and Adressaat; neither is a control on `Uus teema` any more (docs/adr/0090 §4,
§5), so the placement it asserts is the one that survived — Saatja, Valdkond,
Hetkeseis, Õigusakt, in that order, with Õigusakt last.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, sign_in

pytestmark = pytest.mark.e2e

CREATE_PATH = "/teemad/uus/"

#: Each field addressed through a control only it contains, so a chip or a
#: legend moving inside one of them does not rename it here.
INSTRUMENTS = 'fieldset.field:has(input[name="legal_instruments"])'
STAGE = 'fieldset.field:has(input[name="stage"])'

INSTRUMENTS_ROW = f".createform__row:has({INSTRUMENTS})"
STAGE_ROW = f".createform__row:has({STAGE})"

#: The `Muu` chips. There are two of them now — `Muu siseriiklik` and `Muu ELi
#: dokument` — and an id is unique, so the hook is the attribute they share
#: (docs/adr/0090 §3).
MUU_CHIP = f'{INSTRUMENTS} label[data-reveals="oigusakt-muu-tekst"]'
MUU_BOX = "#oigusakt-muu-tekst"


def _open(page, base_url, width: int = 1440) -> None:
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{base_url}{CREATE_PATH}")
    page.wait_for_load_state("networkidle")


def _box(page, selector: str) -> dict:
    box = page.locator(selector).first.bounding_box()
    assert box is not None, f"{selector} has no box"
    return box


# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------


def test_the_row_is_the_first_classification(page, base_url):
    """The approved placement, as vertical position rather than as source order.

    Õigusakt was the last classification (§15 criterion 2, docs/adr/0090 §7);
    since docs/adr/0130 §1 it is the first, above Valdkonnad and Hetkeseis,
    because it is what a lawyer knows first and what the Hetkeseis guidance
    reads. Measured rather than read off the DOM because a row can be a later
    sibling and still paint above, and where somebody reads it is the decision.
    """
    _open(page, base_url)

    stage = _box(page, STAGE_ROW)
    instruments = _box(page, INSTRUMENTS_ROW)

    assert instruments["y"] + instruments["height"] <= stage["y"] + 2, (
        "Õigusakt does not come before Hetkeseis"
    )
    # `Adressaat` stays gone; `Menetlusliik` is asked again, directly below
    # `Õigusakt` (docs/adr/0254).
    assert page.locator('[name="addressee_organisation"]').count() == 0
    track = _box(page, "#menetlusliik")
    assert instruments["y"] + instruments["height"] <= track["y"] + 2


def test_no_existing_row_was_rearranged_to_make_room(page, base_url):
    """§15 criterion 17, as far as a browser can state it.

    The classification rows read in the intended order: Saatja, Õigusakt,
    Hetkeseis, Valdkond (docs/adr/0130 §1 and its 2026-10-02 amendment, which
    amended docs/adr/0090 §7).
    What this cannot see — that no row was re-paired or re-tracked —
    `e2e/test_uus_teema_row_composition.py` owns.
    """
    _open(page, base_url)

    tops = [
        _box(page, f".createform__row:has({selector})")["y"]
        for selector in (
            'input[name="sender_name"]',
            'input[name="legal_instruments"]',
            'input[name="stage"]',
            'input[name="policy_areas"]',
        )
    ]
    assert tops == sorted(tops), f"the classification rows read out of order: {tops}"


@pytest.mark.parametrize("width", [1440, 1024, 768, 420])
def test_the_row_is_full_width_and_holds_one_field(page, base_url, width):
    """§15 criteria 3 and 4.

    Full width at every width because the row is a plain `.createform__row` and
    not a grid — which is a large part of why this placement was chosen: it has
    nothing to stack and no breakpoint of its own.
    """
    _open(page, base_url, width)

    row = _box(page, INSTRUMENTS_ROW)
    field = _box(page, INSTRUMENTS)

    assert abs(field["width"] - row["width"]) <= 2, (
        f"Õigusakt is {field['width']}px inside a {row['width']}px row at {width}px"
    )
    element = page.locator(INSTRUMENTS_ROW).first
    assert element.evaluate("node => node.children.length") == 1, (
        "the row shares itself with another field"
    )
    assert (
        element.evaluate(
            "node => node.classList.contains('createform__pair')"
            " || node.classList.contains('createform__trio')"
        )
        is False
    )


# ---------------------------------------------------------------------------
# The control
# ---------------------------------------------------------------------------


def test_the_control_is_one_answer_radio_chips(page, base_url):
    """§15 criteria 5 and 7, as the owner's decision of 2026-10-09 reshaped them.

    One `Õigusakt` per Teema (docs/adr/0070, amendment of 2026-10-09): radio
    chips with «Määramata» first — the shape `Hetkeseis` beside it already has —
    and none of the count and clear marks that said «this one holds several».
    """
    _open(page, base_url)

    field = page.locator(INSTRUMENTS)
    expect(field.locator("legend.field__label")).to_have_count(1)
    expect(field.locator("div.chiprow")).to_have_count(1)
    expect(field.locator('input[type="checkbox"]')).to_have_count(0)
    expect(field.locator("select")).to_have_count(0)
    expect(field.locator("details")).to_have_count(0)

    radios = field.locator('input[type="radio"]')
    assert radios.count() == 11, "the reviewed vocabulary and «Määramata» are not on the page"
    expect(field.locator('input[type="radio"][value=""]')).to_be_checked()
    expect(field.locator("span.field__count[data-chipcount-for]")).to_have_count(0)
    expect(field.locator("span.chip__clear")).to_have_count(0)

    stage = page.locator(STAGE)
    expect(stage.locator("span.field__count")).to_have_count(0)
    expect(stage.locator("span.chip__clear")).to_have_count(0)


def test_every_option_is_visible_at_rest_and_each_muu_is_last_in_its_group(page, base_url):
    """§15 criteria 6 and 8. No disclosure, nothing hidden, `Muu` at the end.

    Two `Muu` rows now, one per group, each last in its own: `Muu siseriiklik`
    closes the domestic six and `Muu ELi dokument` closes the European four
    (docs/adr/0090 §2, §3). «None of these» has to read after the kinds it is
    none of, which is what «last» was always about.
    """
    _open(page, base_url)

    chips = page.locator(f"{INSTRUMENTS} label.chip")
    total = chips.count()
    for index in range(total):
        expect(chips.nth(index)).to_be_visible()

    names = [chips.nth(index).inner_text().strip() for index in range(total)]
    # «Määramata» leads, then the vocabulary in its reviewed order.
    assert names[0] == "Määramata"
    assert names[-1] == "Muu ELi dokument"
    assert names[6] == "Muu siseriiklik"

    others = page.locator(f"{INSTRUMENTS} label.chip--other")
    expect(others).to_have_count(2)
    # Both reveal the one free-text box, which is why the hook is an attribute
    # rather than an id.
    expect(page.locator(MUU_CHIP)).to_have_count(2)


def test_one_choice_replaces_the_last_and_the_row_counts_nothing(page, base_url):
    """One `Õigusakt` since the owner's decision of 2026-10-09 (docs/adr/0070).

    The «3 valitud» count and the × marks belonged to several answers. A radio
    group needs neither: choosing a chip unchooses the last one, «Määramata»
    takes the answer back, and the chips never reorder themselves.
    """
    _open(page, base_url)

    chips = page.locator(f"{INSTRUMENTS} label.chip")

    def labels() -> list[str]:
        return [chips.nth(index).inner_text().strip() for index in range(chips.count())]

    before = labels()
    assert before[0] == "Määramata"
    expect(page.locator(f'{INSTRUMENTS} [data-chipcount-for="legal_instruments"]')).to_have_count(0)
    expect(page.locator(f"{INSTRUMENTS} .chip__clear")).to_have_count(0)
    expect(page.locator(INSTRUMENTS).get_by_role("radio", name="Määramata")).to_be_visible()

    chips.nth(1).click()
    chips.nth(2).click()
    checked = page.locator(f'{INSTRUMENTS} input[name="legal_instruments"]:checked')
    expect(checked).to_have_count(1)
    assert checked.evaluate("i => i.closest('label').innerText.trim()") == before[2]

    page.locator(f'{INSTRUMENTS} input[name="legal_instruments"][value=""]').check()
    expect(page.locator(f'{INSTRUMENTS} input[name="legal_instruments"][value=""]')).to_be_checked()

    assert labels() == before, "chips reordered themselves when they were chosen"


# ---------------------------------------------------------------------------
# Muu
# ---------------------------------------------------------------------------


def test_muu_reveals_and_hides_its_box(page, base_url):
    """§15 criterion 9."""
    _open(page, base_url)

    box = page.locator(MUU_BOX)
    expect(box).to_be_hidden()

    page.locator(MUU_CHIP).first.click()
    expect(box).to_be_visible()
    expect(box.locator("span.field__label")).to_have_text("Õigusakti liik")
    assert _box(page, MUU_BOX)["width"] <= 30 * 16 + 2, "the reveal is wider than 30rem"

    # The other `Muu` opens the same box — one answer at a time now, so
    # choosing it replaces the first and the box stays open (docs/adr/0090 §3).
    page.locator(MUU_CHIP).last.click()
    expect(box).to_be_visible()

    # Choosing any other instrument closes it — the group is listened to as a
    # whole, because a radio unticked by its neighbour fires no change of its
    # own — and so does «Määramata».
    page.get_by_role("radio", name="Seadus", exact=True).click()
    expect(box).to_be_hidden()
    page.locator(MUU_CHIP).first.click()
    expect(box).to_be_visible()
    page.locator(f'{INSTRUMENTS} input[type="radio"][value=""]').check()
    expect(box).to_be_hidden()


def test_the_reveal_sits_directly_under_the_chip_row(page, base_url):
    _open(page, base_url)
    page.locator(MUU_CHIP).first.click()

    chiprow = _box(page, f"{INSTRUMENTS} div.chiprow")
    reveal = _box(page, MUU_BOX)

    assert reveal["y"] >= chiprow["y"] + chiprow["height"] - 2
    assert reveal["x"] <= chiprow["x"] + 2, "the reveal is indented away from the row"


def test_a_refused_muu_save_comes_back_open_with_the_error_showing(page, base_url):
    """§15 criterion 14, and design §9's refused state.

    The whole point of rendering the reveal open on the server: the message
    saying why the save was refused is inside it.
    """
    _open(page, base_url)

    page.fill('input[name="title"]', "Refused Õigusakt")
    page.locator(MUU_CHIP).first.click()
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.locator(MUU_BOX)).to_be_visible()
    expect(page.locator(f"{MUU_BOX} span.field__error")).to_be_visible()
    expect(page.locator(f'{MUU_CHIP} input[type="radio"]').first).to_be_checked()


# ---------------------------------------------------------------------------
# Keyboard and focus
# ---------------------------------------------------------------------------


def test_the_keyboard_moves_the_one_answer_and_the_ring_is_visible(page, base_url):
    """§15 criteria 11 and 12, for a radio group.

    The group is one tab stop; the arrow keys move the answer along it, and the
    first arrow from «Määramata» chooses the first instrument.
    """
    _open(page, base_url)

    blank = page.locator(f'{INSTRUMENTS} input[type="radio"][value=""]')
    blank.focus()
    page.keyboard.press("ArrowRight")
    first = page.locator(f'{INSTRUMENTS} input[type="radio"]').nth(1)
    expect(first).to_be_checked()
    expect(blank).not_to_be_checked()
    page.keyboard.press("ArrowLeft")
    expect(blank).to_be_checked()
    page.keyboard.press("ArrowRight")

    outline = first.evaluate(
        "node => getComputedStyle(node.nextElementSibling).outlineStyle"
        " + ' ' + getComputedStyle(node.nextElementSibling).outlineWidth"
    )
    assert "none" not in outline, f"the focus ring is suppressed: {outline!r}"


def test_the_group_is_one_tab_stop(page, base_url):
    """§15 criterion 12, for a radio group: one stop, however many chips.

    The `×` marks this test used to hold to «no tab stop» went with the several
    answers they cleared (docs/adr/0070, amendment of 2026-10-09).
    """
    _open(page, base_url)

    expect(page.locator(f"{INSTRUMENTS} span.chip__clear")).to_have_count(0)
    page.locator(f'{INSTRUMENTS} input[type="radio"][value=""]').focus()
    page.keyboard.press("Tab")
    inside = page.evaluate(
        "() => !!document.activeElement.closest('fieldset')"
        " && document.activeElement.name === 'legal_instruments'"
    )
    assert not inside, "Tab stayed inside the Õigusakt group"


# ---------------------------------------------------------------------------
# Responsive
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [1440, 1024, 768, 420])
def test_the_chips_wrap_rather_than_truncate_or_scroll(page, base_url, width):
    """Labels stay whole at every width, and the row scrolls nowhere."""
    _open(page, base_url, width)

    row = page.locator(f"{INSTRUMENTS} div.chiprow")
    assert row.evaluate("node => getComputedStyle(node).flexWrap") == "wrap"
    assert row.evaluate("node => node.scrollWidth <= node.clientWidth + 1"), (
        f"the chip row scrolls sideways at {width}px"
    )

    chips = page.locator(f"{INSTRUMENTS} label.chip span.chip__name")
    for index in range(chips.count()):
        assert chips.nth(index).evaluate(
            "node => getComputedStyle(node).textOverflow !== 'ellipsis'"
            " && node.scrollWidth <= node.clientWidth + 1"
        ), f"a chip label is truncated at {width}px"


def test_no_disclosure_appears_or_disappears_with_width(page, base_url):
    """The field has no responsive disclosure at any width (design §11)."""
    for width in (1440, 1024, 768, 420):
        _open(page, base_url, width)
        expect(page.locator(f"{INSTRUMENTS} details")).to_have_count(0)
        expect(page.locator(f"{INSTRUMENTS} label.chip").first).to_be_visible()

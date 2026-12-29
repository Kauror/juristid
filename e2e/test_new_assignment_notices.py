"""«Uus asi» in a browser: it appears, it opens, and then it is gone.

The domain rules are proved against the database in
`tests/test_new_assignment_notices.py`. Three things only a real session can
answer, and all three are the point of the feature:

**It survives the hand-over.** Martin assigns; *Sandra* has to see it, in her
own session, on her own page — not in a queryset.

**It is where it was designed to be.** Above Märkmed, measured against the
rendered geometry rather than against the order of two tags in a template.

**It disappears.** Opening the Matter *from* the block is the acknowledgement,
and the whole section — heading included — goes with the last unread row.

Every scenario builds its own state through the ordinary «Uus teema» form, so
nothing here is seeded and the visual world is untouched: the notice exists
because a person in a browser assigned a Matter, which is exactly the trigger
under test (docs/adr/0051).
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, SANDRA, sign_in, sign_out, unique_title

pytestmark = pytest.mark.e2e

MY_WORK = "/minu-asjad/"

#: The rail sections, by the labels they carry for a screen reader. Read that
#: way rather than by CSS class because the accessible name is the contract the
#: page owes a keyboard user, and a class is not.
#: «Uus asi» rows live in the one «Teavitused» block since docs/adr/0198. The
#: block may also carry other notices from the shared database, so a row of
#: this file is selected by its type, inside the block.
TEAVITUSED = "section[aria-label='Teavitused']"
UUS_ASI = f"{TEAVITUSED} [data-inbox-type='assignment']"
MARKMED = "section[aria-label='Märkmed']"

#: The unread mark. A browser is the only place the last question about it can
#: be answered — a class in the HTML says nothing about whether the character
#: is actually red on the screen, and red was the whole request.
MARK = ".newasjarow__mark"


def _assign_new_matter(page, base_url: str, title: str, owner_short_name: str) -> str:
    """File a Teema through «Uus teema» and name who is to deal with it."""
    page.goto(f"{base_url}/teemad/uus/")
    page.wait_for_load_state("networkidle")
    page.fill("#id_title", title)
    owners = page.locator("fieldset").filter(has_text="Vastutaja").first
    owners.locator("label").filter(has_text=owner_short_name).first.click()
    page.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_url(re.compile(r"/teemad/[0-9a-f-]{36}/$"))
    return page.url


def _block(page):
    return page.locator(UUS_ASI)


def _rgb(computed: str) -> tuple[int, int, int]:
    """`rgb(178, 60, 44)` as three numbers. Every browser reports colour this
    way, whatever the stylesheet wrote."""
    numbers = re.findall(r"\d+", computed)
    assert len(numbers) >= 3, f"unreadable colour: {computed}"
    return tuple(int(value) for value in numbers[:3])  # type: ignore[return-value]


def _clear_the_block(page, base_url: str) -> None:
    """Open whatever is left in the block, until there is no block.

    The browser suite shares one database, so another scenario's hand-over may
    legitimately be sitting in the same person's queue. Emptying it is what lets
    this file assert *the section is gone* — the actual product rule — rather
    than the weaker "my row is gone".
    """
    for _ in range(20):
        page.goto(f"{base_url}{MY_WORK}")
        page.wait_for_load_state("networkidle")
        if not _block(page).count():
            return
        _block(page).first.locator("button").first.click()
        page.wait_for_load_state("networkidle")
    raise AssertionError("the Uus asi block never emptied")


def test_an_assigned_matter_appears_opens_and_disappears(page, base_url):
    """The whole loop, in two sessions.

    Martin files a Teema and puts Sandra's name on it. Sandra signs in, finds it
    above her notes, opens it from there, and comes back to a rail that no
    longer has the section on it at all.
    """
    title = "Brauserikatse: uus asi Sandrale"

    sign_in(page, base_url, MARTIN)
    matter_url = _assign_new_matter(page, base_url, title, SANDRA.short_name)
    sign_out(page, base_url)

    sign_in(page, base_url, SANDRA)

    # -- it is there, and it is above Märkmed ----------------------------
    expect(page.locator(TEAVITUSED)).to_have_count(1)
    expect(page.locator(TEAVITUSED).get_by_role("heading", name="Teavitused")).to_be_visible()
    # The title opens it; the tick beside it only reads it, so the title is asked for by class.
    row = _block(page).filter(has_text=title)
    opens = row.locator("button.newasjarow__title")
    expect(opens).to_be_visible()

    # -- and it is marked, in red, on the screen -------------------------
    #
    # The stylesheet says `var(--status-danger)`; only a browser can say what
    # that resolved to after the theme, the cascade and the hover rule beside
    # it had their turn. So the assertion is on the painted pixel colour:
    # dominantly red, and different from the title it sits in front of.
    mark = _block(page).locator(MARK).first
    expect(mark).to_be_visible()
    expect(mark).to_have_text("!")

    red, green, blue = _rgb(mark.evaluate("el => getComputedStyle(el).color"))
    assert red > green + 40 and red > blue + 40, f"the unread mark is not red: {red},{green},{blue}"
    assert mark.evaluate("el => getComputedStyle(el).color") != opens.evaluate(
        "el => getComputedStyle(el).color"
    ), "the mark is the same colour as the title"
    assert mark.get_attribute("aria-hidden") == "true"

    notices = page.locator(TEAVITUSED).bounding_box()
    notes = page.locator(MARKMED).bounding_box()
    assert notices is not None and notes is not None
    assert notices["y"] + notices["height"] <= notes["y"] + 1, (
        "Uus asi must sit above Märkmed on the rail"
    )

    # -- opening it from the block is what acknowledges it ---------------
    opens.click()
    page.wait_for_url(re.compile(r"/teemad/[0-9a-f-]{36}/$"))
    assert page.url == matter_url
    expect(page.locator(".matterhead__title")).to_contain_text(title)

    page.goto(f"{base_url}{MY_WORK}")
    page.wait_for_load_state("networkidle")
    expect(page.locator(f"{UUS_ASI} >> text={title}")).to_have_count(0)

    # -- and the section itself goes with the last unread row ------------
    _clear_the_block(page, base_url)
    page.goto(f"{base_url}{MY_WORK}")
    page.wait_for_load_state("networkidle")
    expect(_block(page)).to_have_count(0)
    # The mark is the notice being unread. Nothing was left behind to hide.
    expect(page.locator(MARK)).to_have_count(0)
    # The rail is still a rail: nothing was reserved for the absent block.
    expect(page.locator(MARKMED)).to_have_count(1)


def test_assigning_a_matter_to_yourself_notifies_nobody(page, base_url):
    """**Reversed by QA-022**, which this test used to assert the other way.

    Filing a Teema and naming yourself is the commonest act in the product, and
    the notice it wrote told a lawyer something they had just done. A block
    that is mostly one's own filing is a block nobody reads, so the hand-over
    it exists to announce stops being visible.

    `actor == owner` on the actor's own save now writes nothing. Read in a
    browser because the suppression has to hold for the real save path — the
    `Uus teema` form, posted by the person who will own the result.
    """
    title = unique_title("Brauserikatse: uus asi iseendale")

    sign_in(page, base_url, MARTIN)
    # Nothing of Martin's is waiting, so the absence below is this save's.
    _clear_the_block(page, base_url)
    _assign_new_matter(page, base_url, title, MARTIN.short_name)

    page.goto(f"{base_url}{MY_WORK}")
    page.wait_for_load_state("networkidle")

    expect(_block(page)).to_have_count(0)
    # The rail is still a rail: nothing was reserved for the absent block. That
    # the save itself happened is settled by `_assign_new_matter`, which does
    # not return until the browser is standing on the new Teema.
    expect(page.locator(MARKMED)).to_have_count(1)


def test_the_tick_takes_a_hand_over_out_of_the_block_in_place(page, base_url):
    """KO 29.12.2026: every notice has the tick; «Uus asi» had none. Read, and not opened."""
    title = unique_title("Brauserikatse: uus asi loetuks")
    sign_in(page, base_url, SANDRA)
    _assign_new_matter(page, base_url, title, MARTIN.short_name)

    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}{MY_WORK}")
    row = page.locator(UUS_ASI).filter(has_text=title)
    row.get_by_role("button", name=f"Märgi loetuks: {title}").click()

    expect(row).to_have_count(0)
    assert page.url.split("#")[0].endswith(MY_WORK)

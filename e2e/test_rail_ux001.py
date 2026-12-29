"""UX-001 (2026-11-25) in a browser: «Menetluse kulg» as one track with popovers.

`tests/test_rail_ux001.py` holds the read model and the markup. This holds what
only a rendered page shows:

* every dot sits on one line, and each item's segment ends exactly at the next
  dot's centre — at 1440, 1920 and 3440 px, with long and short text side by side;
* a description is not printed on the rail: an ⓘ after the date stands for it;
* the popover opens on hover and stays open while the pointer is inside it, opens
  on keyboard focus, opens on a tap, closes on Escape and a click elsewhere,
  stays inside the window, and ends with «Allikas»;
* no ✕ on the rail; `Muuda` lists the removals;
* on a phone the rail is a vertical list with no horizontal page overflow.

The Teema is planted for Martin through the product's services: the
`Riigikogus` phase, three expected commencements over several years (one with a
very long note) and two commencements, one with a published source address.
"""

from __future__ import annotations

import os
import subprocess
import sys
from itertools import pairwise

import pytest
from playwright.sync_api import expect

from e2e.conftest import MARTIN, REPOSITORY_ROOT, sign_in, unique_title

pytestmark = pytest.mark.e2e

_PLANT = "\n".join(
    [
        "import os",
        "from datetime import date, timedelta",
        "from django.utils import timezone",
        "from app.accounts.models import User",
        "from app.intelligence.enums import FactStatus, ImportantDateKind",
        "from app.intelligence.models import MatterEffectiveDate, MatterImportantDate",
        "from app.matters.models import Matter",
        "from app.matters.assignment_services import assign_matter",
        "from app.matters.closure_services import change_stage",
        "from app.matters.matter_create_services import create_matter",
        "from app.workflow.enums import DatePrecision, Track",
        "from app.workflow.models import StageVocabulary",
        "martin = User.objects.get(upn='martin@example.invalid')",
        "m = create_matter(title=os.environ['E2E_PREFIX'], actor=martin, data_class='TEST')",
        "assign_matter(matter=m, owner=martin, actor=martin)",
        "Matter.objects.filter(pk=m.pk).update(track=Track.DOMESTIC.value)",
        "m.refresh_from_db()",
        "change_stage(matter=m, stage=StageVocabulary.objects.get(key='parliament'), actor=martin)",
        "y = timezone.localdate().year",
        "long = 'Ministeeriumi seletuskirja kohaselt jõustub üldises korras ' * 8",
        "for when, note in ((date(y + 1, 1, 1), long), (date(y + 1, 7, 1), 'Osa hiljem'),"
        " (date(y + 2, 3, 1), 'Rakendusaktide järel')):",
        "    MatterImportantDate.objects.create(matter=m, title='Eeldatav jõustumine',"
        " kind=ImportantDateKind.ESTIMATED_COMMENCEMENT, date_value=when, period_end=when,"
        " date_precision=DatePrecision.EXACT, status=FactStatus.ACTIVE, note=note,"
        " created_by=martin)",
        "source = 'https://www.riigiteataja.ee/akt/000000000'",
        "for when, text, url in ((date(y + 3, 1, 1), 'põhiosa', source),"
        " (date(y + 3, 7, 1), 'osad sätted', '')):",
        "    MatterEffectiveDate.objects.create(matter=m, date_value=when, period_end=when,"
        " date_precision=DatePrecision.EXACT, description=text, source_url=url,"
        " status=FactStatus.ACTIVE, created_by=martin)",
        "for extra in range(int(os.environ.get('E2E_MORE', '0'))):",
        "    when = date(y + 1, 1, 1) + timedelta(days=21 * (extra + 1))",
        "    MatterImportantDate.objects.create(matter=m, title='Komisjoni istung',"
        " kind=ImportantDateKind.OTHER, date_value=when, period_end=when,"
        " date_precision=DatePrecision.EXACT, status=FactStatus.ACTIVE,"
        " note=f'Arutelu {extra}', created_by=martin)",
        "print(m.pk)",
    ]
)


def _plant(base_url: str, more: int = 0) -> str:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", "shell", "-c", _PLANT],
        cwd=REPOSITORY_ROOT,
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "E2E_PREFIX": unique_title("A2 menetluse kulg"),
            "E2E_MORE": str(more),
        },
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, "\n".join(["stdout:", result.stdout, "stderr:", result.stderr])
    pk = result.stdout.strip().splitlines()[-1]
    return f"{base_url}/teemad/{pk}/"


@pytest.fixture
def teema_url(base_url) -> str:
    return _plant(base_url)


@pytest.fixture
def long_teema_url(base_url) -> str:
    """The same Teema with twelve more watched dates: more than a 1440 row holds."""
    return _plant(base_url, more=12)


_GEOMETRY = """
() => Array.from(document.querySelectorAll('.tl-strip > .tl-step')).map((li) => {
  const dot = li.querySelector(':scope > .tl-step__dot').getBoundingClientRect();
  const box = li.getBoundingClientRect();
  const seg = getComputedStyle(li, '::before');
  return {
    dotX: dot.left + dot.width / 2,
    dotY: dot.top + dot.height / 2,
    left: box.left, right: box.right, top: box.top, bottom: box.bottom,
    segDisplay: seg.display,
    segLeft: parseFloat(seg.left), segRight: parseFloat(seg.right),
    segTop: parseFloat(seg.top), segBottom: parseFloat(seg.bottom),
  };
})
"""


def _open_teema(page, base_url, url, width, height=1000):
    page.set_viewport_size({"width": width, "height": height})
    sign_in(page, base_url, MARTIN)
    page.goto(url)
    expect(page.locator(".tl-strip > .tl-step").first).to_be_visible()


@pytest.mark.parametrize("width", [1440, 1920, 3440])
def test_one_track_every_dot_on_it_every_segment_meeting_the_next_dot(
    page, base_url, teema_url, width
):
    _open_teema(page, base_url, teema_url, width)
    items = page.evaluate(_GEOMETRY)
    assert len(items) >= 5

    first_y = items[0]["dotY"]
    for item in items:
        assert abs(item["dotY"] - first_y) <= 0.5, items
    for here, there in pairwise(items):
        start = here["left"] + here["segLeft"]
        end = here["right"] - here["segRight"]
        assert abs(start - here["dotX"]) <= 0.5
        assert abs(end - there["dotX"]) <= 0.5, (here, there)
    assert items[-1]["segDisplay"] == "none"
    # The strip scrolls itself, never the page.
    assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_a_description_is_an_icon_after_the_date_and_no_date_is_cut(page, base_url, teema_url):
    _open_teema(page, base_url, teema_url, 1440)
    summaries = page.locator(".tl-step__sum")
    # Three estimates with a note, and Jõustumine with its two described facts.
    expect(summaries).to_have_count(4)
    expect(summaries.locator(".uxicon")).to_have_count(4)
    for text in summaries.all_inner_texts():
        assert "Ministeeriumi" not in text and "põhiosa" not in text
    cut = page.evaluate(
        "() => Array.from(document.querySelectorAll('.tl-step__sum > span:not(.visually-hidden)'))"
        ".filter((n) => n.scrollWidth > n.clientWidth).length"
    )
    assert cut == 0


def test_hover_opens_the_popover_and_it_stays_while_the_pointer_is_inside(
    page, base_url, teema_url
):
    _open_teema(page, base_url, teema_url, 1440)
    item = page.locator(".tl-step--tip").filter(has_text="Eeldatav jõustumine").first
    tip = item.locator(".tl-tip")

    item.hover()
    expect(tip).to_be_visible()
    text = tip.inner_text()
    assert "Ministeeriumi seletuskirja" in text
    assert text.strip().splitlines()[-1].startswith("Allikas:")

    tip.hover()
    expect(tip).to_be_visible()
    box = tip.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= 1440

    page.mouse.move(5, 5)
    expect(tip).to_be_hidden()


def test_a_click_opens_it_escape_and_an_outside_click_close_it(page, base_url, teema_url):
    _open_teema(page, base_url, teema_url, 1440)
    page.mouse.move(0, 0)
    joustumine = page.locator(".tl-step--tip").filter(has_text="Jõustumine").last
    summary = joustumine.locator(".tl-step__sum")
    tip = joustumine.locator(".tl-tip")

    summary.click()
    expect(tip).to_be_visible()
    link = tip.get_by_role("link", name="riigiteataja.ee")
    expect(link).to_have_attribute("href", "https://www.riigiteataja.ee/akt/000000000")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    facts = tip.locator(".tl-tip__fact")
    expect(facts).to_have_count(2)
    expect(facts.nth(1)).not_to_contain_text("riigiteataja")

    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()

    summary.click()
    expect(tip).to_be_visible()
    page.mouse.click(5, 5)
    expect(tip).to_be_hidden()


def test_keyboard_focus_opens_it(page, base_url, teema_url):
    _open_teema(page, base_url, teema_url, 1440)
    summaries = page.locator(".tl-step__sum")
    summaries.first.focus()
    page.keyboard.press("Tab")
    expect(summaries.nth(1).locator("xpath=..").locator(".tl-tip")).to_be_visible()


def test_no_removal_on_the_rail_and_muuda_lists_them(page, base_url, teema_url):
    _open_teema(page, base_url, teema_url, 1440)
    expect(page.locator(".tl-strip .uxtl__remove")).to_have_count(0)

    page.locator("button.lprail__edit").click()
    removals = page.locator(".kulgform__removals")
    expect(removals).to_be_visible()
    expect(removals.locator(".uxtl__icon--remove")).to_have_count(3)


@pytest.mark.parametrize("width", [375, 320])
def test_a_phone_draws_a_vertical_track_with_no_page_overflow(page, base_url, teema_url, width):
    _open_teema(page, base_url, teema_url, width, 812)
    items = page.evaluate(_GEOMETRY)
    xs = {round(item["dotX"]) for item in items}
    assert len(xs) == 1, xs
    for here, there in pairwise(items):
        end = here["bottom"] - here["segBottom"]
        assert abs(end - there["dotY"]) <= 0.5, (here, there)
        assert there["dotY"] > here["dotY"]
    assert page.evaluate("document.documentElement.scrollWidth") <= width


#: The popover is placed by the `toggle` handler (static/js/ux.js `place`/`fit`), a task the
#: browser queues *after* the box is already open and visible. Until it runs the box sits at its
#: static position — x = the summary's left — which on a 375 px phone runs past the right edge
#: (CI run 46221020895: x=54, w=343). Wait for the placement the handler writes, not for
#: visibility (r99 QA: 0 overflows in 144 taps once placed, at 375 and 320 px, 20x CPU throttle).
_PLACED_BOX = """(el) => {
  if (!el.style.left) { return null; }
  const r = el.getBoundingClientRect();
  return {left: r.left, right: r.right, top: r.top, bottom: r.bottom,
          vw: document.documentElement.clientWidth, vh: window.innerHeight};
}"""


@pytest.mark.parametrize("width", [375, 320])
def test_a_tap_opens_the_popover_on_a_touch_screen(browser, base_url, teema_url, width):
    context = browser.new_context(
        viewport={"width": width, "height": 812}, has_touch=True, is_mobile=True
    )
    page = context.new_page()
    try:
        sign_in(page, base_url, MARTIN)
        page.goto(teema_url)
        summaries = page.locator(".tl-step__sum")
        assert summaries.count() >= 3
        for index in range(summaries.count()):
            summary = summaries.nth(index)
            summary.tap()
            tip = summary.locator("xpath=..").locator(".tl-tip")
            expect(tip).to_be_visible()
            page.wait_for_function("(el) => el.style.left !== ''", arg=tip.element_handle())
            box = tip.evaluate(_PLACED_BOX)
            assert box["left"] >= 0 and box["right"] <= box["vw"], (index, box)
            assert box["top"] >= 0 and box["bottom"] <= box["vh"], (index, box)
            summary.tap()  # a second tap closes it
            expect(tip).to_be_hidden()
    finally:
        context.close()


def _scroll_state(page) -> dict:
    return page.evaluate(
        """() => {
          const holder = document.querySelector('[data-tlscroll]');
          const strip = holder.querySelector('.tl-strip');
          return {
            left: holder.hasAttribute('data-more-left'),
            right: holder.hasAttribute('data-more-right'),
            prevHidden: holder.querySelector('[data-tlscroll-prev]').hidden,
            nextHidden: holder.querySelector('[data-tlscroll-next]').hidden,
            tabindex: strip.getAttribute('tabindex'),
            scrollLeft: strip.scrollLeft,
            overflow: strip.scrollWidth > strip.clientWidth + 1,
          };
        }"""
    )


def test_a_rail_that_fits_shows_no_overflow_controls(page, base_url, teema_url):
    _open_teema(page, base_url, teema_url, 1920)
    state = _scroll_state(page)
    assert not state["overflow"]
    assert state["prevHidden"] and state["nextHidden"]
    assert not state["left"] and not state["right"]
    assert state["tabindex"] is None


def test_a_long_rail_says_there_is_more_and_every_input_reaches_it(page, base_url, long_teema_url):
    _open_teema(page, base_url, long_teema_url, 1440)
    state = _scroll_state(page)
    assert state["overflow"], state
    assert state["right"] and not state["left"]
    assert not state["nextHidden"] and state["prevHidden"]
    assert state["tabindex"] == "0"

    # Pointer: › moves it, and ‹ appears.
    page.locator("[data-tlscroll-next]").click()
    page.wait_for_function("() => document.querySelector('.tl-strip').scrollLeft > 0")
    expect(page.locator("[data-tlscroll-prev]")).to_be_visible()

    # Keyboard: the strip is focusable and the arrow keys scroll it to its end.
    strip = page.locator(".tl-strip")
    strip.focus()
    for _ in range(120):
        page.keyboard.press("ArrowRight")
    page.wait_for_function(
        "() => { const s = document.querySelector('.tl-strip');"
        " return s.scrollLeft + s.clientWidth >= s.scrollWidth - 2; }"
    )
    expect(page.locator("[data-tlscroll-next]")).to_be_hidden()
    last = page.locator(".tl-strip > .tl-step").last
    box = last.bounding_box()
    holder = page.locator("[data-tlscroll]").bounding_box()
    assert box and holder and box["x"] + box["width"] <= holder["x"] + holder["width"] + 1
    # The page itself never scrolls sideways.
    assert page.evaluate("document.documentElement.scrollWidth") <= 1440


def test_the_popover_opens_at_its_words_not_at_the_far_edge(page, base_url, teema_url):
    _open_teema(page, base_url, teema_url, 3440, 1100)
    page.mouse.move(0, 0)
    summary = page.locator(".tl-step--tip .tl-step__sum").first
    summary.click()
    tip = summary.locator("xpath=..").locator(".tl-tip")
    expect(tip).to_be_visible()
    trigger = summary.bounding_box()
    panel = tip.bounding_box()
    assert trigger and panel
    # Start-aligned under the text that opened it (within the window margin).
    assert abs(panel["x"] - trigger["x"]) <= 9, (trigger, panel)
    assert (
        panel["y"] >= trigger["y"] + trigger["height"] - 1
        or panel["y"] + panel["height"] <= trigger["y"] + 1
    )


def test_escape_closes_a_popover_the_pointer_opened_wherever_focus_is(page, base_url, teema_url):
    """r93 production review UI-01 (WCAG 1.4.13): a popover opened by resting the
    mouse closed on Escape only when its step held keyboard focus, and a hover
    timer still pending after Escape reopened it (the old CI flake). The page's
    clock is Playwright's, so the 180 ms hover delay is stepped, never slept."""
    page.clock.install()
    _open_teema(page, base_url, teema_url, 1440)
    joustumine = page.locator(".tl-step--tip").filter(has_text="Jõustumine").last
    summary = joustumine.locator(".tl-step__sum")
    tip = joustumine.locator(".tl-tip")

    # Opened by the pointer alone, focus on the page: Escape closes it.
    page.mouse.move(0, 0)
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    summary.hover()
    page.clock.run_for(400)
    expect(tip).to_be_visible()
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    page.clock.run_for(400)
    expect(tip).to_be_hidden()

    # The race: hover, click and Escape before the hover's timer fires.
    page.mouse.move(0, 0)
    page.clock.run_for(400)
    summary.hover()
    summary.click()
    expect(tip).to_be_visible()
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    page.clock.run_for(400)
    expect(tip).to_be_hidden()

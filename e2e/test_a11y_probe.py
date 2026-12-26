"""WCAG 2.2 AA criteria the rest of the browser suite never measured (A11Y-15).

The r99 audit (2026-11-29, track A11Y) mapped the criteria the product relies
on against the browser suite and found these with no automated guard — which
is how each of them reached production:

* **1.4.10 Reflow** at 320 CSS px (a 1280 px screen at 400 %): the Statistika
  chart cards (A11Y-01) and `/arvamused/` (UX-04) scrolled sideways. The rest
  of the suite stops at 375 px.
* **1.4.3 Contrast** of placeholders (A11Y-03), which `test_theme_contrast`
  does not read — it reads text nodes and values — and the date format that
  lived only in a placeholder (3.3.2).
* **1.4.12 Text spacing**: the user style sheet WCAG names, on the working
  pages.
* **1.4.13 Content on hover**: a «Seis» bubble opened by the pointer stayed on
  Escape (A11Y-06).
* **2.1.1 / 3.2.4**: the Minu asjad row menu ignored Escape from inside
  (A11Y-05), and a reminder saved from it put focus at the top of the page
  (A11Y-16).
* **4.1.2 / 4.1.3**: «↑ Laadi üles» exposed no expanded state (A11Y-08) and the
  notes autosave was never announced (A11Y-07).
* **1.3.1**: data tables without a name (A11Y-13) and links inside an SVG
  that says it is a picture (A11Y-12).
* **Forced colours** (A11Y-14): the Statistika bars vanished.
* **2.5.8 Target size** is measured and *reported* for every control, and
  *enforced* for buttons (2026-12-19, owner's decision): every button and
  disclosure trigger is at least `--target-min` (24px), the same size
  everywhere. Inline links and the dense rows of Minu asjad and Osakond stay
  as they are — exempt in ways a geometric probe cannot judge — so those
  numbers still go to the report for a person to read.

**The restored Minu asjad and Osakond layout is not moved by any of this.**
The fixes are accessible names, ARIA state, focus and key handling there; the
one placeholder those pages paint empty — Minu asjad's own «Otsi tegevustest»
— keeps its colour, and `PLACEHOLDER_KEPT` says why.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from app.core.management.commands.seed_e2e_data import OPEN_TITLE
from e2e.conftest import (
    HEAD,
    SANDRA,
    choose_organisation,
    click_outside,
    create_matter,
    document_overflows,
    open_add_panel,
    open_matter,
    sign_in,
    unique_title,
)

pytestmark = pytest.mark.e2e

#: A 1280 px screen at 400 % zoom: the width WCAG 1.4.10 names.
REFLOW = {"width": 320, "height": 720}

#: `.chartgrid`'s cards, on every Statistika tab that draws them (A11Y-01).
STATISTIKA_CHART_PAGES = (
    "/statistika/teemad/",
    "/statistika/tegevus/",
    "/statistika/andmekvaliteet/",
)


def _overflowing(page) -> list[str]:
    """What sticks out past the window's right edge, for the failure message."""
    return page.evaluate(
        """() => {
          const view = document.documentElement.clientWidth;
          const found = [];
          for (const el of document.querySelectorAll('body *')) {
            const box = el.getBoundingClientRect();
            if (box.width && box.right > view + 1) {
              let clipped = false;
              for (let up = el.parentElement; up; up = up.parentElement) {
                const o = getComputedStyle(up).overflowX;
                if (o === 'auto' || o === 'scroll' || o === 'hidden') {
                  if (up.getBoundingClientRect().right <= view + 1) { clipped = true; break; }
                }
              }
              if (!clipped) found.push(el.tagName.toLowerCase() + '.' + [...el.classList].join('.')
                + ' right=' + Math.round(box.right));
            }
          }
          return found.slice(0, 8);
        }"""
    )


# ---------------------------------------------------------------------------
# 1.4.10 Reflow
# ---------------------------------------------------------------------------


def test_statistika_chart_cards_reflow_at_320px(page, base_url):
    sign_in(page, base_url, HEAD)
    page.set_viewport_size(REFLOW)
    failures = {}
    for path in STATISTIKA_CHART_PAGES:
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        assert page.locator(".chartgrid").count(), f"{path}: no chart grid drawn"
        if document_overflows(page):
            failures[path] = _overflowing(page)
    assert not failures, f"Statistika scrolls sideways at 320px: {failures}"


def _record_sent_opinion(page) -> None:
    """A `Koja arvamus` with its PDF, so `/arvamused/` draws a row with «Ava»."""
    open_add_panel(page, "arvamus-koja")
    form = page.locator("#arvamus-koja")
    form.locator("input[name=upload]").set_input_files(
        {"name": "koja_arvamus.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4 a11y"}
    )
    form.locator("[name=sent_on]").fill("2.11.2026")
    choose_organisation(page, "koja-adressaat")
    form.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_load_state("networkidle")


@pytest.mark.parametrize("width", [320, 375, 390, 768])
def test_arvamused_does_not_scroll_sideways_on_a_phone(page, base_url, width):
    """UX-04: the table scrolls inside its frame; the page itself never does.

    The audit measured 399 px of page at 320: the «Ava» link's hidden
    «avaneb uues aknas» note is `position: absolute` and, with no positioned
    ancestor inside the scrolling frame, it was placed at the table's far edge
    — outside the frame that clips the table.
    """
    sign_in(page, base_url, SANDRA)
    create_matter(page, base_url, unique_title("Arvamuste loend kitsal"))
    _record_sent_opinion(page)
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{base_url}/arvamused/")
    page.wait_for_load_state("networkidle")
    expect(page.locator("table").first).to_contain_text("koja_arvamus.pdf")
    assert not document_overflows(page), f"/arvamused/ at {width}px: {_overflowing(page)}"


# ---------------------------------------------------------------------------
# 1.4.3 placeholder contrast, 3.3.2 the date format
# ---------------------------------------------------------------------------

#: The ratio of each visible, empty field's placeholder against the field.
PLACEHOLDERS = r"""
(kept) => {
  const parse = (c) => {
    const m = c && c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const over = (top, bottom) => ({
    r: top.r * top.a + bottom.r * (1 - top.a),
    g: top.g * top.a + bottom.g * (1 - top.a),
    b: top.b * top.a + bottom.b * (1 - top.a), a: 1,
  });
  const lum = (c) => {
    const f = (v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const ratio = (a, b) => {
    const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
    return (x + 0.05) / (y + 0.05);
  };
  const ground = (element) => {
    const stack = [];
    for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
      const colour = parse(getComputedStyle(node).backgroundColor);
      if (colour && colour.a > 0) { stack.push(colour); if (colour.a >= 1) break; }
    }
    let colour = { r: 255, g: 255, b: 255, a: 1 };
    for (let i = stack.length - 1; i >= 0; i--) colour = over(stack[i], colour);
    return colour;
  };
  const failures = [];
  for (const field of document.querySelectorAll('input[placeholder], textarea[placeholder]')) {
    if (field.value || field.matches(kept)) continue;
    const box = field.getBoundingClientRect();
    if (!box.width || !box.height || getComputedStyle(field).visibility === 'hidden') continue;
    const style = getComputedStyle(field, '::placeholder');
    let ink = parse(style.color);
    const bg = ground(field);
    if (ink.a < 1) ink = over(ink, bg);
    const opacity = parseFloat(style.opacity);
    if (opacity < 1) ink = over({ ...ink, a: opacity }, bg);
    const value = ratio(ink, bg);
    if (value < 4.5) {
      failures.push((field.id || field.name || field.className) + ' ' + value.toFixed(2) + ':1');
    }
  }
  return failures;
}
"""

#: Minu asjad's «Otsi tegevustest» is drawn empty on the restored layout,
#: which its visual baselines hold pixel for pixel. Its placeholder keeps the
#: colour it has until the owner reopens that layout (A11Y-03, deferred for
#: this one field; decisions/PK-05).
PLACEHOLDER_KEPT = ".workfilter__input"

PLACEHOLDER_PAGES = (
    "/teemad/?olek=koik",
    "/teemad/uus/",
    "/minu-asjad/tahtajad/",
    "/minu-asjad/joustumised/",
    "/arvamused/",
)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_placeholder_meets_aa(page, base_url, theme):
    page.add_init_script(
        f"try {{ window.localStorage.setItem('juristid-theme', '{theme}') }} catch (e) {{}}"
    )
    sign_in(page, base_url, SANDRA)
    failing = {}
    for path in PLACEHOLDER_PAGES:
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        assert page.evaluate("() => document.documentElement.dataset.theme") == theme, path
        found = page.evaluate(PLACEHOLDERS, PLACEHOLDER_KEPT)
        if found:
            failing[path] = found
    assert not failing, f"{theme}: placeholders under 4.5:1: {failing}"


def test_the_date_format_is_said_outside_the_placeholder(page, base_url):
    """3.3.2: «pp.kk.aaaa» vanishes at the first digit; the description stays."""
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/uus/")
    for field in ("#id_received_date", "#id_response_deadline"):
        expect(page.locator(field)).to_have_accessible_description("Kuupäev kujul pp.kk.aaaa")
    page.locator("#id_received_date").fill("1")
    expect(page.locator("#id_received_date")).to_have_accessible_description(
        "Kuupäev kujul pp.kk.aaaa"
    )


# ---------------------------------------------------------------------------
# 1.4.12 Text spacing
# ---------------------------------------------------------------------------

#: The user style sheet 1.4.12 names, at its stated minimums.
TEXT_SPACING = """
* { line-height: 1.5 !important; letter-spacing: 0.12em !important;
    word-spacing: 0.16em !important; }
p { margin-bottom: 2em !important; }
"""


@pytest.mark.parametrize("path", ["/minu-asjad/", "/teemad/?olek=koik", "/statistika/teemad/"])
def test_text_spacing_does_not_push_the_page_sideways(page, base_url, path):
    sign_in(page, base_url, HEAD)
    page.goto(f"{base_url}{path}")
    page.wait_for_load_state("networkidle")
    page.add_style_tag(content=TEXT_SPACING)
    assert not document_overflows(page), f"{path} with 1.4.12 spacing: {_overflowing(page)}"


# ---------------------------------------------------------------------------
# 2.5.8 Target size — reported, not enforced
# ---------------------------------------------------------------------------

SMALL_TARGETS = r"""
() => {
  const small = [];
  const targets = document.querySelectorAll(
    'button, summary, [role=button], input:not([type=hidden]), select');
  for (const el of targets) {
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    if (box.width < 24 || box.height < 24) {
      small.push(el.tagName.toLowerCase() + '.' + [...el.classList].join('.')
        + ' ' + Math.round(box.width) + 'x' + Math.round(box.height));
    }
  }
  return small;
}
"""


def test_target_sizes_are_reported(page, base_url, record_property):
    """Undersized controls go to the report; spacing exemptions need a person."""
    sign_in(page, base_url, SANDRA)
    report = {}
    for path in ("/minu-asjad/", "/teemad/?olek=koik", "/minu-asjad/tahtajad/"):
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        report[path] = page.evaluate(SMALL_TARGETS)
    record_property("target_size_under_24px", report)
    assert set(report) == {"/minu-asjad/", "/teemad/?olek=koik", "/minu-asjad/tahtajad/"}


#: Buttons and disclosure triggers only: the controls the owner had brought to
#: one size. Not links, not form fields.
SMALL_BUTTONS = r"""
() => {
  const small = [];
  for (const el of document.querySelectorAll('button, summary, [role=button], .button')) {
    if (el.matches(EXEMPT)) continue;
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    if (box.width < 23.9 || box.height < 23.9) {
      small.push(el.tagName.toLowerCase() + '.' + [...el.classList].join('.')
        + ' ' + box.width.toFixed(1) + 'x' + box.height.toFixed(1));
    }
  }
  return small;
}
"""

#: Kept small on purpose: a skip-search button nobody sees, and Osakond's
#: day headings, which are rows of the dense layout the owner restored.
BUTTON_EXEMPT = ".visually-hidden, .uxdl__head"


def test_every_button_is_at_least_24px(page, base_url):
    """2.5.8: one minimum for every button and trigger (`--target-min`)."""
    sign_in(page, base_url, SANDRA)
    teema = open_matter(page, base_url, OPEN_TITLE)
    found = {}
    for path in (
        "/minu-asjad/",
        "/minu-asjad/statistika/",
        "/minu-asjad/statistika/arvud/",
        "/minu-asjad/tahtajad/",
        "/osakond/",
        "/teemad/?olek=koik",
        teema,
    ):
        page.goto(path if path.startswith("http") else f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        small = page.evaluate(SMALL_BUTTONS.replace("EXEMPT", repr(BUTTON_EXEMPT)))
        if small:
            found[path] = small
    assert found == {}


# ---------------------------------------------------------------------------
# 1.4.13 Content on hover, keyboard
# ---------------------------------------------------------------------------


def test_escape_hides_a_seis_bubble_the_pointer_opened(page, base_url):
    """A11Y-06: dismissible without moving the pointer or the focus."""
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    item = page.locator("[data-seishelp]").first
    tip = item.locator(".seis__tip")
    click_outside(page)
    item.hover()
    expect(tip).to_be_visible()
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    # Moving away and back shows it again: Escape is not a permanent setting.
    page.mouse.move(0, 0)
    item.hover()
    expect(tip).to_be_visible()


def test_escape_from_inside_the_row_menu_closes_it(page, base_url):
    """A11Y-05: Escape from an item, not only from the ⋯ trigger."""
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    menu = page.locator("details.rowmenu").first
    trigger = menu.locator("> summary")
    trigger.focus()
    trigger.press("Enter")
    expect(menu).to_have_js_property("open", True)
    page.keyboard.press("Tab")
    focused_inside = page.evaluate(
        "() => !!document.activeElement.closest('details.rowmenu[open] .rowmenu__menu')"
    )
    assert focused_inside, "Tab did not reach the first item of the open menu"
    page.keyboard.press("Escape")
    expect(menu).to_have_js_property("open", False)
    expect(trigger).to_be_focused()


def test_a_reminder_saved_from_a_row_returns_focus_to_that_row(page, base_url):
    """A11Y-16: the full-page answer lands back on the row, not on `<body>`."""
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    row = page.locator(".workrow2:has(details.rowmenu__remind)").first
    key = row.get_attribute("data-row-key")
    assert key, "a Minu asjad row carries no data-row-key"
    menu = row.locator("details.rowmenu")
    menu.locator("> summary").focus()
    menu.locator("> summary").press("Enter")
    remind = row.locator("details.rowmenu__remind")
    remind.locator("> summary").focus()
    remind.locator("> summary").press("Enter")
    expect(remind).to_have_js_property("open", True)
    form = remind.locator("form.remindform")
    # A day counted from today: a fixed one passes, is refused, and the refusal
    # returns to the same row, so the test would go on with nothing saved.
    remind_on = date.today() + timedelta(days=7)
    form.locator("input[name=remind_on]").fill(f"{remind_on:%d.%m.%Y}")
    form.locator("input[name=note]").fill("Fookus tagasi reale")
    with page.expect_navigation():
        form.locator("input[name=note]").press("Enter")
    page.wait_for_load_state("networkidle")
    expect(page.locator(".messages")).to_contain_text("Meeldetuletus lisatud")
    expect(page.locator(f'.workrow2[data-row-key="{key}"] .rowmenu__trigger')).to_be_focused()


# ---------------------------------------------------------------------------
# 4.1.2 / 4.1.3 Name, role, value; status messages
# ---------------------------------------------------------------------------


def _open_dokumendid(page, base_url: str) -> None:
    page.goto(f"{base_url}/teemad/?olek=koik&q={OPEN_TITLE.split()[0]}")
    link = page.get_by_role("link", name=OPEN_TITLE, exact=False).first
    page.goto(f"{base_url}{link.get_attribute('href')}dokumendid/")
    page.wait_for_load_state("networkidle")


def test_the_upload_disclosure_says_whether_it_is_open(page, base_url):
    """A11Y-08: aria-expanded follows the panel, aria-controls names it."""
    sign_in(page, base_url, SANDRA)
    _open_dokumendid(page, base_url)
    button = page.locator('button[data-reveals="lae-dokument"]').first
    expect(button).to_have_attribute("aria-controls", "lae-dokument")
    expect(button).to_have_attribute("aria-expanded", "false")
    button.focus()
    button.press("Enter")
    expect(page.locator("#lae-dokument")).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")


def test_the_notes_autosave_is_announced(page, base_url):
    """A11Y-07: «Salvestatud HH:mm» arrives inside a live region that stays."""
    sign_in(page, base_url, SANDRA)
    create_matter(page, base_url, unique_title("Märkmete teade"))
    status = page.locator("[role=status]:has(#teema-markme-seis)")
    expect(status).to_have_count(1)
    page.locator("#teema-markmed textarea").fill("Ekraanilugeja kuuleb salvestust")
    expect(status).to_contain_text("Salvestatud", timeout=10_000)


# ---------------------------------------------------------------------------
# 1.3.1 Tables and charts
# ---------------------------------------------------------------------------

UNNAMED_TABLES = r"""
(selector) => [...document.querySelectorAll(selector)]
  .filter((t) => !(t.querySelector(':scope > caption') || t.getAttribute('aria-label')
                   || t.getAttribute('aria-labelledby')))
  .map((t) => t.className)
"""


def test_the_data_tables_carry_a_name(page, base_url):
    """A11Y-13: a table list in a screen reader names every table it shows."""
    sign_in(page, base_url, SANDRA)
    checks = {
        "/teemad/?olek=koik": "table.table--register",
        "/minu-asjad/tahtajad/": "table.mydates__table",
        "/minu-asjad/joustumised/": "table.mydates__table",
    }
    unnamed = {}
    for path, selector in checks.items():
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        assert page.locator(selector).count(), f"{path}: no {selector}"
        found = page.evaluate(UNNAMED_TABLES, selector)
        if found:
            unnamed[path] = found
    _open_dokumendid(page, base_url)
    found = page.evaluate(UNNAMED_TABLES, "table.doctable")
    if found:
        unnamed["dokumendid"] = found
    assert not unnamed, f"tables without a name: {unnamed}"


def test_no_link_sits_inside_a_picture(page, base_url):
    """A11Y-12: children of role=img are presentational; the trend links are not."""
    sign_in(page, base_url, HEAD)
    page.goto(f"{base_url}/statistika/teemad/")
    page.wait_for_load_state("networkidle")
    assert page.locator("svg.trend").count(), "no trend drawn"
    trapped = page.evaluate(
        "() => document.querySelectorAll('[role=img] a[href], [role=img] [tabindex]').length"
    )
    assert trapped == 0, f"{trapped} focusable elements inside role=img"


def test_the_statistika_bars_survive_forced_colours(page, base_url):
    """A11Y-14: a Windows contrast theme keeps the bars, not empty baselines."""
    sign_in(page, base_url, HEAD)
    page.emulate_media(forced_colors="active")
    page.goto(f"{base_url}/statistika/")
    page.wait_for_load_state("networkidle")
    painted = page.evaluate(
        """() => {
          const canvas = getComputedStyle(document.body).backgroundColor;
          return [...document.querySelectorAll('.statcol__segment')]
            .filter((s) => s.getBoundingClientRect().height >= 2)
            .map((s) => getComputedStyle(s).backgroundColor !== canvas);
        }"""
    )
    assert painted, "no Statistika bar drawn"
    assert all(painted), f"{painted.count(False)} of {len(painted)} bars vanish in forced colours"

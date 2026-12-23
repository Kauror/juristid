"""The four text sizes reach the text that matters, and Tavaline is unchanged (docs/adr/0221).

B2 moved the type scale through tokens; ~110 rules still named a fixed pixel
size and so ignored the reader's choice — chips, status labels, timeline
labels, the deadline list, menus. The corrections round (25.11.2026) turned
the user-facing ones into the same tokens, each written so that at Tavaline it
computes to exactly the pixels it had (icons and glyphs drawn inside a fixed
circle keep theirs; the inventory is in the workstream's report).

For each surface the coordinator named — buttons, form labels, filter chips,
status labels, the stage popover, timeline labels, navigation, table text —
one representative element is measured at Väike, Tavaline, Suur and Väga suur,
on a desktop (1440) and a phone (375):

* at Tavaline it is exactly its frozen size (no default page moved);
* no size is under 12 px (owner, 22.12.2026), and above that floor the sizes
  grow, smallest to largest;
* on the phone, no size makes the page scroll sideways; on the desktop the
  register's date cells never run into the next column.
"""

from __future__ import annotations

import pytest

from e2e.conftest import HEAD, SANDRA, Persona, document_overflows, sign_in

pytestmark = pytest.mark.e2e

KEY = "juristid-text-size"
#: Smallest to largest; ``None`` is Tavaline (no key at all).
SIZES = ("vaike", None, "suur", "vaga-suur")

#: The smallest text anywhere, in pixels (owner, 22.12.2026).
FLOOR = 12.0

#: The first Teema in the register, whichever the seed made first.
TEEMA = "teema"

#: (persona, page, [(surface, selector, Tavaline size)]). The Tavaline sizes are
#: what these elements computed before the conversion, read on the seeded data.
SURFACES: list[tuple[Persona, str, list[tuple[str, str, str]]]] = [
    (
        SANDRA,
        "/teemad/",
        [
            ("header button", ".topbar__cta", "12.5px"),
            ("filter chip", ".uxchip", "12px"),
            ("filter trigger", ".filterpanel__trigger", "12px"),
            ("table text", "td.table__title", "13px"),
            ("table header", "th.table__title", "12px"),
            ("navigation", ".topnav__link", "13px"),
        ],
    ),
    (
        SANDRA,
        "/haldus/",
        [
            ("Haldus navigation", ".haldusnav__link", "13px"),
            ("navigation group", ".haldusnav__grouplabel", "12px"),
            ("status label", ".statechip", "12px"),
        ],
    ),
    (
        SANDRA,
        "/teemad/uus/",
        [
            ("form label", "label.field__label", "12px"),
            ("choice chip", ".chip__name", "12px"),
        ],
    ),
    (
        SANDRA,
        TEEMA,
        [
            ("tab", ".tabs__tab", "13px"),
            ("rail label", ".railcard__label", "12px"),
            ("meta label", ".metaline__label", "12.5px"),
            ("stage popover option", ".stagepick__option", "13.5px"),
            ("timeline date", ".uxtl__msdate", "12px"),
            ("timeline text", ".uxtl__mswhat", "13px"),
            ("timeline count", ".uxtl__count", "12px"),
            ("small button", "button.button--tiny", "12px"),
        ],
    ),
    (
        HEAD,
        "/osakond/",
        [
            ("timeline kind label", ".uxtl__kind", "12px"),
            ("row status meaning", ".interrow__meaning", "12px"),
            ("section tab", ".topband .tabs__tab", "13px"),
            ("feed filter", ".feedfilter__item", "12px"),
        ],
    ),
]


def _choose(page, size: str | None) -> None:
    if size is None:
        page.evaluate(f"() => window.localStorage.removeItem('{KEY}')")
    else:
        page.evaluate(f"() => window.localStorage.setItem('{KEY}', '{size}')")


def _teema_path(page, base_url: str) -> str:
    page.goto(f"{base_url}/teemad/")
    href = page.locator("a.table__titlelink").first.get_attribute("href")
    assert href, "the seeded register lists a Teema"
    return href


def _px(page, selector: str) -> float:
    element = page.locator(selector).first
    assert element.count(), f"{selector} is on the page"
    value = element.evaluate("e => getComputedStyle(e).fontSize")
    assert value.endswith("px"), value
    return float(value[:-2])


@pytest.mark.parametrize("width", [1440, 375])
@pytest.mark.parametrize(
    "persona, path, surfaces", SURFACES, ids=[f"{p.display_name}{path}" for p, path, _ in SURFACES]
)
def test_each_surface_scales_with_the_text_size(page, base_url, width, persona, path, surfaces):
    page.set_viewport_size({"width": width, "height": 900})
    sign_in(page, base_url, persona)
    address = _teema_path(page, base_url) if path == TEEMA else path

    measured: dict[str, list[float]] = {name: [] for name, _selector, _px_value in surfaces}
    for size in SIZES:
        _choose(page, size)
        page.goto(f"{base_url}{address}")
        page.wait_for_load_state("networkidle")
        assert page.evaluate("() => document.documentElement.getAttribute('data-text-size')") == (
            size
        )
        for name, selector, tavaline in surfaces:
            value = _px(page, selector)
            measured[name].append(value)
            if size is None:
                assert value == float(tavaline[:-2]), (name, selector, value, tavaline)
        if width < 900:
            assert not document_overflows(page), (address, size)
        elif path == "/teemad/":
            # The register's date cells grow with the type and never run into the next column.
            spilling = page.evaluate(
                "() => Array.from(document.querySelectorAll("
                "'.table--register td.table__date, .table--register td.table__lastactivity'))"
                ".filter(c => c.scrollWidth > c.clientWidth + 1).map(c => c.textContent.trim())"
            )
            assert not spilling, (size, spilling)
    _choose(page, None)

    for name, values in measured.items():
        assert values == sorted(values) and values[0] >= FLOOR, (name, values)
        above = [value for value in values if value > FLOOR]
        assert len(set(above)) == len(above) and above, (name, values)


#: `templates/components/pagination.html` as it stands on page 50 of 100, the
#: widest it gets. Written out because the seeded world fills only a few pages.
MANY_PAGES = """
<nav class="pagination" aria-label="Lehed" data-many-pages>
  <a class="pagination__step" href="#">‹</a>
  <ol class="pagination__pages">{}</ol>
  <a class="pagination__step" href="#">›</a>
  <span class="pagination__status">Leht 50 / 100 <span class="muted">(1200 teemat)</span></span>
</nav>
""".format(
    "".join(
        f"<li><a class='pagination__page' href='#'>{number}</a></li>"
        if number
        else "<li><span class='pagination__gap'>…</span></li>"
        for number in (1, 2, 0, 47, 48, 49, 50, 51, 52, 53, 0, 99, 100)
    )
)


@pytest.mark.parametrize("path", ["/teemad/", "/arvamused/"])
def test_many_page_numbers_fit_the_smallest_phone_at_the_largest_text(page, base_url, path):
    page.set_viewport_size({"width": 320, "height": 800})
    sign_in(page, base_url, SANDRA)
    _choose(page, "vaga-suur")
    page.goto(f"{base_url}{path}")
    page.wait_for_load_state("networkidle")

    page.evaluate(
        "html => document.querySelector('main .page').insertAdjacentHTML('beforeend', html)",
        MANY_PAGES,
    )

    assert not document_overflows(page), path
    past = page.locator("[data-many-pages] *").evaluate_all(
        "all => all.filter(e => e.getBoundingClientRect().right > innerWidth + 1).length"
    )
    assert past == 0

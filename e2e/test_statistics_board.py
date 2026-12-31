"""«Minu statistika töölaud» in a browser (docs/adr/0281).

What a tile shows and whose it is are proved in `tests/test_statistics_board.py`. Here: a
block is added and named, the tiles stand without gaps or overlaps at every width, a change
keeps the keyboard where it was, and everything is there after a reload.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from e2e.conftest import SANDRA, close_disclosure, open_disclosure, sign_in

pytestmark = pytest.mark.e2e

BOARD = "/minu-asjad/statistika/"
EDIT = f"{BOARD}?muuda=1"
BLOCKS = (
    "Välja saadetud arvamused kuude lõikes",
    "Teemad adressaadi järgi",
    "Teemad menetlusliigi järgi",
    "Saadetud arvamused eelmise aasta sama ajaga",
)

#: Every pair of tiles that overlaps, and the page's own width against the window's.
MEASURE = """() => {
  const boxes = [...document.querySelectorAll('.board__tile')].map(e => e.getBoundingClientRect());
  let overlaps = 0;
  boxes.forEach((a, i) => boxes.slice(i + 1).forEach(b => {
    if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1
        && b.top < a.bottom - 1) overlaps += 1;
  }));
  const lefts = new Set(boxes.map(b => Math.round(b.left)));
  return {overlaps, columns: lefts.size,
          sideways: document.documentElement.scrollWidth - window.innerWidth};
}"""

#: The same once the tiles stand in so many columns, or after two seconds.
SETTLED = f"""async (columns) => {{
  let found;
  for (let frame = 0; frame < 120; frame += 1) {{
    await new Promise(requestAnimationFrame);
    found = ({MEASURE})();
    if (found.columns === columns && !found.overlaps) break;
  }}
  return found;
}}"""


def _tile(page, name: str):
    heading = page.get_by_role("heading", name=name, exact=True)
    return page.locator("[data-board-tile]").filter(has=heading)


def _names(page) -> list[str]:
    return page.locator(".board__title").all_inner_texts()


def _loaded(page) -> None:
    count = page.locator("[data-board-tile]").count()
    expect(page.locator(".board__foot")).to_have_count(count)


@pytest.fixture
def board(page, base_url):
    """Sandra's board with four blocks, and empty again afterwards for the next test."""
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    for name in BLOCKS:
        page.locator("summary", has_text="Lisa plokk").click()
        page.locator(".board__additem", has_text=name).first.click()
        page.wait_for_load_state()
        expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    page.goto(f"{base_url}{EDIT}")
    _loaded(page)
    yield page
    _clear(page, base_url)


def _clear(page, base_url: str) -> None:
    page.goto(f"{base_url}{BOARD}")
    token = page.locator('input[name="csrfmiddlewaretoken"]').first.input_value()
    for button in page.locator('[data-board-act="eemalda"]').all():
        page.request.post(
            f"{base_url}{button.get_attribute('formaction')}",
            form={"csrfmiddlewaretoken": token},
            headers={"X-CSRFToken": token, "Referer": page.url},
        )
    page.goto(f"{base_url}{BOARD}")
    expect(page.get_by_text("Töölaual ei ole veel midagi.")).to_be_visible()


def _add_with_the_pen(page, name: str) -> None:
    """The small pen on a block opens «Lisa enda statistika lauale»; pressing that adds it."""
    form = page.locator(f'form[data-board-label="{name}"]')
    page.locator("[data-board-pen]").filter(has=form).locator("summary").click()
    form.get_by_role("button", name="Lisa enda statistika lauale", exact=True).click()


def test_a_block_goes_to_the_board_from_its_own_page(page, base_url):
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    page.goto(f"{base_url}/statistika/")
    _add_with_the_pen(page, BLOCKS[0])
    link = page.get_by_role("link", name=re.compile(f"^Töölaual.*{BLOCKS[0]}$"))
    expect(link).to_be_focused()
    link.click()
    page.wait_for_url(re.compile(re.escape(BOARD)))
    assert _names(page) == [BLOCKS[0]]
    _clear(page, base_url)


def test_a_new_tile_opens_its_name_and_any_name_can_change(board):
    page = board
    page.locator("summary", has_text="Lisa plokk").click()
    page.locator(".board__additem", has_text="Teemad hetkeseisu järgi").click()
    field = page.locator('.board__rename[open] input[name="nimi"]')
    expect(field).to_be_focused()
    page.keyboard.type("Hetkeseisud")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Hetkeseisud", exact=True)).to_be_visible()

    pencil = _tile(page, BLOCKS[1]).locator(".board__rename > summary")
    pencil.focus()
    page.keyboard.press("Enter")
    page.keyboard.type("ei jää")
    page.keyboard.press("Escape")
    expect(pencil).to_be_focused()
    page.reload()
    assert _names(page) == [*BLOCKS, "Hetkeseisud"]


def test_a_tile_moves_and_widens_and_stays_so(board):
    page = board
    tile = _tile(page, BLOCKS[1])
    menu = tile.locator(".board__menu > summary")
    menu.focus()
    page.keyboard.press("Enter")
    tile.get_by_role("button", name="Liiguta ettepoole").press("Enter")
    expect(page.locator(".board__title").first).to_have_text(BLOCKS[1])
    expect(menu).to_be_focused()

    menu.press("Enter")
    expect(tile.get_by_role("button", name="Liiguta ettepoole")).to_be_disabled()
    tile.get_by_role("button", name="3/3").click()
    expect(tile.get_by_role("button", name="3/3")).to_have_attribute("aria-pressed", "true")
    page.reload()
    _loaded(page)
    assert _names(page)[:2] == [BLOCKS[1], BLOCKS[0]]
    expect(_tile(page, BLOCKS[1])).to_have_attribute("data-width", "3")


@pytest.mark.parametrize(("width", "columns"), [(1440, 3), (1000, 2), (390, 1)])
def test_tiles_neither_overlap_nor_widen_the_page(board, width, columns):
    page = board
    page.set_viewport_size({"width": width, "height": 900})
    page.reload()
    _loaded(page)
    page.wait_for_function(f"({MEASURE})().overlaps === 0")
    found = page.evaluate(MEASURE)
    assert found["columns"] == columns
    assert found["sideways"] <= 0


def test_the_tiles_follow_a_window_made_narrower_and_wider(board):
    """No reload in between, as when a phone is turned."""
    page = board
    page.wait_for_load_state("networkidle")
    for width, columns in ((1440, 3), (1000, 2), (390, 1), (1000, 2), (1440, 3)):
        page.set_viewport_size({"width": width, "height": 900})
        found = page.evaluate(SETTLED, columns)
        assert (found["columns"], found["overlaps"]) == (columns, 0), width
        assert found["sideways"] <= 0


def test_a_tiles_view_is_kept_for_the_tile(board):
    page = board
    tile = _tile(page, BLOCKS[0])
    with page.expect_response(re.compile(r"/vaade/$")) as saved:
        tile.get_by_role("button", name="Tabel").click()
    assert saved.value.status == 204
    page.reload()
    _loaded(page)
    button = _tile(page, BLOCKS[0]).get_by_role("button", name="Tabel")
    expect(button).to_have_attribute("aria-pressed", "true")


def test_removing_the_last_tile_leaves_the_empty_board(board):
    page = board
    for _ in BLOCKS:
        page.locator(".board__menu > summary").first.click()
        before = page.locator("[data-board-tile]").count()
        page.get_by_role("button", name="Eemalda töölaualt").first.click()
        expect(page.locator("[data-board-tile]")).to_have_count(before - 1)
    expect(page.get_by_text("Töölaual ei ole veel midagi.")).to_be_visible()


@pytest.mark.parametrize("failure", ["server", "connection"])
def test_a_tile_that_fails_says_so_and_can_be_asked_again(board, failure):
    page = board
    body = _tile(page, BLOCKS[1]).locator(".board__body")
    address = f"**{body.get_attribute('hx-get')}"
    page.route(
        address,
        lambda route: route.fulfill(status=500) if failure == "server" else route.abort(),
    )
    page.reload()
    again = body.get_by_role("button", name="Proovi uuesti.")
    expect(again).to_be_visible()
    expect(body).to_contain_text("Sisu laadimine ebaõnnestus.")
    # The tiles queued after it have loaded.
    expect(page.locator(".board__foot")).to_have_count(len(BLOCKS) - 1)

    again.evaluate("e => e.setAttribute('data-pressed', '')")
    again.click()  # still failing: once that is known, a new button is there to press again
    expect(again).not_to_have_attribute("data-pressed", "")
    expect(again).to_be_focused()
    page.unroute(address)
    again.click()
    _loaded(page)
    expect(_tile(page, BLOCKS[1]).locator(".board__menu > summary")).to_be_focused()


def test_a_tile_without_an_answer_does_not_hold_up_the_others(board, base_url):
    page = board
    body = _tile(page, BLOCKS[0]).locator(".board__body")
    page.route(f"**{body.get_attribute('hx-get')}", lambda route: None)  # never answered

    def hurry(route):
        answer = route.fetch()
        html = answer.text()
        assert '"timeout": 15000' in html
        route.fulfill(response=answer, body=html.replace('"timeout": 15000', '"timeout": 300'))

    page.route(f"{base_url}{EDIT}", hurry, times=1)
    page.reload()
    expect(body.get_by_role("button", name="Proovi uuesti.")).to_be_visible()
    expect(page.locator(".board__foot")).to_have_count(len(BLOCKS) - 1)


def test_a_saved_change_is_never_sent_twice(board):
    """The server moves the tile and its answer is lost: the page is read again, not re-sent."""
    page = board
    sent = []

    def lose(route):
        sent.append(route.fetch(max_redirects=0).status)
        route.abort()

    page.route("**/koht/", lose)
    tile = _tile(page, BLOCKS[0])
    tile.locator(".board__menu > summary").click()
    with page.expect_navigation():
        tile.get_by_role("button", name="Liiguta tahapoole").click()
    _loaded(page)
    assert sent == [204]
    assert _names(page) == [BLOCKS[1], BLOCKS[0], *BLOCKS[2:]]


def test_a_tile_taken_off_in_another_window_leaves_this_one_too(board, base_url):
    """The change is refused as unknown: the board is read again, and no error page opens."""
    page = board
    other = page.context.new_page()
    other.goto(f"{base_url}{EDIT}")
    _loaded(other)
    tile = _tile(other, BLOCKS[0])
    tile.locator(".board__menu > summary").click()
    tile.get_by_role("button", name="Eemalda töölaualt").click()
    expect(other.locator("[data-board-tile]")).to_have_count(len(BLOCKS) - 1)
    other.close()

    here = _tile(page, BLOCKS[0])
    here.locator(".board__menu > summary").click()
    with page.expect_navigation():
        here.get_by_role("button", name="Liiguta tahapoole").click()
    _loaded(page)
    assert page.url.endswith(EDIT) and _names(page) == [*BLOCKS[1:]]


#: The figures shown over the columns, and whether they stand apart, once the page has settled.
FIGURES_APART = """async () => {
  const drawn = [...document.querySelectorAll('[data-board] .statcols')];
  const columns = drawn.find(e => e.offsetParent);
  let boxes;
  for (let frame = 0; frame < 120; frame += 1) {
    await new Promise(requestAnimationFrame);
    boxes = [...columns.querySelectorAll('.statcol__value')]
      .filter(e => e.style.visibility !== 'hidden')
      .map(e => { const r = document.createRange(); r.selectNodeContents(e);
                  return r.getBoundingClientRect(); });
    if (boxes.every((b, i) => !i || b.left >= boxes[i - 1].right)) return [boxes.length, true];
  }
  return [boxes.length, false];
}"""


def test_the_figures_over_many_columns_do_not_run_together(board):
    page = board
    bar = page.get_by_role("navigation", name="Periood")
    bar.get_by_role("button", name="Viimased 5 aastat").click()
    _loaded(page)
    page.locator("[data-board] .statcols .statcol__value").first.evaluate(
        "e => e.closest('.statcols').querySelectorAll('.statcol__value')"
        ".forEach(v => { v.textContent = '188'; })"
    )
    page.set_viewport_size({"width": 390, "height": 900})
    shown, apart = page.evaluate(FIGURES_APART)
    assert apart and shown > 5


def test_a_page_that_cannot_follow_a_saved_change_is_read_again(board):
    page = board
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.url.endswith("/koht/") else None)
    tile = _tile(page, BLOCKS[0])
    tile.evaluate("e => { e.after = () => { throw new Error('x'); }; e.before = e.after; }")
    tile.locator(".board__menu > summary").click()
    with page.expect_navigation():
        tile.get_by_role("button", name="Liiguta tahapoole").click()
    _loaded(page)
    assert len(sent) == 1
    assert _names(page) == [BLOCKS[1], BLOCKS[0], *BLOCKS[2:]]


def test_a_figure_of_minu_statistika_goes_to_the_board(page, base_url):
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    page.goto(f"{base_url}/minu-asjad/statistika/arvud/")
    _add_with_the_pen(page, "Tähtaja ületanud")
    link = page.get_by_role("link", name=re.compile("^Töölaual.*Tähtaja ületanud$"))
    expect(link).to_be_focused()
    link.click()
    _loaded(page)
    tile = _tile(page, "Tähtaja ületanud")
    expect(tile.locator(".board__foot")).to_contain_text("Hetkeseis")
    value = tile.locator(".metric__value").inner_text()
    tile.locator(".metric__value").click()
    card = page.locator('.mystats__card[data-figure="ule-tahtaja"]')
    expect(card.locator(".mystats__value")).to_have_text(value)
    _clear(page, base_url)


def test_suggestions_are_added_hidden_and_brought_back(page, base_url):
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    _bring_back(page)
    hints = page.locator("[data-board-hint]")
    count = hints.count()
    assert count >= 7
    first = hints.first
    expect(first.get_by_role("heading")).to_have_text("Minu saadetud arvamused")
    expect(first.locator(".boardhints__number")).to_be_visible()

    first.get_by_role("button", name="Peida").click()
    expect(hints).to_have_count(count - 1)
    expect(hints.first.get_by_role("button", name="Peida")).to_be_focused()
    hints.first.get_by_role("button", name="Lisa").click()
    expect(page.get_by_role("heading", name="Minu lõpetatud teemad", exact=True)).to_have_count(1)
    page.reload()
    expect(hints).to_have_count(count - 2)

    _bring_back(page)
    expect(hints).to_have_count(count - 1)  # the added one stands on the board
    while hints.count():
        left = hints.count()
        hints.first.get_by_role("button", name="Peida").click()
        expect(hints).to_have_count(left - 1)
    expect(page.locator("[data-board-hints]")).to_have_count(0)
    _bring_back(page)
    expect(hints).to_have_count(count - 1)
    _clear(page, base_url)


def test_the_suggestions_figures_come_last_and_only_to_an_open_row(page, base_url):
    sign_in(page, base_url, SANDRA)
    _clear(page, base_url)
    _bring_back(page)
    for _ in range(2):
        with page.expect_navigation():
            page.locator("[data-board-hint]").first.get_by_role("button", name="Lisa").click()
        page.wait_for_load_state("networkidle")
    # Both are figures of her own, so one answer brings the two.
    asked: list[str] = []
    page.on(
        "request",
        lambda request: (
            asked.append("soovitused" if "/soovitused/" in request.url else "plokk")
            if "/toolaud/" in request.url and request.headers.get("hx-request")
            else None
        ),
    )
    figure = page.locator("[data-board-hint]").first.locator(".boardhints__number")
    page.goto(f"{base_url}{EDIT}")
    expect(figure).to_be_visible()
    assert asked == ["plokk", "soovitused"]

    row = page.locator("#board-hints")
    with page.expect_response(lambda response: response.request.method == "POST"):
        close_disclosure(row)  # the fold is remembered
    asked.clear()
    page.reload()
    page.wait_for_load_state("networkidle")
    assert asked == ["plokk"]
    with page.expect_response(lambda response: response.request.method == "POST"):
        open_disclosure(row)
    expect(figure).to_be_visible()
    assert asked == ["plokk", "soovitused"]
    _clear(page, base_url)


def test_the_pen_shows_the_settings_and_puts_them_away(board, base_url):
    page = board
    page.goto(f"{base_url}{BOARD}")
    _loaded(page)
    settings = page.locator(".board__setting")
    assert settings.count() >= 3 * len(BLOCKS)
    expect(settings.filter(visible=True)).to_have_count(0)
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    page.get_by_role("link", name="Muuda töölauda").press("Enter")
    done = page.get_by_role("link", name="Valmis")
    expect(done).to_be_focused()
    place = page.locator("[data-board]").bounding_box()
    expect(page.locator(".boardhints__number").first).to_be_visible()
    assert page.locator("[data-board]").bounding_box() == place, "the figures move nothing"
    expect(page.locator(".board__menu > summary").first).to_be_visible()
    assert [url for url in asked if "/plokk/" in url] == [], "the tiles are not read again"
    page.reload()  # it stays as it was
    done.click()
    expect(page.get_by_role("link", name="Muuda töölauda")).to_be_focused()
    expect(settings.filter(visible=True)).to_have_count(0)
    assert page.url.endswith(BOARD)


def _drag(page, tile, onto, *, drop: bool = True) -> None:
    page.wait_for_load_state("networkidle")  # nothing arrives that could move the grip
    grip = tile.locator("[data-board-grip]").bounding_box()
    page.mouse.move(grip["x"] + 8, grip["y"] + 8)
    page.mouse.down()
    box = onto.bounding_box()
    page.mouse.move(box["x"] + 40, box["y"] + 40, steps=8)
    expect(page.locator(".board__slot")).to_be_visible()
    if drop:
        page.mouse.up()
    else:
        page.keyboard.press("Escape")
        page.mouse.up()
    expect(page.locator(".board__slot")).to_have_count(0)


def test_a_tile_is_dragged_to_another_place(board, base_url):
    page = board
    page.set_viewport_size({"width": 1440, "height": 1600})
    first, second = _tile(page, BLOCKS[0]), _tile(page, BLOCKS[1])
    _drag(page, second, first, drop=False)
    assert _names(page) == list(BLOCKS)
    with page.expect_response(re.compile(r"/koht/$")) as saved:
        _drag(page, second, first)
    assert saved.value.status == 204
    moved = [BLOCKS[1], BLOCKS[0], *BLOCKS[2:]]
    assert _names(page) == moved
    page.wait_for_function(f"({MEASURE})().overlaps === 0")
    page.goto(f"{base_url}{BOARD}")
    _loaded(page)
    assert _names(page) == moved


def test_a_tile_is_dragged_with_text_selected_and_the_page_left_at_once(board, base_url):
    """The browser does not drag the selection instead, and the move is saved on the way out."""
    page = board
    page.set_viewport_size({"width": 1440, "height": 1600})
    page.wait_for_load_state("networkidle")
    page.evaluate("() => getSelection().selectAllChildren(document.querySelector('[data-board]'))")
    _drag(page, _tile(page, BLOCKS[1]), _tile(page, BLOCKS[0]))
    page.goto(f"{base_url}{BOARD}")
    _loaded(page)
    page.reload()
    assert _names(page) == [BLOCKS[1], BLOCKS[0], *BLOCKS[2:]]


def test_a_tile_let_go_out_of_sight_is_not_carried_on(board):
    """No `pointerup` reaches the page: the next move, with no button down, puts it back."""
    page = board
    page.set_viewport_size({"width": 1440, "height": 1600})
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.url.endswith("/koht/") else None)
    page.evaluate(
        "() => window.addEventListener('pointerup', e => e.stopImmediatePropagation(), true)"
    )
    page.wait_for_load_state("networkidle")
    grip = _tile(page, BLOCKS[1]).locator("[data-board-grip]").bounding_box()
    for early in (True, False):  # let go before it moved, and while it was carried
        page.mouse.move(grip["x"] + 8, grip["y"] + 8)
        page.mouse.down()
        if not early:
            page.mouse.move(grip["x"] - 200, grip["y"] + 40, steps=4)
            expect(page.locator(".board__slot")).to_be_visible()
        page.mouse.up()
        page.mouse.move(grip["x"] - 260, grip["y"] + 60, steps=4)
        expect(page.locator(".board__slot, .board__tile--held")).to_have_count(0)
    assert _names(page) == list(BLOCKS) and sent == []


def test_two_quick_moves_are_saved_in_their_order(board, base_url):
    page = board
    page.set_viewport_size({"width": 1440, "height": 1600})
    held = []
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.url.endswith("/koht/") else None)
    page.route("**/koht/", lambda route: route.continue_() if held else held.append(route))
    first, second, third = (_tile(page, name) for name in BLOCKS[:3])
    _drag(page, second, first)
    _drag(page, third, second)
    shown = _names(page)
    assert len(sent) == 1, "the second waits for the first one's answer"
    with page.expect_response(lambda r: r.url.endswith("/koht/") and r.request != held[0].request):
        held[0].continue_()
    page.wait_for_load_state("networkidle")
    page.goto(f"{base_url}{BOARD}")
    _loaded(page)
    assert _names(page) == shown == [BLOCKS[2], BLOCKS[1], BLOCKS[0], BLOCKS[3]]


def _bring_back(page) -> None:
    again = page.locator(".board__again")
    if again.get_attribute("hidden") is not None:
        return
    page.locator("summary", has_text="Lisa plokk").click()
    with page.expect_navigation():
        again.click()

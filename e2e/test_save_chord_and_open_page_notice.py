"""Two things a page does by itself: `Ctrl+Enter`, and asking who else is here."""

from __future__ import annotations

import pytest

from e2e.conftest import SANDRA, create_matter, sign_in, unique_title

pytestmark = pytest.mark.e2e

#: A form as «Lisa meeldetuletus» on a Riigikogu invitation draws it, with
#: ``{buttons}`` after its text box. The browser server runs with that
#: monitoring off, so its own form is never on a page here.
FORM = """buttons => {
  const holder = document.createElement("details");
  holder.open = true;
  holder.innerHTML = '<form id="proov" method="post" action="/"><input name="markus">' +
    buttons + "</form>";
  document.querySelector("main").prepend(holder);
  holder.querySelector("form").addEventListener("submit", event => {
    event.preventDefault();
    window.__sent = event.submitter ? event.submitter.value : "";
  });
}"""


@pytest.mark.parametrize(
    ("buttons", "sent"),
    [
        ('<button type="submit" name="otsus" value="meeldetuletus">Lisa</button>', "meeldetuletus"),
        (
            '<button type="submit" name="otsus" value="jah">Jah</button>'
            '<button type="submit" name="otsus" value="ei">Ei</button>',
            "",
        ),
    ],
)
def test_the_save_chord_sends_the_forms_one_named_button(page, base_url, buttons, sent):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/")
    page.evaluate(FORM, buttons)
    page.locator("#proov input").fill("Helista komisjoni")
    page.keyboard.press("Control+Enter")
    assert page.evaluate("window.__sent") == sent


def test_the_page_stops_asking_who_is_here_after_sign_out(page, base_url):
    sign_in(page, base_url, SANDRA)
    page.clock.install()
    create_matter(page, base_url, unique_title("Kes on siin"))
    page.wait_for_load_state("networkidle")
    address = page.locator("[data-also-open]").get_attribute("data-also-open")
    asked: list[str] = []
    page.on(
        "request",
        lambda request: asked.append(request.url) if request.url == base_url + address else None,
    )
    with page.expect_response(lambda r: r.url == base_url + address):
        page.clock.fast_forward(31_000)
    page.context.clear_cookies(name="sessionid")
    page.evaluate(
        """address => {
          const real = window.fetch;
          window.__settled = 0;
          window.fetch = (url, options) => {
            const sent = real(url, options);
            if (url === address) {
              const settled = () => { Promise.resolve().then(() => { window.__settled += 1; }); };
              sent.then(settled, settled);
            }
            return sent;
          };
        }""",
        address,
    )
    page.clock.fast_forward(31_000)
    page.wait_for_function("() => window.__settled === 1", polling=50)
    before = len(asked)
    for _ in range(3):
        page.clock.fast_forward(31_000)
    page.wait_for_load_state("networkidle")
    assert len(asked) == before

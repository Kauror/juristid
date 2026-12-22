"""«Uus teema» asks before a half-filled form is left (owner, 2026-12-14).

The page is one draft until `Salvesta` creates the Teema, and nothing keeps it
(docs/adr/0107 §2). So leaving it — the menu, `Loobu`, Back — with something
typed, ticked or staged asks the browser's own «leave this page?» question
first (`holdsUnsavedPage`, static/js/app.js). A clean page, and the save
itself, ask nothing.
"""

from __future__ import annotations

from playwright.sync_api import expect

from e2e.conftest import SANDRA, accept_leave_prompts, sign_in
from e2e.titles import unique_title


def _dialogs(page) -> list[str]:
    """Record every dialog's type and answer «stay»."""
    seen: list[str] = []

    def answer(dialog):
        seen.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", answer)
    page._stay_answer = answer
    return seen


def _stop_staying(page) -> None:
    page.remove_listener("dialog", page._stay_answer)


def _open_create(page, base_url: str) -> str:
    url = f"{base_url}/teemad/uus/"
    page.goto(url)
    expect(page.locator("form[data-leave-guard]")).to_be_visible()
    return url


def _press_loobu(page) -> None:
    page.locator("form.createform").get_by_role("link", name="Tühista", exact=True).click()


def test_a_clean_form_leaves_without_asking(page, base_url):
    sign_in(page, base_url, SANDRA)
    _open_create(page, base_url)
    seen = _dialogs(page)
    _press_loobu(page)
    page.wait_for_url(f"{base_url}/teemad/")
    assert seen == []


def test_a_typed_title_asks_before_leaving_and_the_save_does_not(page, base_url):
    sign_in(page, base_url, SANDRA)
    url = _open_create(page, base_url)
    title = unique_title("Pooleli uus teema")
    page.locator("#id_title").fill(title)
    seen = _dialogs(page)

    _press_loobu(page)
    page.wait_for_timeout(500)
    assert seen == ["beforeunload"]
    assert page.url == url
    expect(page.locator("#id_title")).to_have_value(title)

    # Saving is not leaving: no question, and the Teema is there.
    page.locator("form.createform").get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_url(lambda u: "/teemad/uus/" not in u)
    expect(page.get_by_role("heading", level=1)).to_contain_text(title)
    assert seen == ["beforeunload"]

    _stop_staying(page)


def test_a_refused_save_still_asks_before_leaving(page, base_url):
    """A refusal draws every answer back as the default, so «changed» sees
    nothing — but no Teema was created, and the title is still unsaved."""
    sign_in(page, base_url, SANDRA)
    _open_create(page, base_url)
    page.locator("#id_title").fill(unique_title("Keeldutud uus teema"))
    page.locator("#id_received_date").fill("31.12.2099")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/teemad/uus/")
    ) as answer:
        page.locator("form.createform").get_by_role("button", name="Salvesta", exact=True).click()
    assert answer.value.status == 400
    expect(page.locator("form[data-leave-guard][data-draft-refused]")).to_be_visible()
    url = page.url
    seen = _dialogs(page)

    _press_loobu(page)
    page.wait_for_timeout(500)
    assert seen == ["beforeunload"]
    assert page.url == url

    # Answering «leave» leaves.
    _stop_staying(page)
    accept_leave_prompts(page)
    _press_loobu(page)
    page.wait_for_url(f"{base_url}/teemad/")


def test_a_reload_keeps_the_typed_text_and_a_new_visit_does_not(page, base_url):
    sign_in(page, base_url, SANDRA)
    url = _open_create(page, base_url)
    title = unique_title("Uuesti laaditud teema")
    page.locator("#id_title").fill(title)
    page.on("dialog", lambda dialog: dialog.accept())

    page.reload()
    expect(page.locator("#id_title")).to_have_value(title)

    page.goto(f"{base_url}/teemad/")
    page.goto(url)
    expect(page.locator("#id_title")).to_have_value("")


def test_an_empty_title_is_asked_for_in_estonian(page, base_url):
    sign_in(page, base_url, SANDRA)
    _open_create(page, base_url)
    title = page.locator("#id_title")
    message = "el => { el.form.requestSubmit(); return el.validationMessage; }"
    assert title.evaluate(message) == "Kirjuta pealkiri."
    title.fill("Nüüd on pealkiri")
    assert title.evaluate("el => el.validationMessage") == ""

"""«Muuda teemat»: an unsaved change asks first, and the way back to the list stays.

Owner, 2.1.2027, two of the four small ideas taken from Lovable, with a third
held here as well: a text box that grows with its text. The server halves are
tests/test_uus_teema_leave_guard.py and tests/test_navigation_qol.py.
"""

from __future__ import annotations

import re

from playwright.sync_api import expect

from e2e.conftest import SANDRA, create_matter, sign_in
from e2e.titles import unique_title


def _edit_link(page):
    return page.get_by_role("link", name="Muuda teemat", exact=True).first


def _dialogs(page) -> list[str]:
    seen: list[str] = []

    def stay(dialog):
        seen.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", stay)
    return seen


def test_an_untouched_edit_page_leaves_and_a_changed_one_asks(page, base_url):
    sign_in(page, base_url, SANDRA)
    url = create_matter(page, base_url, unique_title("Pooleli muudatus"))
    page.goto(f"{url}muuda/")
    page.wait_for_load_state("networkidle")
    seen = _dialogs(page)
    cancel = page.locator("form.createform").get_by_role("link", name="Tühista", exact=True)

    cancel.click()
    page.wait_for_url(url)
    assert seen == []

    page.goto(f"{url}muuda/")
    page.wait_for_load_state("networkidle")
    changed = unique_title("Muudetud pealkiri")
    page.locator("#id_title").fill(changed)
    cancel.click(no_wait_after=True)
    expect(page.locator("#id_title")).to_have_value(changed)
    assert seen == ["beforeunload"]
    assert page.url == f"{url}muuda/"

    # Saving is not leaving.
    page.locator("form.createform").get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_url(url)
    expect(page.get_by_role("heading", level=1)).to_contain_text(changed)
    assert seen == ["beforeunload"]


def test_the_list_is_still_offered_after_cancelling_and_after_saving(page, base_url):
    sign_in(page, base_url, SANDRA)
    title = unique_title("Tagasi pärast muutmist")
    create_matter(page, base_url, title)
    page.goto(f"{base_url}/teemad/?q=muutmist")
    page.wait_for_load_state("networkidle")
    list_url = page.url
    page.locator("#teemad-tulemused").get_by_role("link", name=title).first.click()
    page.wait_for_url(re.compile(r"/teemad/[0-9a-f-]{36}/$"))
    detail = page.url
    back = page.get_by_role("link", name="← Tagasi tulemustesse")
    form = page.locator("form.createform")

    _edit_link(page).click()
    page.wait_for_url(re.compile(r"/muuda/"))
    form.get_by_role("link", name="Tühista", exact=True).click()
    page.wait_for_url(detail)
    assert base_url + back.get_attribute("href") == list_url

    _edit_link(page).click()
    page.wait_for_url(re.compile(r"/muuda/"))
    page.locator("#id_brief_summary").fill("Uus kokkuvõte.")
    form.get_by_role("button", name="Salvesta", exact=True).click()
    page.wait_for_url(detail)
    assert base_url + back.get_attribute("href") == list_url


def test_a_text_box_grows_with_its_text_and_stops_before_the_window_ends(page, base_url):
    sign_in(page, base_url, SANDRA)
    page.goto(f"{create_matter(page, base_url, unique_title('Pikk kokkuvõte'))}muuda/")
    box = page.locator("#id_brief_summary")
    height = "el => el.getBoundingClientRect().height"
    before = box.evaluate(height)

    box.fill("Üks lühike rida.")
    assert box.evaluate(height) == before

    box.fill("\n".join(f"Rida {n}" for n in range(12)))
    assert box.evaluate(height) > before
    assert box.evaluate("el => el.scrollHeight <= el.clientHeight")

    box.fill("\n".join(f"Rida {n}" for n in range(200)))
    assert box.evaluate("el => el.offsetHeight <= Math.round(window.innerHeight * 0.6)")

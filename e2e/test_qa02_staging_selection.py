"""QA-02 review A3: Uus teema's staging never lets go of a file without a word.

Staging sends only what can be taken and keeps the rest in the file input,
rebuilt through `DataTransfer` (static/js/app.js). Four ordinary paths, and the
one where that rebuild is not possible: there the input is still emptied —
what staging took must not be posted twice by `Loo teema` — and every file it
did not take is named beside the control for choosing again.

The per-file ceiling is lowered in the page (the body's data attribute that
static/js/ux.js reads), so a «too large» file is a few hundred bytes. Every
file is synthetic.
"""

from __future__ import annotations

from playwright.sync_api import expect

from e2e.conftest import MARTIN, sign_in

#: `DataTransfer` stops working once the selection has landed: Playwright's own
#: file setter still needs it, the page's rebuild after staging does not get it.
BREAK_REBUILD = """() => {
  const Real = window.DataTransfer;
  let broken = false;
  window.DataTransfer = function () {
    if (broken) { throw new Error('ei saa'); }
    return new Real();
  };
  document.getElementById('id_files').addEventListener('change', () => { broken = true; }, true);
}"""
PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"
CEILING = 400
STAGED = "#intake-failid .dropzone__file"
REFUSAL = "[data-upload-refusal]"
DROPPED = "[data-upload-dropped]"


def _pdf(name: str, size: int = 0) -> dict:
    body = PDF + b"%" + b" " * max(0, size - len(PDF) - 1) if size else PDF
    return {"name": name, "mimeType": "application/pdf", "buffer": body}


def _open(page, base_url: str) -> None:
    sign_in(page, base_url, MARTIN)
    page.goto(f"{base_url}/teemad/uus/")
    page.wait_for_load_state("networkidle")
    page.evaluate(f"document.body.dataset.uploadMaxFileBytes = '{CEILING}'")


def _held(page) -> list[str]:
    return page.locator("#id_files").evaluate("input => Array.from(input.files, (f) => f.name)")


def test_a_mixed_selection_stages_the_valid_file_and_keeps_the_rejected_one(page, base_url):
    _open(page, base_url)

    page.locator("#id_files").set_input_files([_pdf("QA sobiv.pdf"), _pdf("QA suur.pdf", 2000)])

    expect(page.locator(STAGED)).to_have_count(1)
    expect(page.locator(STAGED)).to_contain_text("QA sobiv.pdf")
    expect(page.locator(REFUSAL)).to_contain_text("QA suur.pdf")
    assert _held(page) == ["QA suur.pdf"]


def test_removing_the_rejected_file_leaves_the_staged_one(page, base_url):
    _open(page, base_url)
    page.locator("#id_files").set_input_files([_pdf("QA sobiv.pdf"), _pdf("QA suur.pdf", 2000)])
    expect(page.locator(REFUSAL)).to_contain_text("QA suur.pdf")

    page.locator(REFUSAL).get_by_role("button", name="Eemalda liiga suur fail QA suur.pdf").click()

    expect(page.locator(REFUSAL)).to_have_count(0)
    expect(page.locator(STAGED)).to_have_count(1)
    assert _held(page) == []


def test_a_staged_file_followed_by_another_selection_keeps_both(page, base_url):
    _open(page, base_url)

    page.locator("#id_files").set_input_files([_pdf("QA esimene.pdf")])
    expect(page.locator(STAGED)).to_have_count(1)
    page.locator("#id_files").set_input_files([_pdf("QA teine.pdf")])

    expect(page.locator(STAGED)).to_have_count(2)
    expect(page.locator("#intake-failid")).to_contain_text("QA esimene.pdf")
    expect(page.locator("#intake-failid")).to_contain_text("QA teine.pdf")
    assert _held(page) == []


def test_a_failed_request_keeps_the_files_for_the_save(page, base_url):
    _open(page, base_url)
    page.route(lambda url: "/teemad/uus/failid/" in url, lambda route: route.abort())

    page.locator("#id_files").set_input_files([_pdf("QA katkenud.pdf")])

    # The browser's own list comes back once staging has failed: it is what
    # `Loo teema` will now receive.
    expect(page.locator(".uploadqueue__row", has_text="QA katkenud.pdf")).to_be_visible()
    expect(page.locator(STAGED)).to_have_count(0)
    assert _held(page) == ["QA katkenud.pdf"]
    expect(page.locator(DROPPED)).to_have_count(0)


def test_when_the_selection_cannot_be_rebuilt_the_unsent_file_is_named(page, base_url):
    _open(page, base_url)
    # A browser that cannot build a FileList: staging still works, the rebuild
    # of what is left does not.
    page.evaluate(BREAK_REBUILD)

    page.locator("#id_files").set_input_files([_pdf("QA sobiv.pdf"), _pdf("QA suur.pdf", 2000)])

    expect(page.locator(STAGED)).to_have_count(1)
    expect(page.locator(DROPPED)).to_be_visible()
    expect(page.locator(DROPPED)).to_contain_text("QA suur.pdf")
    expect(page.locator(DROPPED)).to_contain_text("vali see uuesti")
    assert _held(page) == []

    # Choosing files again is the answer; the notice goes with it.
    page.locator("#id_files").set_input_files([_pdf("QA uus valik.pdf")])
    expect(page.locator(DROPPED)).to_have_count(0)
    expect(page.locator(STAGED)).to_have_count(2)

"""r103 acceptance of native «J-YYYY-NNN» Teemad in a real browser (docs/adr/0241, 2026-11-30).

While Lovable numbers the register (APPLY planted as in
`e2e/test_native_creation_states.py`): a specialist creates through «+ Uus
teema» and through Saabunud's «+ Lisa saabunud materjal» with a file; the
register opens with the J-Teemad in number order above the ``YYYY_N`` rows of
their year; the header search finds a J-reference in its spellings; the
department head creates a «Testandmed» record, which carries the TEST badge, is
found by the register's «Andmeklass» filter and is absent from Statistika.

Every step is captured (`screenshots`) for the acceptance record. Synthetic
data only (seed_e2e_data); the planted state is removed afterwards.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Page, expect

from e2e.conftest import HEAD, SANDRA, create_matter, sign_in, unique_title
from e2e.test_native_creation_states import plant

NATIVE = re.compile(r"^J-\d{4}-\d{3,}$")

pytestmark = pytest.mark.writes_last

PDF = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF"
)


@pytest.fixture
def lovable_numbers() -> Iterator[None]:
    plant("apply")
    yield
    plant("none")


def _reference(page: Page) -> str:
    expect(page.locator("#teemaviide")).to_have_text(NATIVE)
    return page.locator("#teemaviide").inner_text().strip()


def test_a_specialist_creates_native_teemad_through_both_doors(
    page: Page, base_url: str, lovable_numbers: None, screenshots
) -> None:
    sign_in(page, base_url, SANDRA)

    page.goto(f"{base_url}/teemad/uus/")
    screenshots(page, "r103-01-uus-teema-form-apply")
    first_title = unique_title("Natiivne uus teema")
    create_matter(page, base_url, first_title)
    first = _reference(page)
    screenshots(page, "r103-02-native-teema-detail")

    page.goto(f"{base_url}/saabunud/")
    expect(page.get_by_role("link", name=re.compile("Lisa saabunud materjal"))).to_have_count(1)
    screenshots(page, "r103-03-saabunud-buttons")
    page.get_by_role("link", name=re.compile("Lisa saabunud materjal")).click()
    page.wait_for_load_state("networkidle")
    second_title = unique_title("Saabunud natiivne kiri")
    page.fill("#id_title", second_title)
    page.locator('input[type="file"][name="uploads"]').first.set_input_files(
        {"name": "kiri.pdf", "mimeType": "application/pdf", "buffer": PDF}
    )
    screenshots(page, "r103-04-saabunud-form-filled")
    page.get_by_role("button", name=re.compile("Salvesta|Loo|Lisa")).last.click()
    page.wait_for_load_state("networkidle")
    second = _reference(page)
    assert int(second.rsplit("-", 1)[1]) == int(first.rsplit("-", 1)[1]) + 1
    screenshots(page, "r103-05-saabunud-native-detail")

    # The register opens on the newest J-Teema, the earlier one right below it.
    page.goto(f"{base_url}/teemad/")
    page.wait_for_load_state("networkidle")
    body = page.locator("main").inner_text()
    assert body.find(second_title) != -1 and body.find(first_title) != -1
    assert body.find(second_title) < body.find(first_title)
    screenshots(page, "r103-06-register-default-order")

    # The header search finds the J-reference in another spelling.
    spelled = second.replace("-", " ").replace(" 0", " ").replace(" 0", " ")
    page.goto(f"{base_url}/otsing/?q={spelled}")
    page.wait_for_load_state("networkidle")
    expect(page.locator("main")).to_contain_text(second_title)
    screenshots(page, "r103-07-search-j-reference")


def test_the_head_creates_a_test_record_that_stays_out_of_statistika(
    page: Page, base_url: str, lovable_numbers: None, screenshots
) -> None:
    sign_in(page, base_url, HEAD)
    page.goto(f"{base_url}/teemad/uus/")
    page.wait_for_load_state("networkidle")
    box = page.locator('input[name="is_test_data"]')
    expect(box).to_have_count(1)
    expect(box).not_to_be_checked()
    title = unique_title("Testandmete natiivne teema")
    page.fill("#id_title", title)
    box.check()
    screenshots(page, "r103-08-uus-teema-testandmed-ticked")
    page.get_by_role("button", name=re.compile("Salvesta|Loo")).last.click()
    page.wait_for_load_state("networkidle")
    _reference(page)
    expect(page.locator("main")).to_contain_text("TEST")
    screenshots(page, "r103-09-test-record-detail-badge")

    page.goto(f"{base_url}/teemad/?andmed=test&olek=koik")
    page.wait_for_load_state("networkidle")
    expect(page.locator("main")).to_contain_text(title)
    screenshots(page, "r103-10-register-andmeklass-test")
    page.goto(f"{base_url}/teemad/?andmed=paris&olek=koik")
    page.wait_for_load_state("networkidle")
    expect(page.locator("main")).not_to_contain_text(title)

    for path, name in (
        ("/statistika/", "r103-11-statistika"),
        ("/statistika/teemad/", "r103-12-statistika-teemad"),
    ):
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        expect(page.locator("main")).not_to_contain_text(title)
        screenshots(page, name)

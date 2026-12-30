"""«Küsi» in the top menu, laid out (KO 30.12.2026, docs/adr/0260 amendment of that day).

The head's bar is the widest there is: «Monitooring» and «Küsi» are both on it. Held here on that
bar: the order, one row on a computer, one line of links at 393px, two on a narrower phone, and
that no page scrolls sideways.

The servers run with `JURISTID_STATS_CHAT=1` and the audience the migration chose, nobody; the
fixture lets the head in for one test. Nothing is asked, so nothing reaches a model.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from playwright.sync_api import expect

from e2e.conftest import HEAD, REPOSITORY_ROOT, SANDRA, document_overflows, sign_in

pytestmark = pytest.mark.e2e

ORDER = ["Minu asjad", "Osakond", "Teemad", "Statistika", "Monitooring", "Küsi"]

_AUDIENCE_SCRIPT = (
    "import os;"
    "from app.stats_chat.models import ChatSettings;"
    "assert ChatSettings.objects.update(audience=os.environ['E2E_KUSI_AUDIENCE']) == 1"
)


def _audience(value: str) -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", "shell", "-c", _AUDIENCE_SCRIPT],
        cwd=REPOSITORY_ROOT,
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "E2E_KUSI_AUDIENCE": value,
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, "\n".join(["stdout:", result.stdout, "stderr:", result.stderr])


@pytest.fixture
def the_head_may_ask():
    """The audience «osakonnajuht», put back to nobody afterwards."""
    _audience("HEAD")
    try:
        yield
    finally:
        _audience("NOBODY")


def _links(page):
    return page.get_by_role("navigation", name="Peamine").get_by_role("link")


def _rows(page) -> list[int]:
    """The distinct lines the links stand on, top to bottom."""
    return sorted({round(link.bounding_box()["y"]) for link in _links(page).all()})


def test_kusi_opens_from_the_menu_and_only_for_who_may_ask(page, base_url, the_head_may_ask):
    sign_in(page, base_url, HEAD)
    expect(_links(page)).to_have_text(ORDER)

    _links(page).filter(has_text="Küsi").click()
    page.wait_for_url(f"{base_url}/statistika/kusi/")
    expect(page.get_by_role("heading", level=1, name="Küsi andmetelt")).to_be_visible()
    current = page.get_by_role("navigation", name="Peamine").locator('[aria-current="page"]')
    expect(current).to_have_text("Küsi")
    expect(page.get_by_role("navigation", name="Statistika vaated")).to_have_count(0)

    page.goto(f"{base_url}/statistika/")
    tabs = page.get_by_role("navigation", name="Statistika vaated")
    expect(tabs.get_by_role("link", name="Küsi", exact=True)).to_have_count(0)

    sign_in(page, base_url, SANDRA)
    expect(_links(page)).to_have_text(ORDER[:4])


def test_the_longest_menu_keeps_its_shape_at_every_width(page, base_url, the_head_may_ask):
    sign_in(page, base_url, HEAD)
    for path in ("/teemad/", "/statistika/kusi/"):
        page.goto(f"{base_url}{path}")
        page.wait_for_load_state("networkidle")
        for width in (1440, 1366, 1280, 1024, 931, 861, 393, 375, 320):
            page.set_viewport_size({"width": width, "height": 844})
            where = f"{path} at {width}px"
            assert not document_overflows(page), f"{where}: the page scrolls sideways"
            # 375px is on the edge: one line or two, by how the machine draws the font.
            allowed = {1} if width >= 393 else {1, 2} if width == 375 else {2}
            assert len(_rows(page)) in allowed, f"{where}: {_rows(page)}"
            if width > 860:
                assert page.locator(".topbar").bounding_box()["height"] == 48, where

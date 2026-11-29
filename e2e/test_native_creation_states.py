"""Native Teema creation in a real browser, in every state of Lovable's numbering authority.

docs/adr/0241 as the owner accepted it on 2026-11-29: while a Lovable register is
established and not cut over — APPLY, COMPARE *and* OFF — no creation button is
drawn (top bar, Saabunud), the direct route explains instead of drawing a form,
a form drawn before the switch is refused on save with everything typed kept,
and a paused synchronisation never promises the next night. The explicit final
cutover brings the buttons and the form back.

The state is planted in the server's own Django (`manage.py shell`, as the other
planting helpers do) and removed afterwards: the seeded e2e world has no
sync-control row, which is an installation without a Lovable register.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator

import pytest
from playwright.sync_api import Page, expect

from e2e.conftest import REPOSITORY_ROOT, SANDRA, sign_in

HEADING = "Uued teemad luuakse praegu Lovable'is"
NIGHTLY = "öise sünkroonimisega"
RESUMES = "pärast sünkroonimise jätkumist"

_PLANT = """
import os
from django.utils import timezone
from app.legacy_import.lovable_sync_models import (
    LovableSyncControl, LovableSyncRun, SyncMode, SyncTrigger,
)
LovableSyncControl.objects.all().delete()
LovableSyncRun.objects.filter(run_key='e2e-creation-guard').delete()
state = os.environ['E2E_CREATION_STATE']
if state != 'none':
    LovableSyncRun.objects.create(
        run_key='e2e-creation-guard', trigger=SyncTrigger.SCHEDULED, mode=SyncMode.APPLY,
        started_at=timezone.now(), mapping_version='e2e',
    )
    mode = {'apply': SyncMode.APPLY, 'compare': SyncMode.COMPARE}.get(state, SyncMode.OFF)
    LovableSyncControl.objects.bulk_create(
        [LovableSyncControl(pk=1, mode=mode, cut_over=(state == 'cutover'))]
    )
"""


def plant(state: str) -> None:
    result = subprocess.run(  # noqa: S603 — fixed argv, state via the environment
        [sys.executable, "manage.py", "shell", "-c", _PLANT],
        cwd=REPOSITORY_ROOT,
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "E2E_CREATION_STATE": state,
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, "\n".join(["stdout:", result.stdout, "stderr:", result.stderr])


@pytest.fixture
def restore() -> Iterator[None]:
    yield
    plant("none")


@pytest.mark.parametrize(
    ("state", "promise"),
    [("apply", NIGHTLY), ("compare", NIGHTLY), ("off", RESUMES)],
)
def test_no_creation_button_and_the_route_explains_while_lovable_numbers(
    page: Page, base_url: str, restore: None, state: str, promise: str
) -> None:
    plant(state)
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    expect(page.locator(".topbar__cta")).to_have_count(0)

    page.goto(f"{base_url}/saabunud/")
    expect(page.get_by_role("link", name=re.compile("Lisa saabunud materjal"))).to_have_count(0)
    expect(page.get_by_role("link", name=re.compile("Uus teema"))).to_have_count(0)
    expect(page.get_by_text("Uued teemad luuakse Lovable'is")).to_be_visible()

    page.goto(f"{base_url}/teemad/uus/")
    expect(page.get_by_role("heading", name=HEADING)).to_be_visible()
    expect(page.locator("form[action$='/teemad/uus/']")).to_have_count(0)
    body = page.locator("main").inner_text()
    assert promise in body
    if state == "off":
        assert NIGHTLY not in body  # a paused synchronisation promises no next night


def test_a_form_drawn_before_the_switch_is_refused_and_keeps_what_was_typed(
    page: Page, base_url: str, restore: None
) -> None:
    plant("cutover")
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/teemad/uus/")
    title = page.get_by_label("Pealkiri", exact=False).first
    title.fill("Vana vormi pealkiri")
    plant("off")
    page.get_by_role("button", name="Salvesta").first.click()
    expect(page.get_by_role("alert")).to_contain_text("Uut teemat ei saa praegu Juristides luua")
    expect(page.get_by_role("alert")).to_contain_text(RESUMES)
    expect(page.get_by_label("Pealkiri", exact=False).first).to_have_value("Vana vormi pealkiri")


def test_the_final_cutover_brings_creation_back(page: Page, base_url: str, restore: None) -> None:
    plant("cutover")
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    expect(page.locator(".topbar__cta")).to_have_count(1)
    page.goto(f"{base_url}/saabunud/")
    expect(page.get_by_role("link", name=re.compile("Lisa saabunud materjal"))).to_have_count(1)
    page.goto(f"{base_url}/teemad/uus/")
    expect(page.get_by_role("heading", name=HEADING)).to_have_count(0)
    expect(page.get_by_label("Pealkiri", exact=False).first).to_be_visible()

"""Native Teema creation in a real browser, in every state of Lovable's numbering authority.

docs/adr/0241 as amended by the owner on 2026-11-30 (superseding the 29.11
restriction): the creation buttons are drawn and creation works in APPLY,
COMPARE, OFF and after the cutover. While Lovable numbers the register (an
established register not cut over) the created Teema carries Juristid's own
reference «J-YYYY-NNN»; after the final cutover the familiar ``YYYY_N``.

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

from e2e.conftest import REPOSITORY_ROOT, SANDRA, create_matter, sign_in

NATIVE = re.compile(r"^J-\d{4}-\d{3,}$")
LOVABLE = re.compile(r"^\d{4}_\d+$")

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
    ("state", "reference"),
    [("apply", NATIVE), ("compare", NATIVE), ("off", NATIVE), ("cutover", LOVABLE)],
)
def test_the_buttons_are_drawn_and_creation_works(
    page: Page, base_url: str, restore: None, state: str, reference: re.Pattern[str]
) -> None:
    plant(state)
    sign_in(page, base_url, SANDRA)
    page.goto(f"{base_url}/minu-asjad/")
    expect(page.locator(".topbar__cta")).to_have_count(1)

    page.goto(f"{base_url}/saabunud/")
    expect(page.get_by_role("link", name=re.compile("Lisa saabunud materjal"))).to_have_count(1)
    expect(page.locator("main").get_by_role("link", name=re.compile("Uus teema"))).to_have_count(1)

    create_matter(page, base_url, f"Natiivne teema ({state})")

    expect(page.locator("#teemaviide")).to_have_text(reference)

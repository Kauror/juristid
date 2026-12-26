"""A server is installed from the server's template, and `web` refuses a developer's settings."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.core.checks import run_checks

ROOT = Path(settings.BASE_DIR)


def _refusals() -> list[str]:
    return [
        str(problem.id)
        for problem in run_checks(include_deployment_checks=True)
        if problem.id == "juristid.E067"
    ]


def test_the_guide_copies_the_servers_own_template():
    guide = (ROOT / "deploy/unraid-main/README.md").read_text(encoding="utf-8")
    copied = re.findall(r"^cp (\S*\.env\.example) \S+/juristid\.env$", guide, re.MULTILINE)
    assert copied == ["deploy/unraid-main/.env.example"]
    template = (ROOT / copied[0]).read_text(encoding="utf-8").splitlines()
    assert {"DJANGO_DEBUG=0", "DEV_LOGIN_ENABLED=0", "AUTH_MODE=shared_gate"} <= set(template)


@pytest.mark.parametrize(
    "changed",
    [
        {"DEBUG": True, "DEV_LOGIN_ENABLED": True, "AUTH_MODE": "none"},
        {"DEBUG": True},
        {"DEV_LOGIN_ENABLED": True},
        {"AUTH_MODE": "none"},
    ],
)
def test_a_deployed_stack_refuses_a_developers_settings(changed, settings, monkeypatch):
    monkeypatch.setenv("JURISTID_RUNTIME", "deployed")
    settings.DEBUG = False
    settings.DEV_LOGIN_ENABLED = False
    settings.AUTH_MODE = "shared_gate"
    assert _refusals() == []
    for name, value in changed.items():
        setattr(settings, name, value)
    assert _refusals() == ["juristid.E067"]


def test_a_developers_computer_still_starts(settings, monkeypatch):
    monkeypatch.delenv("JURISTID_RUNTIME", raising=False)
    settings.DEBUG = True
    settings.DEV_LOGIN_ENABLED = True
    settings.AUTH_MODE = "none"
    assert _refusals() == []

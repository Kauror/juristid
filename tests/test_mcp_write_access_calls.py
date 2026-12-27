"""The write side calls the authorization server's own functions.

A function that is renamed or removed there must show at once, in the type
check and in the call, instead of turning into a quiet «no».
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.mcp_access import services as access_services
from app.mcp_access import verification
from app.mcp_writes import access
from tests import test_mcp_write_proposals_support as support


@pytest.fixture(autouse=True)
def writes_on(settings):
    support.enable(settings)


def _confirm() -> Any:
    return access.confirm_write_code(
        user=SimpleNamespace(), grant_id=None, code="000000", ip_address=None, throttle=[]
    )


CALLS = [
    (verification, "writer_for", lambda: access.writer_for(SimpleNamespace())),
    (access_services, "may_write", lambda: access.may_write(SimpleNamespace(), SimpleNamespace())),
    (access_services, "confirm_write_code", _confirm),
]


@pytest.mark.parametrize(("module", "name", "call"), CALLS, ids=[name for _, name, _ in CALLS])
def test_a_missing_function_is_an_error_not_an_answer(monkeypatch, module, name, call):
    monkeypatch.delattr(module, name)
    with pytest.raises(AttributeError):
        call()


@pytest.mark.parametrize(("module", "name", "call"), CALLS, ids=[name for _, name, _ in CALLS])
def test_nothing_is_asked_while_writes_are_off(monkeypatch, settings, module, name, call):
    settings.MCP_WRITES_ENABLED = False
    asked: list[object] = []
    monkeypatch.setattr(module, name, lambda *args, **kwargs: asked.append(args))
    answer = call()
    assert getattr(answer, "status", answer) in (None, False, "no_grant")
    assert asked == []

"""One person's limit is their own, and repeated refusals are logged once."""

from __future__ import annotations

from typing import Any

import anyio
import pytest

from app.mcp_server import anonymous
from app.mcp_server import server as mcp_server
from app.mcp_writes import budgets
from app.mcp_writes.models import McpWriteCounter
from tests import factories
from tests import mcp_server_fakes as fx
from tests import test_mcp_write_proposals_support as support
from tests.test_mcp_anonymous import SECRET, _many

SEARCH = ("search", {"query": "pakendiseadus"})


# -- one person's limit ---------------------------------------------------------------------


@pytest.fixture
def colleagues(settings, db):
    """Two people whose AI client is the same one."""
    support.enable(settings)
    people = [factories.UserFactory(), factories.UserFactory()]
    found = [(user, support.writer(user)[2]) for user in people]
    assert len({access.client_id for _user, access in found}) == 1
    return found


def _scope(answer: Any) -> str | None:
    return None if answer is None else answer.as_json()["scope"]


@pytest.mark.parametrize("action", ["prepare", "commit"])
def test_one_person_at_the_limit_does_not_stop_a_colleague(colleagues, settings, action):
    (first, first_access), (second, second_access) = colleagues
    setattr(settings, f"MCP_WRITE_{action.upper()}_PER_10M", 2)

    answers = [budgets.admit(action, access=first_access, user=first) for _ in range(3)]

    assert [_scope(answer) for answer in answers] == [None, None, "user"]
    assert budgets.admit(action, access=second_access, user=second) is None
    shared = McpWriteCounter.objects.get(
        principal=budgets.client_key(first_access.client_id), bucket=action, period="10m"
    )
    assert shared.count == 4


def test_the_department_has_its_own_limit(colleagues, settings):
    settings.MCP_WRITE_PREPARE_GLOBAL_PER_10M = 3
    (first, first_access), (second, second_access) = colleagues
    for _ in range(3):
        assert budgets.admit("prepare", access=first_access, user=first) is None

    assert _scope(budgets.admit("prepare", access=second_access, user=second)) == "global"


# -- the log --------------------------------------------------------------------------------


@pytest.fixture
def recorded(settings, monkeypatch) -> list[str]:
    """The outcomes sent to the call log."""
    fx.configure(settings)
    fx.install(monkeypatch)
    outcomes: list[str] = []
    monkeypatch.setattr(
        mcp_server, "_record_call", lambda *args, **kwargs: outcomes.append(args[3])
    )
    return outcomes


def test_only_the_first_refusal_in_a_row_is_recorded(settings, recorded, monkeypatch):
    settings.MCP_READ_CALLS_PER_10M = 1
    now = [0.0]
    runtime = mcp_server.ReaderRuntime.from_settings()
    monkeypatch.setattr(runtime.read_budget, "_clock", lambda: now[0])

    async def scenario() -> list[bool]:
        refused = []
        async with fx.client(mcp_server.build_app(runtime=runtime)) as http:
            for n, moment in enumerate((0, 1, 2, 3, 700, 701, 702)):
                now[0] = float(moment)
                answer = await fx.call(http, *SEARCH, token=fx.GOOD_TOKEN, request_id=n)
                refused.append(answer.get("isError") is True)
        return refused

    # Every call over the limit is answered as before, recorded or not.
    assert anyio.run(scenario) == [False, True, True, True, False, True, True]
    assert recorded == ["ok", "rate_limited", "ok", "rate_limited"]


def test_the_connection_without_sign_in_records_the_first_refusal_only(
    settings, recorded, monkeypatch
):
    settings.MCP_ANON_ENABLED = True
    settings.MCP_ANON_PATH_SECRET = SECRET
    settings.MCP_ANON_USER_UPN = "lugeja@naide.ee"
    settings.MCP_ANON_CALLS_PER_10M = 1
    monkeypatch.setattr(anonymous, "reading_account", lambda: fx.FakeUser(pk=fx.READER_USER_ID))
    call = {"name": SEARCH[0], "arguments": SEARCH[1]}

    responses = _many(mcp_server.build_app(), [(f"/a/{SECRET}/mcp", "tools/call", call, None)] * 4)

    refused = [response.json()["result"]["isError"] for response in responses]
    assert refused == [False, True, True, True]
    assert recorded == ["ok", "rate_limited"]

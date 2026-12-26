"""The call log holds the calls whose arguments were refused, and any text a caller sends."""

from __future__ import annotations

import json

import anyio
import pytest

from app.mcp_server import server as mcp_server
from app.mcp_writes import call_log
from app.mcp_writes.models import McpToolCall
from tests import factories
from tests import mcp_server_fakes as fx
from tests.test_mcp_anonymous import _post, _url, fakes

__all__ = ["fakes"]


@pytest.fixture
def recorded(monkeypatch):
    rows = []
    monkeypatch.setattr(mcp_server, "_record_call", lambda *args: rows.append(args))
    return rows


def test_a_call_refused_for_its_arguments_is_recorded_without_sign_in(fakes, recorded):
    response = _post(
        mcp_server.build_app(),
        _url(),
        "tools/call",
        {"name": "search", "arguments": {"query": "pakend", "limit": 5}},
    )

    assert response.json()["result"]["isError"] is True
    [(request, access, tool, outcome, _, count, arguments, anonymous)] = recorded
    assert request is not None and access is None and anonymous is True
    assert (tool, outcome, count) == ("search", "invalid_argument", None)
    assert arguments == {"query": "pakend", "limit": 5}


def test_a_call_refused_for_its_arguments_is_recorded_with_its_user(fakes, recorded):
    async def scenario():
        async with fx.client(mcp_server.build_app()) as http:
            return await fx.call(http, "search", {"limit": 5})

    anyio.run(scenario)

    [(_, access, tool, outcome, _, _, _, anonymous)] = recorded
    assert access.user_id == fx.READER_USER_ID and anonymous is False
    assert (tool, outcome) == ("search", "invalid_argument")


def test_a_call_that_ran_is_recorded_once(fakes, recorded):
    _post(
        mcp_server.build_app(),
        _url(),
        "tools/call",
        {"name": "search", "arguments": {"query": "pakend"}},
    )
    assert [row[3] for row in recorded] == ["ok"]


@pytest.mark.django_db
def test_text_the_database_cannot_hold_is_kept_without_those_characters():
    arguments = {
        "query": "pak\x00end \ud83d kiri",
        "kinds": ["EN\x00TRY"],
        "ke\x00y": float("nan"),
        "filters": [{"field": "ti\udc00tle", "value": 1.5}],
    }
    fields = call_log.parse({"tool": "search", "outcome": "ok", "arguments": arguments})
    json.dumps(fields["arguments"], ensure_ascii=False, allow_nan=False).encode()

    call_log.record(user_id=factories.UserFactory().pk, correlation_id=None, fields=fields)

    assert McpToolCall.objects.get().arguments == {
        "query": "pakend kiri",
        "kinds": ["ENTRY"],
        "key": None,
        "filters": [{"field": "title", "value": 1.5}],
    }

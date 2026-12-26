"""The shared connection names nobody: a question about «my» work is not answered with zero."""

from __future__ import annotations

import pytest

from app.mcp_server import anonymous
from app.mcp_server import server as mcp_server
from app.mcp_server.instructions import ANONYMOUS_INSTRUCTIONS
from tests import mcp_server_fakes as fx
from tests.test_mcp_anonymous import _post, _url, fakes

__all__ = ["fakes"]


def _ask(arguments):
    response = _post(
        mcp_server.build_app(),
        _url(),
        "tools/call",
        {"name": "get_recent_activity", "arguments": arguments},
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


@pytest.mark.parametrize("arguments", [{}, {"scope": "mine"}, {"days": 7}, {"scope": None}])
def test_a_personal_desk_is_answered_as_unknown_not_empty(fakes, arguments):
    result = _ask(arguments)

    assert result["isError"] is True
    assert result["content"][0]["text"] == anonymous.NO_PERSONAL_DESK_TEXT
    assert "cannot know who is asking" in anonymous.NO_PERSONAL_DESK_TEXT
    assert fakes.calls == []


def test_the_whole_department_is_still_read(fakes):
    assert _ask({"scope": "department"})["isError"] is False
    [(name, user, _, _)] = fakes.calls
    assert name == "recent_activity" and user.pk == fx.READER_USER_ID


def test_the_instructions_say_it_too():
    assert "cannot know who\nis asking" in ANONYMOUS_INSTRUCTIONS

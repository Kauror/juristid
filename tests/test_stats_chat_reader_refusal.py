"""The Statistika chat maps a reader's refusals through the MCP server's one table
(`server.reader_refusal`, code QA w3-07), with its own wording."""

from __future__ import annotations

import inspect

from app.mcp_server import readers, server
from app.stats_chat import tools


def test_the_stats_chat_keeps_its_own_wording_over_the_same_table() -> None:
    worded = {"not_found": tools.NOT_FOUND, "invalid": tools.FAILED, "failed": tools.FAILED}
    assert server.reader_refusal(readers.NotFound("x"), readers, **worded) == (
        "not_found",
        tools.NOT_FOUND,
    )
    assert server.reader_refusal(readers.InvalidArgument(""), readers, **worded) == (
        "invalid_argument",
        tools.FAILED,
    )


def test_the_stats_chat_reads_the_one_table() -> None:
    source = inspect.getsource(tools.run)
    assert "reader_refusal(" in source
    assert "readers.NotFound" not in source

"""One table maps a reader's refusals for every tool path (code QA w3-07, 18.12.2026).

`server.call_tool`, `anonymous.call_tool` and the Statistika chat's `tools.run` each
had their own copy of the NotFound / InvalidArgument / ReaderError mapping. They now
read `server.reader_refusal`, and the two MCP calls share `server.run_reader`.
"""

from __future__ import annotations

import inspect

import pytest

from app.mcp_server import anonymous, readers, server
from app.stats_chat import tools


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (readers.NotFound("salajane"), ("not_found", server.NOT_FOUND_TEXT)),
        (readers.InvalidArgument("Liiga  pikk\naken."), ("invalid_argument", "Liiga pikk aken.")),
        (readers.InvalidArgument(""), ("invalid_argument", server.INVALID_ARGUMENT_TEXT)),
        (readers.ReaderError("x" * 400), ("reader_error", "x" * server.MAX_ERROR_TEXT)),
        (readers.ReaderError(""), ("reader_error", server.FAILED_TEXT)),
    ],
)
def test_a_readers_refusal_has_one_outcome_and_a_safe_text(exc, expected) -> None:
    assert server.reader_refusal(exc, readers) == expected


def test_anything_else_is_not_a_refusal() -> None:
    assert server.reader_refusal(RuntimeError("salajane"), readers) is None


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


def test_every_tool_path_reads_the_one_table() -> None:
    for function in (server.call_tool, anonymous.call_tool):
        source = inspect.getsource(function)
        assert "run_reader(" in source
        assert "readers.NotFound" not in source
    assert "reader_refusal(" in inspect.getsource(tools.run)
    assert "readers.NotFound" not in inspect.getsource(tools.run)

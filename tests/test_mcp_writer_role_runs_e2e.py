"""The full chain (prepare, approve in Juristid, commit), run as the writer role.

Collected again AS the writer role; see tests/test_mcp_writer_role_runs_operations.py.
"""

from __future__ import annotations

import pytest

from tests.test_mcp_writer_role_runs_operations import as_writer_role, calls, collect_into

LOADED = collect_into(globals(), "tests.test_mcp_writes_e2e")


@pytest.fixture(autouse=True)
def _as_writer_role(as_writer_role: None) -> None:
    return None


def test_zz_mcp_writes_e2e_really_ran_as_the_writer_role() -> None:
    # Every suite this module re-runs is on main now: a missing one is a lost proof, not a skip.
    assert LOADED == ["tests.test_mcp_writes_e2e"], LOADED
    assert calls(__name__, "gateway.commit") > 0, (
        __name__,
        calls(__name__, "gateway.prepare"),
        calls(__name__, "gateway.commit"),
    )


__all__ = ["as_writer_role"]

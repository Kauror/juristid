"""An AI client's old state, both apps' of it: what the nightly ``maintenance`` step deletes."""

from __future__ import annotations

from datetime import datetime

from app.mcp_access import cleanup
from app.mcp_writes import budgets


def purge_connections(*, dry_run: bool = False, now: datetime | None = None) -> int:
    """Links, codes, ended connections and counters past their retention; how many rows."""
    return cleanup.purge_expired(now=now, dry_run=dry_run) + budgets.purge_expired(
        now=now, dry_run=dry_run
    )

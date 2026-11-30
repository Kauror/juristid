"""Connection hygiene for the long-running management-command loops.

A request/response cycle gets this for free: Django sends `request_started`,
`close_old_connections` runs, and a connection left broken by the previous
request is dropped before the next one needs it. A management command that
loops for ever — the `searchindex`, `intake-sweeper`, `notifications` and
`intake-reader` services in `deploy/unraid-main/compose.yml` — gets none of
that, so each turn has to do it itself.

Without it a PostgreSQL restart wedges the loop: every turn raises
`OperationalError: the connection is closed` against the same dead socket, and
`restart: unless-stopped` never fires because the process has not exited. On
30.11 the weekly Unraid backup stopped the database for 26 s at 01:10Z and the
intake sweeper then failed every fifteen-minute turn for two and a half hours
(`_worklogs/r103/backup-interference`, §4). Every release's database swap does
the same.

`close_if_unusable_or_obsolete` rather than an unconditional `close()`: it drops
a connection only when it is broken or past `CONN_MAX_AGE`, so a loop polling
twice a second is not opening a new PostgreSQL connection twice a second.

It heals *before* a turn's work, not after, so nothing depends on the failing
turn having managed to run its own cleanup — the turn that lost the connection
may have died anywhere.

The `in_atomic_block` guard is what `django.db.close_old_connections` can do
without and this cannot. That helper runs at request boundaries, where by
construction no transaction is open; closing inside one instead marks the
connection `closed_in_transaction` and takes the caller's transaction down with
it. Between turns nothing is open, so the guard costs nothing — and a caller
that does hold a transaction keeps it.

It never retries anything. The turn that failed has failed and is logged by its
caller; this only makes sure the *next* turn starts on a live connection.
"""

from __future__ import annotations

from django.db import connections


def recycle_broken_connections() -> None:
    """Drop every initialised connection that is broken or past its age.

    Call it at the top of each loop turn. A healthy connection inside
    `CONN_MAX_AGE` is kept as it is.
    """
    for existing in connections.all(initialized_only=True):
        if not existing.in_atomic_block:
            existing.close_if_unusable_or_obsolete()


__all__ = ["recycle_broken_connections"]

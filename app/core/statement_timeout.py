"""One bound on how long a read may keep the database busy.

Used by the MCP server's `query_data` and «Küsi» (docs/adr/0243, 0260) and by a tile of
«Minu statistika töölaud» (docs/adr/0281).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def bounded_statement_timeout(milliseconds: int) -> Iterator[None]:
    """Run the block in a transaction whose statements are cut off after ``milliseconds``.

    A database role may have a `statement_timeout` of its own (`MCP_CALL_TIMEOUT_SECONDS`); a read
    somebody can repeat at will on a shared database wants a tighter one. One fixed statement
    with a bound value, local to the transaction, so it can never outlive the block. A
    statement that exceeds it raises `OperationalError`, which aborts the transaction, and the
    setting goes with it.
    """
    limit = f"{max(1, int(milliseconds))}ms"
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('statement_timeout')")
        previous = cursor.fetchone()[0]
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [limit])
        yield
        # Only reached when the block did not fail: an aborted transaction restores itself.
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous])


def timed_out(error: BaseException) -> bool:
    """Whether a database error is a statement cut off by its time limit."""
    return "statement timeout" in str(error)

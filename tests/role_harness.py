"""Run the suite as the least-privilege runtime role (W059 prototype, TQ-B).

Off unless ``JURISTID_ROLE_HARNESS_FLUSH_USER`` is set. The suite then connects
as whatever ``POSTGRES_USER`` names — the runtime role `juristid_app` in the
prototype job (devtools/db_roles_prototype.sh) — against test databases the
migrator created and migrated beforehand (``--reuse-db``). Exactly one thing is
done differently from production: a transactional test's teardown `flush`
(TRUNCATE of every table) is the test framework's, not the application's, and
the runtime role deliberately holds no TRUNCATE. So that one statement list runs
on a separate connection as the migrator after ``SET ROLE`` to the owner.
Everything a test itself does still runs as the runtime role.
"""

from __future__ import annotations

import os
from typing import Any

FLUSH_USER = "JURISTID_ROLE_HARNESS_FLUSH_USER"
FLUSH_PASSWORD = "JURISTID_ROLE_HARNESS_FLUSH_PASSWORD"  # noqa: S105 - a variable name
FLUSH_ROLE = "JURISTID_ROLE_HARNESS_FLUSH_ROLE"


def active() -> bool:
    return bool(os.environ.get(FLUSH_USER))


def install() -> None:
    """Route `execute_sql_flush` through the owner, once, if the harness is on."""
    if not active():
        return
    import psycopg
    from django.db.backends.postgresql.operations import DatabaseOperations

    def execute_sql_flush(self: Any, sql_list: list[str]) -> None:
        settings = self.connection.settings_dict
        with psycopg.connect(
            host=settings["HOST"],
            port=settings["PORT"],
            dbname=settings["NAME"],
            user=os.environ[FLUSH_USER],
            password=os.environ.get(FLUSH_PASSWORD, ""),
        ) as owner:
            role = os.environ.get(FLUSH_ROLE, "")
            if role:
                owner.execute(f'SET ROLE "{role}"')
            for sql in sql_list:
                owner.execute(sql)  # type: ignore[call-overload]

    DatabaseOperations.execute_sql_flush = execute_sql_flush  # type: ignore[method-assign]

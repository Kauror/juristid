"""The application's least-privilege PostgreSQL roles (juristid.W059, app/core/db_roles.py).

    manage.py database_roles --print-bootstrap-sql [--previous-owner juristid] [--passwords-stdin]
    manage.py database_roles --apply-runtime-grants      # as the migrator (POSTGRES_ASSUME_ROLE)
    manage.py database_roles --print-runtime-grants
    manage.py database_roles --check                     # as the runtime role, or in migrate
    manage.py database_roles --status                    # the monitor: exit 1 on drift only
    manage.py database_roles --print-rollback-sql --previous-owner juristid

* **--print-bootstrap-sql** prints what a *superuser* runs: the owner,
  migrator, runtime and backup roles, their memberships, the database's owner
  and, with ``--previous-owner``, every object in schema public moved from
  that role to the owner. Nothing is executed: the output is piped to `psql`
  in the `db` container, where the bootstrap superuser connects over the local
  socket and no application container ever holds its password. With
  ``--passwords-stdin`` it reads ``<role> <password>`` lines and prints each
  password only as its SCRAM-SHA-256 verifier.
* **--apply-runtime-grants** re-asserts the runtime role's grants as the
  connected role, which must own the tables — the migrator after
  ``SET ROLE juristid_owner``. Run after every ``migrate``: idempotent, and
  catalogue-driven, so a new table is covered. It then verifies the result
  and exits 1, rolling the grants back, if a relation in public is not owned
  by the owner (a GRANT on it would only have warned) or the runtime lacks
  its privileges somewhere. Append-only tables keep UPDATE/DELETE: their
  triggers refuse the rows (app/core/db_roles.py).
* **--check** classifies this process's connection (`db_roles.role_state`):
  a runtime process must be exactly `juristid_app` with exactly its grants, the
  `migrate` service (JURISTID_PROCESS_ROLE=migrate) exactly
  `juristid_migrator` acting as `juristid_owner`. It exits 1 unless it is, the
  known pre-cutover superuser included. It reads the catalogue only.
* **--status** prints the same and exits 1 only on drift: the pre-cutover
  superuser is the known, owner-tracked state, not an alert (the monitor).
"""

from __future__ import annotations

import sys
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction

from app.core import db_roles
from app.mcp_server.db_role import scram_verifier, valid_identifier


class Command(BaseCommand):
    help = "Print or apply the application's least-privilege database role statements."

    stealth_options = ("stdin",)

    def add_arguments(self, parser: Any) -> None:
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--print-bootstrap-sql", action="store_true")
        mode.add_argument("--print-runtime-grants", action="store_true")
        mode.add_argument("--print-rollback-sql", action="store_true")
        mode.add_argument("--apply-runtime-grants", action="store_true")
        mode.add_argument("--check", action="store_true")
        mode.add_argument("--status", action="store_true")
        parser.add_argument("--previous-owner", default="")
        parser.add_argument("--passwords-stdin", action="store_true")
        parser.add_argument("--owner", default=db_roles.OWNER_ROLE)
        parser.add_argument("--migrator", default=db_roles.MIGRATOR_ROLE)
        parser.add_argument("--runtime", default=db_roles.RUNTIME_ROLE)
        parser.add_argument("--backup", default=db_roles.BACKUP_ROLE)

    def handle(self, *args: Any, **options: Any) -> None:
        names = {
            key: (options[key] or "").strip() for key in ("owner", "migrator", "runtime", "backup")
        }
        previous = (options["previous_owner"] or "").strip()
        database = str(settings.DATABASES["default"]["NAME"])
        for label, value in [*names.items(), ("database", database)]:
            if not valid_identifier(value):
                raise CommandError(f"{label} is not a plain lower-case identifier.")
        if previous and not valid_identifier(previous):
            raise CommandError("--previous-owner is not a plain lower-case identifier.")
        if len(set(names.values())) != len(names) or previous in names.values():
            raise CommandError("The owner, migrator, runtime and backup roles must all differ.")

        if options["print_bootstrap_sql"]:
            verifiers = self._verifiers(options, names) if options["passwords_stdin"] else None
            for statement in db_roles.bootstrap_sql(
                database=database,
                previous_owner=previous or None,
                verifiers=verifiers,
                **names,
            ):
                self.stdout.write(f"{statement};")
            self.stdout.write(db_roles.SQL_COMPLETE_MARKER)
            return
        if options["passwords_stdin"]:
            raise CommandError("--passwords-stdin goes with --print-bootstrap-sql only.")
        if options["print_rollback_sql"]:
            if not previous:
                raise CommandError("--print-rollback-sql needs --previous-owner.")
            for statement in db_roles.rollback_sql(
                database=database,
                previous_owner=previous,
                owner=names["owner"],
                runtime=names["runtime"],
            ):
                self.stdout.write(f"{statement};")
            self.stdout.write(db_roles.SQL_COMPLETE_MARKER)
            return

        if options["check"] or options["status"]:
            assume = str(connection.settings_dict.get("OPTIONS", {}).get("assume_role") or "")
            process = (getattr(settings, "JURISTID_PROCESS_ROLE", "") or "").strip().lower()
            with connection.cursor() as cursor:
                state = db_roles.role_state(cursor, process_role=process, assume_role=assume)
            self.stdout.write(
                f"STATE {state.state} login={state.session_user} acting={state.current_user} "
                f"process={process or 'web'}"
            )
            for problem in state.problems:
                self.stdout.write(f"PROBLEM {problem}")
            if options["status"]:
                # The monitor's question: is this drift? The known pre-cutover state
                # (the bootstrap superuser, owner-tracked) is not an alert.
                if state.drifted:
                    raise CommandError(
                        f"database-role drift: {len(state.problems)} problem(s) "
                        f"(login {state.session_user}, acting as {state.current_user})."
                    )
                return
            if state.state == db_roles.STATE_MIGRATION:
                self.stdout.write(
                    f"OK the migration process logs in as {state.session_user} and acts as "
                    f"{state.current_user}, both in their designed shape."
                )
                return
            if state.state != db_roles.STATE_SPLIT:
                raise CommandError(
                    f"{len(state.problems)} problem(s) with runtime role {state.current_user} "
                    f"({state.state})."
                )
            self.stdout.write(
                f"OK role {state.current_user} is a least-privilege runtime role "
                "with exactly its grants."
            )
            return

        statements = db_roles.runtime_grants_sql(owner=names["owner"], runtime=names["runtime"])
        if options["print_runtime_grants"]:
            for statement in statements:
                self.stdout.write(f"{statement};")
            self.stdout.write(db_roles.SQL_COMPLETE_MARKER)
            return
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                for statement in statements:
                    cursor.execute(statement)
                problems = db_roles.runtime_grant_problems(
                    cursor, owner=names["owner"], runtime=names["runtime"]
                )
                if problems:
                    raise _Unverified(problems)
        except _Unverified as unverified:
            for problem in unverified.problems:
                self.stdout.write(f"PROBLEM {problem}")
            raise CommandError(
                "The runtime grants did not cover every relation; nothing was changed. "
                f"Move the relations to {names['owner']} (database_roles "
                "--print-bootstrap-sql --previous-owner <role>) and run this again."
            ) from None
        except DatabaseError as error:
            raise CommandError(
                f"PostgreSQL refused the runtime grants ({type(error).__name__}: {error}); "
                "nothing was changed. Run this as the migrator with POSTGRES_ASSUME_ROLE set "
                "to the owner."
            ) from None
        self.stdout.write(
            f"Runtime role {names['runtime']}: {len(statements)} statement(s) applied "
            f"as owner {names['owner']}."
        )

    def _verifiers(self, options: dict[str, Any], names: dict[str, str]) -> dict[str, str]:
        stream = options.get("stdin") or sys.stdin
        allowed = {names["migrator"], names["runtime"], names["backup"]}
        verifiers: dict[str, str] = {}
        for line in stream.read().splitlines():
            if not line.strip():
                continue
            role, _, password = line.strip().partition(" ")
            if role not in allowed:
                raise CommandError("--passwords-stdin names a role that does not log in here.")
            try:
                verifiers[role] = scram_verifier(password.strip())
            except ValueError as error:
                raise CommandError(f"{role}: {error}") from None
        return verifiers


class _Unverified(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems

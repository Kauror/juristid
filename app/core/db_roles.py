"""The application's own PostgreSQL roles: owner, migrator, runtime, backup (W059).

Production connects `web`, the workers, the nightly steps and the Lovable sync
as the role the `db` image was initialised with — the cluster's bootstrap
superuser. That role can read the server's files (`pg_read_server_files`),
run a shell (`COPY … TO PROGRAM`), turn every append-only trigger off for its
session (`SET session_replication_role = replica`) and grant itself anything.
This module is the least-privilege split proposed in
`_worklogs/tech-quality-r108/B/DATABASE-ROLE-HARDENING-PLAN.md`:

* ``juristid_owner`` — **NOLOGIN**. Owns the database, schema public's
  objects and nothing else. Nobody connects as it; DDL happens only after a
  migration process `SET ROLE`s to it.
* ``juristid_migrator`` — LOGIN, a member of the owner with ``INHERIT FALSE,
  SET TRUE``: it holds nothing until it says ``SET ROLE juristid_owner``,
  which Django does at connect when ``POSTGRES_ASSUME_ROLE`` names the owner
  (Django's ``assume_role`` option). Used only by ``manage.py migrate`` and
  `runtime_grants_sql`, never by a long-running process.
* ``juristid_app`` — LOGIN, the runtime role of every application process.
  SELECT/INSERT/UPDATE/DELETE on the application's tables and USAGE/SELECT on
  its sequences, and nothing else: it owns nothing, so it cannot ALTER, DROP
  or DISABLE TRIGGER; it holds no TRUNCATE, REFERENCES or TRIGGER; it cannot
  UPDATE or DELETE a table the shared append-only trigger guards
  (`core_reject_mutation`), so those refusals happen at the privilege check
  before the trigger is even asked; it is a member of no role.
* ``juristid_backup`` — LOGIN, a member of ``pg_read_all_data`` only: what
  `pg_dump` needs and nothing it does not.

The bootstrap superuser stays (PostgreSQL 16+ refuses to take SUPERUSER from
it). After the cutover its password is rotated out of `juristid.env`, so it is
reached only through the `db` container's local socket — the backup, the
restore and the role statements below — never from an application container.

Two halves, as in `app.mcp_server.db_role`:

* `bootstrap_sql` — what a superuser runs (role attributes, memberships,
  passwords as SCRAM verifiers, database and object ownership). Printed by
  ``manage.py database_roles --print-bootstrap-sql`` and piped to `psql` in
  the `db` container; nothing here runs it from Python.
* `runtime_grants_sql` — what the *owner* runs (through the migrator) after
  every `migrate`: idempotent, catalogue-driven, so a table a release adds is
  covered and an append-only table it adds loses UPDATE/DELETE for the runtime.
* `runtime_privilege_problems` — what a runtime process checks about the role
  it is connected as (juristid.W059).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.mcp_server.db_role import quote_identifier, quote_literal

OWNER_ROLE = "juristid_owner"
MIGRATOR_ROLE = "juristid_migrator"
RUNTIME_ROLE = "juristid_app"
BACKUP_ROLE = "juristid_backup"

#: Connections the runtime may hold: three gunicorn workers, five long-running
#: workers, the nightly `docker exec` steps, the Lovable one-off and the
#: monitor, each with Django's per-thread connection, with room to spare.
RUNTIME_CONNECTION_LIMIT = 64
MIGRATOR_CONNECTION_LIMIT = 4
BACKUP_CONNECTION_LIMIT = 2

#: The privileges the runtime holds on every application table (less the
#: append-only ones below) and on every sequence.
RUNTIME_TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
RUNTIME_SEQUENCE_PRIVILEGES = ("USAGE", "SELECT")

#: The shared append-only trigger function (core.0001). A table whose BEFORE
#: UPDATE (or DELETE) row trigger calls it can never be updated (or deleted
#: from) by anybody, so the runtime is not given the privilege at all.
APPEND_ONLY_FUNCTION = "core_reject_mutation"

#: pg_trigger.tgtype bits (src/include/catalog/pg_trigger.h).
_TG_DELETE = 1 << 3
_TG_UPDATE = 1 << 4


@dataclass(frozen=True)
class AppendOnly:
    table: str
    refuses_update: bool
    refuses_delete: bool

    @property
    def revoked(self) -> tuple[str, ...]:
        return tuple(
            privilege
            for privilege, refused in (
                ("UPDATE", self.refuses_update),
                ("DELETE", self.refuses_delete),
            )
            if refused
        )


def append_only_tables(cursor: Any) -> list[AppendOnly]:
    """The tables in schema public an enabled `core_reject_mutation` trigger guards."""
    cursor.execute(
        "SELECT c.relname, bool_or((t.tgtype & %s) <> 0), bool_or((t.tgtype & %s) <> 0) "
        "FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_proc p ON p.oid = t.tgfoid "
        "WHERE NOT t.tgisinternal AND t.tgenabled <> 'D' AND n.nspname = 'public' "
        "AND p.proname = %s GROUP BY c.relname ORDER BY c.relname",
        [_TG_UPDATE, _TG_DELETE, APPEND_ONLY_FUNCTION],
    )
    return [AppendOnly(name, bool(upd), bool(dele)) for name, upd, dele in cursor.fetchall()]


def _role_statement(name: str, *, login: bool, connection_limit: int) -> list[str]:
    r = quote_identifier(name)
    return [
        (
            "DO $$ BEGIN "  # noqa: S608 - validated identifiers, see quote_identifier
            f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {quote_literal(name)}) THEN "
            f"CREATE ROLE {r} {'LOGIN' if login else 'NOLOGIN'}; "
            "END IF; END $$"
        ),
        (
            f"ALTER ROLE {r} WITH {'LOGIN' if login else 'NOLOGIN'} NOSUPERUSER NOCREATEDB "
            f"NOCREATEROLE NOREPLICATION NOBYPASSRLS "
            f"{'NOINHERIT' if login else 'INHERIT'} CONNECTION LIMIT {int(connection_limit)}"
        ),
        # A member can SET ROLE to whatever it belongs to: every membership
        # somebody granted by hand goes, and the intended ones come back below.
        (
            "DO $$ DECLARE parent text; BEGIN "  # noqa: S608 - validated identifiers
            "FOR parent IN SELECT g.rolname FROM pg_auth_members m "
            "JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
            f"WHERE u.rolname = {quote_literal(name)} LOOP "
            f"EXECUTE format('REVOKE %I FROM %I', parent, {quote_literal(name)}); "
            "END LOOP; END $$"
        ),
    ]


def bootstrap_sql(
    *,
    database: str,
    previous_owner: str | None = None,
    owner: str = OWNER_ROLE,
    migrator: str = MIGRATOR_ROLE,
    runtime: str = RUNTIME_ROLE,
    backup: str = BACKUP_ROLE,
    verifiers: dict[str, str] | None = None,
) -> list[str]:
    """What a superuser runs once, and again safely: roles, memberships, ownership.

    ``previous_owner`` (the bootstrap superuser on production) is the role
    whose objects in schema public move to ``owner``; None when the database
    was created and migrated under ``owner`` from the start (a fresh install,
    a restore). ``verifiers`` maps a role to its SCRAM-SHA-256 verifier
    (`app.mcp_server.db_role.scram_verifier`); a role absent keeps its password.
    """
    o, m, a, b = (quote_identifier(n) for n in (owner, migrator, runtime, backup))
    d = quote_identifier(database)
    statements: list[str] = []
    statements += _role_statement(owner, login=False, connection_limit=0)
    statements += _role_statement(migrator, login=True, connection_limit=MIGRATOR_CONNECTION_LIMIT)
    statements += _role_statement(runtime, login=True, connection_limit=RUNTIME_CONNECTION_LIMIT)
    statements += _role_statement(backup, login=True, connection_limit=BACKUP_CONNECTION_LIMIT)
    statements += [
        # PostgreSQL 16+: the migrator gets the owner's privileges only after
        # SET ROLE — never implicitly — and cannot grant the membership on.
        f"GRANT {o} TO {m} WITH INHERIT FALSE, SET TRUE, ADMIN FALSE",
        f"GRANT pg_read_all_data TO {b} WITH INHERIT TRUE, SET FALSE, ADMIN FALSE",
        # The owner owns the database, so schema public (owned by
        # pg_database_owner since PostgreSQL 15) is its, and migrations can
        # CREATE there and `ALTER DATABASE … SET jit` (core.0002).
        f"ALTER DATABASE {d} OWNER TO {o}",
        f"GRANT CONNECT ON DATABASE {d} TO {m}, {a}, {b}",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
    ]
    if previous_owner:
        statements.append(ownership_transfer_sql(from_role=previous_owner, to_role=owner))
    for role, verifier in sorted((verifiers or {}).items()):
        statements.append(f"ALTER ROLE {quote_identifier(role)} PASSWORD {quote_literal(verifier)}")
    return statements


def ownership_transfer_sql(*, from_role: str, to_role: str) -> str:
    """Every relation and non-extension routine in schema public, ``from_role`` → ``to_role``.

    REASSIGN OWNED BY refuses the bootstrap superuser ("required by the
    database system"), so object by object, schema public only. Sequences
    owned by a column move with their table and are skipped (ALTER on them is
    refused); indexes follow their table; extension members stay the
    extension's.
    """
    p = quote_literal(from_role)
    t = quote_literal(quote_identifier(to_role).strip('"'))
    return (
        "DO $$ DECLARE r record; BEGIN "  # noqa: S608 - validated identifiers
        "FOR r IN SELECT c.relname, c.relkind FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','S','f') "
        f"AND pg_get_userbyid(c.relowner) = {p} "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend dep WHERE dep.objid = c.oid "
        "AND dep.classid = 'pg_class'::regclass AND dep.deptype IN ('a','i') "
        "AND c.relkind = 'S') "
        "LOOP "
        "EXECUTE format('ALTER %s public.%I OWNER TO %I', "
        "CASE r.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW' "
        "WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' "
        f"ELSE 'TABLE' END, r.relname, {t}); "
        "END LOOP; "
        "FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid = p.pronamespace "
        "LEFT JOIN pg_depend dep ON dep.objid = p.oid AND dep.deptype = 'e' "
        f"WHERE n.nspname = 'public' AND pg_get_userbyid(p.proowner) = {p} "
        "AND dep.objid IS NULL LOOP "
        f"EXECUTE format('ALTER ROUTINE %s OWNER TO %I', r.sig, {t}); "
        "END LOOP; END $$"
    )


def rollback_sql(
    *,
    database: str,
    previous_owner: str,
    owner: str = OWNER_ROLE,
    runtime: str = RUNTIME_ROLE,
) -> list[str]:
    """Undo `bootstrap_sql` + `runtime_grants_sql` for one database (superuser).

    Ownership goes back to ``previous_owner`` and the runtime loses its grants;
    the roles themselves are left (they are cluster-wide and harmless without
    grants: drop them with DROP OWNED BY + DROP ROLE once no database uses them).
    The MCP roles' default privileges are re-asserted afterwards by their own
    commands with ``--owner <previous owner>``.
    """
    o, a, d = quote_identifier(owner), quote_identifier(runtime), quote_identifier(database)
    pr = quote_identifier(previous_owner)
    return [
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public REVOKE ALL ON TABLES FROM {a}",
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {a}",
        f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {a}",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {a}",
        ownership_transfer_sql(from_role=owner, to_role=previous_owner),
        f"ALTER DATABASE {d} OWNER TO {pr}",
    ]


def runtime_grants_sql(
    *,
    append_only: Sequence[AppendOnly],
    owner: str = OWNER_ROLE,
    runtime: str = RUNTIME_ROLE,
) -> list[str]:
    """What the owner runs after every migrate: the runtime's grants, re-asserted.

    Everything is revoked first and given back, so a privilege somebody added
    by hand (TRUNCATE, TRIGGER, a write on an append-only table) is gone after
    the next release. Runs as the owner, not a superuser: an owner may grant
    and revoke on its own objects.
    """
    o, a = quote_identifier(owner), quote_identifier(runtime)
    tables = ", ".join(RUNTIME_TABLE_PRIVILEGES)
    sequences = ", ".join(RUNTIME_SEQUENCE_PRIVILEGES)
    statements = [
        f"GRANT USAGE ON SCHEMA public TO {a}",
        f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {a}",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {a}",
        f"GRANT {tables} ON ALL TABLES IN SCHEMA public TO {a}",
        f"GRANT {sequences} ON ALL SEQUENCES IN SCHEMA public TO {a}",
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public REVOKE ALL ON TABLES FROM {a}",
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public GRANT {tables} ON TABLES TO {a}",
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public "
        f"GRANT {sequences} ON SEQUENCES TO {a}",
    ]
    for guarded in append_only:
        if guarded.revoked:
            statements.append(
                f"REVOKE {', '.join(guarded.revoked)} ON TABLE "
                f"{quote_identifier(guarded.table)} FROM {a}"
            )
    return statements


# -- what a runtime process checks about itself ------------------------------------


def runtime_privilege_problems(cursor: Any) -> list[str]:
    """Why the connected role is not a least-privilege runtime role, or [].

    Catalogue reads only. Each problem names an attribute, a privilege or a
    table, never a value.
    """
    problems: list[str] = []
    cursor.execute(
        "SELECT r.rolname, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls, "
        "r.rolreplication, "
        "(SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) "
        "FROM pg_roles r WHERE r.rolname = current_user"
    )
    row = cursor.fetchone()
    if row is None:  # pragma: no cover - current_user always has a pg_roles row
        return ["the connected role is not in pg_roles"]
    name, superuser, createrole, createdb, bypassrls, replication, memberships = row
    for flag, label in (
        (superuser, "SUPERUSER"),
        (createrole, "CREATEROLE"),
        (createdb, "CREATEDB"),
        (bypassrls, "BYPASSRLS"),
        (replication, "REPLICATION"),
    ):
        if flag:
            problems.append(f"role {name} has {label}")
    if memberships:
        problems.append(f"role {name} is a member of {memberships} other role(s)")
    cursor.execute(
        "SELECT has_database_privilege(current_user, current_database(), 'CREATE'), "
        "has_schema_privilege(current_user, 'public', 'CREATE'), "
        "pg_get_userbyid((SELECT datdba FROM pg_database "
        "WHERE datname = current_database())) = current_user"
    )
    db_create, schema_create, owns_database = cursor.fetchone()
    if owns_database:
        problems.append(f"role {name} owns the database")
    if db_create:
        problems.append(f"role {name} may CREATE in the database")
    if schema_create:
        problems.append(f"role {name} may CREATE in schema public")
    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','S') "
        "AND pg_get_userbyid(c.relowner) = current_user ORDER BY 1"
    )
    owned = [r[0] for r in cursor.fetchall()]
    if owned:
        problems.append(
            f"role {name} owns {len(owned)} relation(s) in public and could ALTER, DROP or "
            f"DISABLE TRIGGER on them: {', '.join(owned[:3])}{' …' if len(owned) > 3 else ''}"
        )
    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r','p') "
        "AND pg_get_userbyid(c.relowner) <> current_user "
        "AND has_table_privilege(current_user, c.oid, 'TRUNCATE,TRIGGER,REFERENCES') "
        "ORDER BY 1"
    )
    ddlish = [r[0] for r in cursor.fetchall()]
    if ddlish:
        problems.append(
            f"role {name} may TRUNCATE, REFERENCE or add triggers to {len(ddlish)} table(s)"
        )
    for guarded in append_only_tables(cursor):
        held = [
            privilege
            for privilege in guarded.revoked
            if _has_table_privilege(cursor, guarded.table, privilege)
        ]
        if held:
            problems.append(f"role {name} holds {'/'.join(held)} on append-only {guarded.table}")
    return problems


def _has_table_privilege(cursor: Any, table: str, privilege: str) -> bool:
    cursor.execute(
        "SELECT has_table_privilege(current_user, c.oid, %s) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = %s",
        [privilege, table],
    )
    row = cursor.fetchone()
    return bool(row and row[0])

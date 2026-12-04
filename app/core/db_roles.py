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
  or DISABLE TRIGGER; it holds no TRUNCATE, REFERENCES or TRIGGER and may not
  `SET session_replication_role`, so the shared append-only trigger
  (`core_reject_mutation`) is always asked and always refuses; it is a member
  of no role. It keeps UPDATE/DELETE on the append-only tables on purpose:
  Django's delete collector issues `DELETE … WHERE fk IN (…)` on them even
  when no row matches (r107 Teema deletion), and a privilege refusal fails
  that empty statement where the row trigger never fires (TQ-B prototype,
  2026-12-04: 65 test failures from the revoke).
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
  covered and a privilege added by hand is gone.
* `runtime_privilege_problems` — what a runtime process checks about the role
  it is connected as (juristid.W059).
"""

from __future__ import annotations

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

#: The privileges the runtime holds on every application table and sequence.
RUNTIME_TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
RUNTIME_SEQUENCE_PRIVILEGES = ("USAGE", "SELECT")

#: The shared append-only trigger function (core.0001). A table whose BEFORE
#: UPDATE (or DELETE) row trigger calls it can never be updated (or deleted
#: from) by anybody whose session fires triggers — which the runtime cannot
#: change, as it neither owns the table nor may set session_replication_role.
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
    def refused(self) -> tuple[str, ...]:
        return tuple(
            privilege
            for privilege, refused in (
                ("UPDATE", self.refuses_update),
                ("DELETE", self.refuses_delete),
            )
            if refused
        )


# -- administrative commands after the split -----------------------------------------
#
# `mcp_db_role --apply` and `mcp_writer_db_role --apply` were written for a `web`
# that connects as the bootstrap superuser: they create or narrow a role and set
# `temp_file_limit`, both superuser work. After stage 2 of the cutover `web`
# connects as `juristid_app`, and the same command line would fail half-way
# through PostgreSQL with a generic refusal. These two say so first, by name,
# and point at the path that works (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md,
# «Administrative commands after the split»).

#: The last line every role-SQL generator prints (database_roles --print-*,
#: mcp_db_role / mcp_writer_db_role --print-sql). scripts/deploy/juristid-role-sql.sh
#: runs a generated file only when it ends with this line, so an interrupted
#: generator's prefix is never executed as if it were the whole (PR #792, P3-01).
SQL_COMPLETE_MARKER = "-- juristid-sql: complete"

AFTER_SPLIT_DOC = (
    "deploy/unraid-main/DATABASE-ROLE-CUTOVER.md, «Administrative commands after the split»"
)


def owner_refusal(owner: str) -> str | None:
    """Why `owner` cannot be the MCP roles' grantor, or None.

    Without `--owner`, the commands take the connected login as the owner; after
    the split that is the runtime role, which owns nothing, so every GRANT would
    be a no-op warning and the printed SQL would be wrong. Refused by name.
    """
    if owner in (RUNTIME_ROLE, MIGRATOR_ROLE, BACKUP_ROLE):
        return (
            f"{owner} owns no table after the database-role split, so it cannot be the "
            f"owner these grants are made as. Pass --owner {OWNER_ROLE} ({AFTER_SPLIT_DOC})."
        )
    return None


def apply_refusal(cursor: Any, *, command: str) -> str | None:
    """Why `<command> --apply` cannot run on this connection, or None.

    Asked before anything is executed, so a refusal changes nothing.
    """
    cursor.execute("SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user")
    row = cursor.fetchone()
    if row is None or row[1]:
        return None
    return (
        f"{command} --apply creates or narrows a role and sets temp_file_limit, which only a "
        f"superuser can do; this connection is {row[0]}, not a superuser. After the "
        f"database-role cutover web connects as {RUNTIME_ROLE}: pipe `{command} --print-sql "
        f"--owner {OWNER_ROLE} [--password-stdin]` into psql as the bootstrap superuser over "
        "the db container's local socket (with --password-stdin the password is printed only "
        f"as its SCRAM-SHA-256 verifier; psql's \\password works too) ({AFTER_SPLIT_DOC}). "
        "Nothing was changed."
    )


def append_only_tables(cursor: Any, *, enabled_only: bool = True) -> list[AppendOnly]:
    """The tables in schema public a `core_reject_mutation` trigger guards.

    With ``enabled_only=False`` the triggers that are switched off (``D``) or
    fire only in replica sessions (``R``) are listed instead.
    (`runtime_privilege_problems` checks every trigger in public, not only these.)
    """
    states = ["O", "A"] if enabled_only else ["D", "R"]
    cursor.execute(
        "SELECT c.relname, bool_or((t.tgtype & %s) <> 0), bool_or((t.tgtype & %s) <> 0) "
        "FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_proc p ON p.oid = t.tgfoid "
        "WHERE NOT t.tgisinternal AND t.tgenabled::text = ANY(%s) AND n.nspname = 'public' "
        "AND p.proname = %s GROUP BY c.relname ORDER BY c.relname",
        [_TG_UPDATE, _TG_DELETE, states, APPEND_ONLY_FUNCTION],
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
    owner: str = OWNER_ROLE,
    runtime: str = RUNTIME_ROLE,
) -> list[str]:
    """What the owner runs after every migrate: the runtime's grants, re-asserted.

    Everything is revoked first and given back, so a privilege somebody added
    by hand (TRUNCATE, TRIGGER, REFERENCES) is gone after the next release.
    Runs as the owner, not a superuser: an owner may grant and revoke on its
    own objects.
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
        # The migration ledger is the migrator's alone: the runtime may read it
        # (migration_plan, readiness) but not write a row that says a migration
        # ran when it did not, or delete one so it runs again (TQ-B C3).
        "DO $$ BEGIN IF to_regclass('public.django_migrations') IS NOT NULL THEN "
        f"EXECUTE 'REVOKE INSERT, UPDATE, DELETE ON TABLE public.django_migrations FROM {a}'; "
        "END IF; END $$",
    ]
    return statements


#: Relations whose runtime privileges are not RUNTIME_TABLE_PRIVILEGES: the
#: runtime reads them and nothing more.
RUNTIME_READ_ONLY_TABLES = frozenset({"django_migrations"})


def expected_runtime_privileges(relname: str, relkind: str) -> frozenset[str]:
    """The exact privileges the runtime holds on one relation after the grants."""
    if relkind == "S":
        return frozenset(RUNTIME_SEQUENCE_PRIVILEGES)
    if relname in RUNTIME_READ_ONLY_TABLES:
        return frozenset({"SELECT"})
    return frozenset(RUNTIME_TABLE_PRIVILEGES)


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
    cursor.execute(
        "SELECT has_parameter_privilege(current_user, 'session_replication_role', 'SET')"
    )
    (replication_role,) = cursor.fetchone()
    if replication_role:
        problems.append(
            f"role {name} may SET session_replication_role and so skip every append-only trigger"
        )
    cursor.execute(
        "SELECT has_table_privilege(current_user, c.oid, 'INSERT,UPDATE,DELETE') "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = 'django_migrations'"
    )
    ledger = cursor.fetchone()
    if ledger is not None and ledger[0]:
        problems.append(
            f"role {name} may write django_migrations and so mark a migration applied or unapplied"
        )
    # Owning a guard *function* is as good as owning the table: CREATE OR
    # REPLACE turns core_reject_mutation() (or any evidence/identity guard)
    # into a no-op without switching a trigger off (verify-B N-1).
    cursor.execute(
        "SELECT 'function ' || p.proname FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE p.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
        "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
        "UNION ALL SELECT 'schema ' || n.nspname FROM pg_namespace n "
        "WHERE n.nspowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
        "UNION ALL SELECT 'type ' || t.typname FROM pg_type t "
        "JOIN pg_namespace n ON n.oid = t.typnamespace "
        "WHERE t.typowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
        "AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND t.typrelid = 0 "
        "ORDER BY 1"
    )
    other = [r[0] for r in cursor.fetchall()]
    if other:
        problems.append(
            f"role {name} owns {len(other)} function(s), schema(s) or type(s) and could "
            f"replace a guard: {', '.join(other[:3])}{' …' if len(other) > 3 else ''}"
        )
    # Every non-internal trigger in public, not only core_reject_mutation's:
    # the evidence, identity and raw-provenance guards too (verify-B N-2).
    cursor.execute(
        "SELECT c.relname || '.' || t.tgname FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE NOT t.tgisinternal AND n.nspname = 'public' AND t.tgenabled IN ('D', 'R') "
        "ORDER BY 1"
    )
    switched_off = [r[0] for r in cursor.fetchall()]
    if switched_off:
        problems.append(
            f"{len(switched_off)} trigger(s) in public are switched off: "
            f"{', '.join(switched_off[:3])}{' …' if len(switched_off) > 3 else ''}"
        )
    return problems


def runtime_grant_problems(cursor: Any, *, owner: str, runtime: str) -> list[str]:
    """What `--apply-runtime-grants` failed to achieve, or [] (verify-B N-3).

    `GRANT … ON ALL TABLES` only *warns* for a relation the owner does not own
    (one a superuser created by hand), so the command checks its result: every
    relation in public that is not an extension's belongs to ``owner``, and
    ``runtime`` holds EXACTLY `expected_runtime_privileges` on each: every one of
    SELECT, INSERT, UPDATE and DELETE on a table or view (not any one of them),
    USAGE and SELECT on a sequence, SELECT alone on django_migrations, and
    nothing else (no TRUNCATE, REFERENCES, TRIGGER, sequence UPDATE).
    """
    checked = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    table_columns = ", ".join(f"has_table_privilege(%s, c.oid, '{p}')" for p in checked)
    cursor.execute(
        "SELECT c.relname, pg_get_userbyid(c.relowner), c.relkind, "  # noqa: S608 - fixed privilege names
        "CASE WHEN c.relkind = 'S' THEN ARRAY["
        "has_sequence_privilege(%s, c.oid, 'USAGE'), "
        "has_sequence_privilege(%s, c.oid, 'SELECT'), "
        "has_sequence_privilege(%s, c.oid, 'UPDATE')] "
        f"ELSE ARRAY[{table_columns}] END "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_depend d ON d.objid = c.oid AND d.deptype = 'e' "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','S') "
        "AND d.objid IS NULL ORDER BY 1",
        [runtime] * (3 + len(checked)),
    )
    foreign: list[str] = []
    missing: list[str] = []
    excess: list[str] = []
    for relname, relowner, kind, flags in cursor.fetchall():
        if relowner != owner:
            foreign.append(f"{relname} ({relowner})")
            continue
        names = ("USAGE", "SELECT", "UPDATE") if kind == "S" else checked
        held = {privilege for privilege, flag in zip(names, flags, strict=False) if flag}
        expected = expected_runtime_privileges(relname, kind)
        if expected - held:
            missing.append(f"{relname} ({', '.join(sorted(expected - held))})")
        if held - expected:
            excess.append(f"{relname} ({', '.join(sorted(held - expected))})")
    problems = []
    if foreign:
        problems.append(
            f"{len(foreign)} relation(s) in public are not owned by {owner}, so the runtime "
            f"was not granted them: {', '.join(foreign[:5])}{' …' if len(foreign) > 5 else ''}"
        )
    if missing:
        problems.append(
            f"{runtime} lacks its privileges on {len(missing)} relation(s): "
            f"{', '.join(missing[:5])}{' …' if len(missing) > 5 else ''}"
        )
    if excess:
        problems.append(
            f"{runtime} holds more than its privileges on {len(excess)} relation(s): "
            f"{', '.join(excess[:5])}{' …' if len(excess) > 5 else ''}"
        )
    return problems


# -- who is connected, and is that the design (P2-01) -------------------------------
#
# Two kinds of process connect to the application's database, and the design
# holds each to an exact identity, not merely to an absence of danger:
#
# * a **runtime** process (web, every worker, the nightly steps, the monitor):
#   session_user = current_user = `juristid_app`, no SET ROLE, exactly the
#   runtime's grants (`runtime_grant_problems`: none missing, none extra, a
#   sequence's UPDATE included) and none of the dangers
#   `runtime_privilege_problems` names;
# * the **migration** process: the `migrate` service only, which compose marks
#   with JURISTID_PROCESS_ROLE=migrate in its own `environment:` (an env file
#   cannot override that key, and every application service sets its own):
#   session_user = `juristid_migrator`, current_user = `juristid_owner` after
#   the SET ROLE, the migrator and the owner in exactly their designed shape.
#
# POSTGRES_ASSUME_ROLE alone exempts nothing: a runtime process that has it is
# a finding, not a migration.
#
# Before the cutover the application connects as the bootstrap superuser; that
# is the known, owner-tracked state («pre-cutover»), reported as itself and not
# as drift, so nothing alerts on it until the owner splits the roles.

#: What `role_state` calls each situation (database_roles --status, the monitor).
STATE_PRE_CUTOVER = "pre-cutover"
STATE_SPLIT = "split"
STATE_DRIFT = "drift"
STATE_MIGRATION = "migration"
STATE_MIGRATION_DRIFT = "migration-drift"

MIGRATION_PROCESS_ROLE = "migrate"

#: The roles of the design; none of them may ever be a superuser.
DESIGNED_ROLES = frozenset({OWNER_ROLE, MIGRATOR_ROLE, RUNTIME_ROLE, BACKUP_ROLE})


@dataclass(frozen=True)
class RoleState:
    state: str
    session_user: str
    current_user: str
    problems: tuple[str, ...]

    @property
    def drifted(self) -> bool:
        """Genuine drift: not the known pre-cutover state, not the designed shape."""
        return self.state in (STATE_DRIFT, STATE_MIGRATION_DRIFT)


def _identity(cursor: Any) -> tuple[str, str, bool, str]:
    cursor.execute(
        "SELECT session_user, current_user, "
        "(SELECT rolsuper FROM pg_roles WHERE rolname = session_user), "
        "pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname = current_database()))"
    )
    session, current, superuser, db_owner = cursor.fetchone()
    return str(session), str(current), bool(superuser), str(db_owner)


_PRIVILEGED_ATTRIBUTES = (
    ("rolsuper", "SUPERUSER"),
    ("rolcreaterole", "CREATEROLE"),
    ("rolcreatedb", "CREATEDB"),
    ("rolbypassrls", "BYPASSRLS"),
    ("rolreplication", "REPLICATION"),
)


def _role_row(cursor: Any, name: str) -> dict[str, Any] | None:
    cursor.execute(
        "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, "
        "rolreplication, rolinherit, rolconnlimit FROM pg_roles WHERE rolname = %s",
        [name],
    )
    row = cursor.fetchone()
    if row is None:
        return None
    keys = (
        "rolcanlogin",
        "rolsuper",
        "rolcreaterole",
        "rolcreatedb",
        "rolbypassrls",
        "rolreplication",
        "rolinherit",
        "rolconnlimit",
    )
    return dict(zip(keys, row, strict=True))


def _memberships(cursor: Any, name: str) -> list[tuple[str, bool, bool, bool]]:
    """(parent, inherit, set, admin) for every role ``name`` is a member of (PostgreSQL 16+)."""
    cursor.execute(
        "SELECT g.rolname, m.inherit_option, m.set_option, m.admin_option "
        "FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
        "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = %s ORDER BY 1",
        [name],
    )
    return [(str(p), bool(i), bool(s), bool(a)) for p, i, s, a in cursor.fetchall()]


def _attribute_problems(name: str, row: dict[str, Any]) -> list[str]:
    return [f"role {name} has {label}" for key, label in _PRIVILEGED_ATTRIBUTES if row[key]]


def migration_shape_problems(
    cursor: Any, *, migrator: str = MIGRATOR_ROLE, owner: str = OWNER_ROLE
) -> list[str]:
    """Why the migrator or the owner is not exactly its designed shape, or []."""
    problems: list[str] = []
    row = _role_row(cursor, migrator)
    if row is None:
        return [f"role {migrator} does not exist"]
    problems += _attribute_problems(migrator, row)
    if not row["rolcanlogin"]:
        problems.append(f"role {migrator} cannot log in")
    if row["rolinherit"]:
        problems.append(f"role {migrator} is INHERIT (designed NOINHERIT)")
    if row["rolconnlimit"] != MIGRATOR_CONNECTION_LIMIT:
        problems.append(
            f"role {migrator} has CONNECTION LIMIT {row['rolconnlimit']} "
            f"(designed {MIGRATOR_CONNECTION_LIMIT})"
        )
    memberships = _memberships(cursor, migrator)
    if memberships != [(owner, False, True, False)]:
        shown = ", ".join(
            f"{p} (inherit {'on' if i else 'off'}, set {'on' if s else 'off'}, "
            f"admin {'on' if a else 'off'})"
            for p, i, s, a in memberships
        )
        problems.append(
            f"role {migrator}'s memberships are [{shown or 'none'}], designed exactly "
            f"{owner} (inherit off, set on, admin off)"
        )
    owner_row = _role_row(cursor, owner)
    if owner_row is None:
        problems.append(f"role {owner} does not exist")
    else:
        problems += _attribute_problems(owner, owner_row)
        if owner_row["rolcanlogin"]:
            problems.append(f"role {owner} can log in (designed NOLOGIN)")
        if _memberships(cursor, owner):
            problems.append(f"role {owner} is a member of another role")
    return problems


def runtime_shape_problems(
    cursor: Any, *, runtime: str = RUNTIME_ROLE, owner: str = OWNER_ROLE
) -> list[str]:
    """Why the connected runtime session is not exactly the designed runtime, or []."""
    session, current, _superuser, _db_owner = _identity(cursor)
    problems: list[str] = []
    if session != runtime:
        problems.append(f"the session logs in as {session}, designed {runtime}")
    if current != session:
        problems.append(
            f"the session acts as {current} after SET ROLE; a runtime process assumes no role"
        )
    problems += runtime_privilege_problems(cursor)
    row = _role_row(cursor, current)
    if row is not None and current == runtime:
        if row["rolinherit"]:
            problems.append(f"role {runtime} is INHERIT (designed NOINHERIT)")
        if row["rolconnlimit"] != RUNTIME_CONNECTION_LIMIT:
            problems.append(
                f"role {runtime} has CONNECTION LIMIT {row['rolconnlimit']} "
                f"(designed {RUNTIME_CONNECTION_LIMIT})"
            )
    problems += runtime_grant_problems(cursor, owner=owner, runtime=current)
    return problems


def role_state(cursor: Any, *, process_role: str, assume_role: str) -> RoleState:
    """Classify this process's connection (catalogue reads only).

    ``process_role`` is JURISTID_PROCESS_ROLE; ``assume_role`` the configured
    POSTGRES_ASSUME_ROLE (empty: none).
    """
    session, current, superuser, _db_owner = _identity(cursor)
    if process_role == MIGRATION_PROCESS_ROLE:
        problems: list[str] = []
        if not assume_role:
            problems.append(
                "the migration process has no POSTGRES_ASSUME_ROLE: it would create objects "
                "as its login, not as the owner"
            )
        if session != MIGRATOR_ROLE:
            problems.append(f"the migration process logs in as {session}, designed {MIGRATOR_ROLE}")
        if current != OWNER_ROLE:
            problems.append(f"the migration process acts as {current}, designed {OWNER_ROLE}")
        problems += migration_shape_problems(cursor)
        state = STATE_MIGRATION_DRIFT if problems else STATE_MIGRATION
        return RoleState(state, session, current, tuple(problems))
    if assume_role:
        # The migration exception is the migrate service's alone (compose marks it).
        problems = [
            f"a runtime process has POSTGRES_ASSUME_ROLE={assume_role}: only the migrate "
            "service (JURISTID_PROCESS_ROLE=migrate) may SET ROLE"
        ]
        problems += runtime_shape_problems(cursor)
        return RoleState(STATE_DRIFT, session, current, tuple(problems))
    if superuser and session == current and session not in DESIGNED_ROLES:
        # The bootstrap superuser: before the split, or after stage 1 and before
        # stage 2 (the roles exist, web not yet switched). Known and owner-tracked
        # (W059). A *designed* role that is a superuser is drift, below.
        return RoleState(
            STATE_PRE_CUTOVER, session, current, tuple(runtime_privilege_problems(cursor))
        )
    problems = runtime_shape_problems(cursor)
    return RoleState(STATE_DRIFT if problems else STATE_SPLIT, session, current, tuple(problems))

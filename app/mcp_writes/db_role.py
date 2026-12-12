"""The `mcp-writer` process's own PostgreSQL role: it prepares and reports, it never executes.

The write gateway (`mcp-writer`, docs/adr/0189) is reachable, through `mcp`,
from the AI client's side. Since format 2 (SEC-009, docs/adr/0234) it executes
nothing: a change is saved by Juristid's approval page on `web`, in the same
transaction as its person's approval. So the role it connects as,
`juristid_mcp_writer`, holds no write privilege on any business table, cannot
change a proposal once stored, and cannot forge an approval:

* **LOGIN**, and NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOINHERIT,
  NOREPLICATION, NOBYPASSRLS; a member of no role (a member can `SET ROLE` to
  the owner, NOINHERIT or not) and the owner of nothing;
* no CREATE on the database or on schema public, no TRUNCATE, REFERENCES or
  TRIGGER anywhere: no DDL, no bulk wipe;
* SELECT **only** on the tables `READABLE` names (since r106, SEC-FOLLOWUPS
  C(2)): what the gateway reads to verify a token, keep its own books and
  resolve and preview a proposed change — 20 of the schema's ~180. Credential
  tables (sign-in secrets, MCP authenticators, the cache, sessions) and every
  other app's data are not readable at all, and a SELECT anywhere outside
  `READABLE` is a start-up error (juristid.E050);
* INSERT / UPDATE **only** as `WRITE_ALLOWLIST` states, which is exactly the
  gateway's own bookkeeping (`GATEWAY_WRITES`): it *inserts* a proposal (no
  UPDATE: what a proposal proposes and how it ends are written by `web`, and a
  database trigger refuses any change to what it proposes, by anyone),
  appends events and security audit rows, and counts its budgets. Proven by
  running the gateway's own suites under this very role
  (tests/test_mcp_writer_role_runs_*.py) and by the refusals in
  tests/test_mcp_writer_cannot.py;
* **no write, ever**, on the tables `DENIED_WRITE_PREFIXES` and
  `DENIED_WRITE_TABLES` name: accounts and their credentials and second
  factors, every MCP grant, token, authenticator, code, throttle and event,
  the approvals (only `web` writes an approval — that row *is* the human's
  consent), and Django's own tables — and, since format 2, **no business
  table** either: a write privilege anywhere outside `WRITE_ALLOWLIST` is a
  start-up error (juristid.E050);
* role settings applied at every login: `statement_timeout` and
  `idle_in_transaction_session_timeout` = `MCP_WRITE_CALL_TIMEOUT_SECONDS`,
  `temp_file_limit` (superuser-only to raise) and a `CONNECTION LIMIT`.

Future tables a migration adds are neither readable nor writable: the role
has no default privilege. A new table the gateway must read goes into
`READABLE` (the writer-role suites, tests/test_mcp_writer_role_runs_*.py, fail
with `permission denied` until it does). Re-running ``manage.py mcp_writer_db_role --apply``
after a release re-asserts the role: everything is revoked and exactly this
module's grants are given back, so the r94 role's business-table writes are
removed by the first run of this release's command (docs/mcp/OPERATIONS.md,
«Writer role after r96»).

`privilege_problems_writer` is what the `mcp-writer` process checks about the
role it is connected as before it serves anything (juristid.E050): each
problem names a privilege or a table, never a value.

The helpers that do not depend on which role this is — identifier quoting, the
SCRAM-SHA-256 verifier, setting parsers — are the Phase-1 role's
(`app.mcp_server.db_role`), imported rather than copied.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.mcp_server import db_role as read_role
from app.mcp_server.db_role import (
    quote_identifier,
    quote_literal,
    scram_verifier,
    valid_identifier,
)

__all__ = [
    "CONNECTION_LIMIT",
    "DEFAULT_ROLE",
    "DENIED_WRITE_PREFIXES",
    "DENIED_WRITE_TABLES",
    "FORMER_BUSINESS_WRITES",
    "GATEWAY_WRITES",
    "READABLE",
    "REQUIRED_READABLE",
    "TEMP_FILE_LIMIT",
    "WITHHELD_TABLES",
    "WRITE_ALLOWLIST",
    "existing_allowlist",
    "existing_readable",
    "privilege_problems_writer",
    "quote_identifier",
    "quote_literal",
    "role_settings",
    "role_sql",
    "scram_verifier",
    "valid_identifier",
    "withheld_existing",
]

#: The role name the deployment uses unless told otherwise.
DEFAULT_ROLE = "juristid_mcp_writer"

#: Readable by nobody but `web`: a session key is a signed-in gate session.
WITHHELD_TABLES = ("django_session",)

#: The gateway's own bookkeeping (CONTRACT §5; SEC-009/SEC-014). A proposal is
#: inserted at prepare and never updated by the gateway (its status is moved
#: by `web`, and a trigger keeps what it proposes fixed); an event and a
#: security audit row are appended and never changed (append-only, so INSERT
#: alone); a budget counter is one upsert (INSERT … ON CONFLICT DO UPDATE).
GATEWAY_WRITES: dict[str, tuple[str, ...]] = {
    "mcp_writes_mcpwriteproposal": ("INSERT",),
    "mcp_writes_mcpwriteevent": ("INSERT",),
    "mcp_writes_mcpwritecounter": ("INSERT", "UPDATE"),
    # The gateway's security audit rows (a refused token, a refused commit),
    # append-only like the change history: INSERT alone.
    "audit_securityauditevent": ("INSERT",),
    # The call log (docs/adr/0252): the `mcp` process holds a read-only role, so the gateway
    # appends one row per tool call for it. INSERT alone: only `web` deletes, after the retention.
    "mcp_writes_mcptoolcall": ("INSERT",),
}

#: Table → the write privileges the role holds on it, and nothing else: the
#: gateway's own tables. Until r94 this also listed every business table the
#: approved operations' canonical services write (the gateway executed them at
#: commit); since format 2 the approval page on `web` executes, and those
#: privileges are exactly what a compromised gateway must not have.
WRITE_ALLOWLIST: dict[str, tuple[str, ...]] = dict(GATEWAY_WRITES)

#: What the r94 role could write and this one cannot — the business tables the
#: approved operations' canonical services write, now only from `web`. Kept by
#: name so the role check and tests/test_mcp_writer_cannot.py can say so.
FORMER_BUSINESS_WRITES = (
    "matters_matter",
    "matters_matterreferencesequence",
    # Juristid's own «J-YYYY-NNN» counter (docs/adr/0241, 2026-11-30): never
    # granted to the writer; named so `is_denied` refuses it like Lovable's.
    "matters_nativematterreferencesequence",
    "matters_matterassignmentnotice",
    "matters_entry",
    "matters_mattersaveonce",
    "matters_matterprocedurallink",
    "matters_matterresponsedeadline",
    "workflow_nextaction",
    "workflow_matterplanstep",
    "workflow_opinionfollowup",
    "intelligence_matterimportantdate",
    "audit_changeevent",
    "search_searchdocument",
    # Never granted to any writer role: named since r101 because the approved
    # `set_next_action`'s canonical `Muuda` moves a reworded step's deadline
    # notices to its replacement (audit r99 FUNA-02), so the name keeps the
    # never-writable guarantee explicit for it too.
    "notifications_deadlinenotification",
)

#: Never writable, whatever the allow-list is later edited to say. A prefix
#: covers every table an app has now and adds later.
DENIED_WRITE_PREFIXES = (
    # Users, roles, capabilities, local credentials, MFA secrets.
    "accounts_",
    # Grants, tokens, authenticators, authorization codes, throttles, events.
    "mcp_access_",
    # Sessions, migrations, content types, admin log, the cache table.
    "django_",
    # Django's own groups and permissions.
    "auth_",
)
DENIED_WRITE_TABLES = (
    # The human's consent. Only `web` creates it, on Juristid's own page, with
    # the person's authenticator; the gateway reads it and must not forge one.
    "mcp_writes_mcpwriteapproval",
)

#: What the gateway must read: the token, its grant and its account (it
#: verifies the bearer token itself), and the approval it executes on.
REQUIRED_READABLE = (
    *read_role.REQUIRED_READABLE,
    "mcp_writes_mcpwriteapproval",
    "mcp_writes_mcpwriteproposal",
)

#: Every table the role may SELECT, and no other (SEC-FOLLOWUPS C(2), r106).
#: Recorded by running the gateway's suites under the role and proven by
#: re-running them with exactly these readable (tests/test_mcp_writer_role_runs_*.py
#: make their role with `role_sql`, so CI proves it on every change).
READABLE = (
    # Token verification (`writer_for`), the proposal and the approval it reports.
    *REQUIRED_READABLE,
    # Its own bookkeeping: INSERT … RETURNING and the counter upsert read back.
    "mcp_writes_mcpwriteevent",
    "mcp_writes_mcpwritecounter",
    "audit_securityauditevent",
    "mcp_writes_mcptoolcall",
    # Operations' prepare/state: the Teema, its step, deadline, addressee, submission.
    "matters_matter",
    "matters_matterprocedurallink",
    "matters_matterresponsedeadline",
    "workflow_nextaction",
    "workflow_stagevocabulary",
    "organisations_organisation",
    "submissions_submission",
    # The Lovable hold checks a prepare runs (a held Teema is refused).
    "legacy_import_currentregisterstate",
    "legacy_import_lovablesynccohort",
    "legacy_import_lovablesynccontrol",
    "legacy_import_lovablesyncstate",
    # `Matter.objects.visible_to` → the person's active break-glass grant
    # (app/core/authorization.py), for a role that may rely on one.
    "accounts_breakglassgrant",
)

#: MCP_WRITE_MAX_CONCURRENT_CALLS (2) worker threads, the healthcheck, an
#: operator's `manage.py` in the container, and headroom — few enough that a
#: runaway cannot starve `web`.
CONNECTION_LIMIT = 8

#: The writer sorts nothing large; a quarter of the read role's bound.
TEMP_FILE_LIMIT = "64MB"
TEMP_FILE_LIMIT_KB = 64 * 1024

#: `MCP_WRITE_CALL_TIMEOUT_SECONDS`' default, for callers that do not pass one.
DEFAULT_STATEMENT_TIMEOUT_SECONDS = 30

_WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE")


def is_denied(table: str) -> bool:
    """A table the writer must never write, by name (a business table included, since r96)."""
    return (
        table in DENIED_WRITE_TABLES
        or table in FORMER_BUSINESS_WRITES
        or table.startswith(DENIED_WRITE_PREFIXES)
    )


def role_settings(*, statement_timeout_seconds: int) -> dict[str, str]:
    """The settings `role_sql` gives the role, as PostgreSQL stores them."""
    seconds = max(1, int(statement_timeout_seconds))
    return {
        "temp_file_limit": TEMP_FILE_LIMIT,
        "statement_timeout": f"{seconds}s",
        "idle_in_transaction_session_timeout": f"{seconds}s",
    }


def _validated_allowlist(allowlist: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
    checked: dict[str, tuple[str, ...]] = {}
    for table, privileges in allowlist.items():
        if not valid_identifier(table):
            raise ValueError(f"not a plain PostgreSQL identifier: {table!r}")
        if is_denied(table):
            raise ValueError(f"{table} is never writable by the MCP writer role")
        unknown = set(privileges) - set(_WRITE_PRIVILEGES)
        if unknown or not privileges:
            raise ValueError(f"{table}: write privileges must be among {_WRITE_PRIVILEGES}")
        checked[table] = tuple(p for p in _WRITE_PRIVILEGES if p in privileges)
    return checked


def role_sql(
    *,
    role: str,
    owner: str,
    database: str,
    password_verifier: str | None = None,
    connection_limit: int = CONNECTION_LIMIT,
    allowlist: Mapping[str, Sequence[str]] | None = None,
    withheld: Sequence[str] = WITHHELD_TABLES,
    readable: Sequence[str] | None = None,
    statement_timeout_seconds: int = DEFAULT_STATEMENT_TIMEOUT_SECONDS,
) -> list[str]:
    """The statements that make ``role`` the least-privilege writer, idempotently.

    Safe to run again after every release, and each run re-asserts everything:
    all table and sequence privileges are revoked, SELECT is granted back on
    exactly `READABLE`, then exactly the allow-listed writes — so a role somebody
    widened by hand is narrowed again. ``allowlist`` defaults to
    `WRITE_ALLOWLIST` and ``readable`` to `READABLE`; the command passes only the
    entries whose tables exist in this database (a GRANT on a missing table
    fails), see `existing_allowlist` and `existing_readable`.
    """
    r = quote_identifier(role)
    o = quote_identifier(owner)
    d = quote_identifier(database)
    grants = _validated_allowlist(WRITE_ALLOWLIST if allowlist is None else allowlist)
    reads = tuple(READABLE if readable is None else readable)
    for table in reads:
        if not valid_identifier(table) or table in withheld:
            raise ValueError(f"{table!r} is not a table the MCP writer may read")
    statements = [
        (
            "DO $$ BEGIN "  # noqa: S608 - validated identifiers, see quote_identifier
            f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {quote_literal(role)}) THEN "
            f"CREATE ROLE {r} LOGIN; "
            "END IF; END $$"
        ),
        (
            f"ALTER ROLE {r} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
            f"NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {int(connection_limit)}"
        ),
        # A member can SET ROLE to whatever it belongs to, NOINHERIT or not:
        # every membership somebody granted by hand is revoked.
        (
            "DO $$ DECLARE parent text; BEGIN "  # noqa: S608 - validated identifiers
            "FOR parent IN SELECT g.rolname FROM pg_auth_members m "
            "JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
            f"WHERE u.rolname = {quote_literal(role)} LOOP "
            f"EXECUTE format('REVOKE %I FROM %I', parent, {quote_literal(role)}); "
            "END LOOP; END $$"
        ),
        # A writer that was once given read-only-by-default (or anything else
        # by hand) starts clean; then the bounds.
        f"ALTER ROLE {r} RESET ALL",
        *(
            f"ALTER ROLE {r} SET {name} = {quote_literal(value)}"
            for name, value in role_settings(
                statement_timeout_seconds=statement_timeout_seconds
            ).items()
        ),
        f"GRANT CONNECT ON DATABASE {d} TO {r}",
        f"REVOKE CREATE ON DATABASE {d} FROM {r}",
        f"REVOKE CREATE ON SCHEMA public FROM {r}",
        f"GRANT USAGE ON SCHEMA public TO {r}",
        f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {r}",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {r}",
        # Future tables: neither readable nor writable by default (r106; until
        # then every new table became readable through a default SELECT).
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public REVOKE ALL ON TABLES FROM {r}",
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {o} IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {r}",
    ]
    if reads:
        statements.append(
            f"GRANT SELECT ON TABLE {', '.join(quote_identifier(t) for t in sorted(reads))} TO {r}"
        )
    statements += [f"REVOKE ALL ON TABLE {quote_identifier(table)} FROM {r}" for table in withheld]
    statements += [
        f"GRANT {', '.join(privileges)} ON TABLE {quote_identifier(table)} TO {r}"
        for table, privileges in sorted(grants.items())
    ]
    if password_verifier is not None:
        statements.append(f"ALTER ROLE {r} PASSWORD {quote_literal(password_verifier)}")
    return statements


def _existing(cursor: Any, names: Sequence[str]) -> set[str]:
    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname = ANY(%s)",
        [list(names)],
    )
    return {row[0] for row in cursor.fetchall()}


def withheld_existing(cursor: Any) -> list[str]:
    """The `WITHHELD_TABLES` that exist in this database."""
    return sorted(_existing(cursor, WITHHELD_TABLES))


def existing_readable(cursor: Any, readable: Sequence[str] | None = None) -> list[str]:
    """The `READABLE` tables that exist here (the rest wait for their migration)."""
    wanted = list(READABLE if readable is None else readable)
    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') "
        "AND c.relname = ANY(%s)",
        [wanted],
    )
    present = {row[0] for row in cursor.fetchall()}
    return [table for table in wanted if table in present]


def existing_allowlist(
    cursor: Any, allowlist: Mapping[str, Sequence[str]] | None = None
) -> dict[str, tuple[str, ...]]:
    """The allow-list's entries whose tables exist here (the rest wait for their migration)."""
    wanted = dict(WRITE_ALLOWLIST if allowlist is None else allowlist)
    present = _existing(cursor, list(wanted))
    return {table: tuple(wanted[table]) for table in wanted if table in present}


# -- what the `mcp-writer` process checks about itself ------------------------------


def privilege_problems_writer(cursor: Any, *, expected_role: str | None = None) -> list[str]:
    """Why the role this cursor is connected as is not the least-privilege writer, or [].

    Reads the catalogue only. ``expected_role``, when given, is the name the
    role must have (the deployment's `juristid_mcp_writer`).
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
    if expected_role is not None and name != expected_role:
        problems.append(f"the connected role is {name}, not {expected_role}")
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
        "has_schema_privilege(current_user, 'public', 'CREATE')"
    )
    db_create, schema_create = cursor.fetchone()
    if db_create:
        problems.append(f"role {name} may CREATE in the database")
    if schema_create:
        problems.append(f"role {name} may CREATE in schema public")

    cursor.execute(
        "SELECT c.relname, pg_get_userbyid(c.relowner) = current_user, "
        # INSERT and UPDATE may also be granted per column, which
        # has_table_privilege does not see: has_any_column_privilege does
        # (table-level grants included). REFERENCES likewise.
        "has_any_column_privilege(current_user, c.oid, 'INSERT'), "
        "has_any_column_privilege(current_user, c.oid, 'UPDATE'), "
        "has_table_privilege(current_user, c.oid, 'DELETE'), "
        "has_table_privilege(current_user, c.oid, 'TRUNCATE,TRIGGER') "
        "OR has_any_column_privilege(current_user, c.oid, 'REFERENCES') "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') "
        "ORDER BY c.relname"
    )
    owned: list[str] = []
    ddlish: list[str] = []
    denied: list[str] = []
    beyond: list[str] = []
    for table, owns, insert, update, delete, other in cursor.fetchall():
        if owns:
            owned.append(table)
        if other:
            ddlish.append(table)
        held = {
            p for p, flag in zip(_WRITE_PRIVILEGES, (insert, update, delete), strict=True) if flag
        }
        if held and is_denied(table):
            denied.append(f"{table} ({', '.join(sorted(held))})")
        elif held - set(WRITE_ALLOWLIST.get(table, ())):
            beyond.append(
                f"{table} ({', '.join(sorted(held - set(WRITE_ALLOWLIST.get(table, ()))))})"
            )
    for tables, label in (
        (owned, "owns"),
        (ddlish, "may TRUNCATE, REFERENCE or add triggers to"),
        (denied, "may write tables it must never write:"),
        (beyond, "may write beyond its allow-list:"),
    ):
        if tables:
            shown = ", ".join(tables[:5]) + (" …" if len(tables) > 5 else "")
            problems.append(f"role {name} {label} {len(tables)} table(s): {shown}")

    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'S' "
        "AND (pg_get_userbyid(c.relowner) = current_user "
        "OR has_sequence_privilege(current_user, c.oid, 'UPDATE')) ORDER BY c.relname"
    )
    sequences = [row[0] for row in cursor.fetchall()]
    if sequences:
        problems.append(
            f"role {name} owns or may set {len(sequences)} sequence(s): {', '.join(sequences[:5])}"
        )

    cursor.execute(
        "SELECT DISTINCT a.privilege_type FROM pg_default_acl d, aclexplode(d.defaclacl) a "
        "WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
        "ORDER BY 1"
    )
    defaults = [row[0] for row in cursor.fetchall()]
    if defaults:
        problems.append(
            f"role {name} is granted {', '.join(defaults)} on future objects by default"
        )

    problems += _readability_problems(cursor, name)
    problems += _required_write_problems(cursor, name)
    problems += _role_setting_problems(cursor, name)
    return problems


def _readability_problems(cursor: Any, name: str) -> list[str]:
    cursor.execute(
        "SELECT c.relname, has_table_privilege(current_user, c.oid, 'SELECT'), "
        "has_any_column_privilege(current_user, c.oid, 'SELECT') "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(%s)",
        [[*REQUIRED_READABLE, *WITHHELD_TABLES]],
    )
    problems = []
    for table, readable, any_column in cursor.fetchall():
        if table in WITHHELD_TABLES and any_column:
            problems.append(f"role {name} may SELECT {table}, which it never needs")
        elif table not in WITHHELD_TABLES and not readable:
            problems.append(f"role {name} cannot SELECT {table}")
    # Least privilege (r106): nothing readable beyond READABLE, not even a column.
    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') "
        "AND NOT (c.relname = ANY(%s)) "
        "AND has_any_column_privilege(current_user, c.oid, 'SELECT') ORDER BY c.relname",
        [[*READABLE, *REQUIRED_READABLE]],
    )
    beyond = [row[0] for row in cursor.fetchall() if row[0] not in WITHHELD_TABLES]
    if beyond:
        shown = ", ".join(beyond[:5]) + (" …" if len(beyond) > 5 else "")
        problems.append(f"role {name} may read beyond READABLE {len(beyond)} table(s): {shown}")
    return problems


def _required_write_problems(cursor: Any, name: str) -> list[str]:
    """The gateway's own tables must be writable as listed, where they exist.

    A release that adds them and forgets to re-run the command would otherwise
    start a gateway that refuses its first prepare.
    """
    problems = []
    for table, privileges in GATEWAY_WRITES.items():
        cursor.execute(
            "SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = %s",
            [table],
        )
        found = cursor.fetchone()
        if found is None:
            continue
        for privilege in privileges:
            cursor.execute(
                "SELECT has_table_privilege(current_user, %s::oid, %s)", [found[0], privilege]
            )
            if not cursor.fetchone()[0]:
                problems.append(f"role {name} cannot {privilege} {table}")
    return problems


def _role_setting_problems(cursor: Any, name: str) -> list[str]:
    """The role-level bounds `role_sql` sets, read from the catalogue, not `SHOW`."""
    cursor.execute(
        "SELECT s.setconfig FROM pg_db_role_setting s "
        "JOIN pg_roles r ON r.oid = s.setrole "
        "WHERE r.rolname = current_user AND s.setdatabase IN "
        "(0, (SELECT oid FROM pg_database WHERE datname = current_database())) "
        "ORDER BY s.setdatabase"
    )
    stored: dict[str, str] = {}
    for (config,) in cursor.fetchall():
        for item in config or []:
            key, _, value = str(item).partition("=")
            stored[key.strip().lower()] = value.strip()
    problems = []
    temp_kb = read_role._kilobytes(stored.get("temp_file_limit"))
    if temp_kb is None or temp_kb < 0 or temp_kb > TEMP_FILE_LIMIT_KB:
        problems.append(f"role {name} has no temp_file_limit of at most {TEMP_FILE_LIMIT}")
    for setting in ("statement_timeout", "idle_in_transaction_session_timeout"):
        milliseconds = read_role._milliseconds(stored.get(setting))
        if milliseconds is None or milliseconds <= 0:
            problems.append(f"role {name} has no {setting} as a role setting")
    cursor.execute("SELECT rolconnlimit FROM pg_roles WHERE rolname = current_user")
    (limit,) = cursor.fetchone()
    if limit < 0 or limit > CONNECTION_LIMIT:
        problems.append(f"role {name} has no CONNECTION LIMIT of at most {CONNECTION_LIMIT}")
    return problems

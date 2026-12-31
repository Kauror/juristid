"""SEC-08 (audit R99): the `mcp` reader role cannot read credential or sign-in tables.

`manage.py mcp_db_role --apply` gives the role `SELECT ON ALL TABLES` and then
revokes `db_role.WITHHELD_TABLES`. Until r103 that was `django_session` alone,
so the internet-reachable `mcp` process could read password-reset tokens,
recovery codes, sealed TOTP secrets, MCP enrolment links, authorization codes,
throttle rows and the database cache. The production fix was a one-off REVOKE;
this keeps it permanent: the command withholds them every time it runs, and
juristid.E047 refuses to start `mcp` while any of them is readable, even by one
column.

Same discipline as tests/test_mcp_db_role.py: the role is made by the command,
under a random name, committed (a second connection must see it) and dropped.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from django.db import connection
from psycopg import errors as pg_errors

from app.mcp_server import db_role
from app.mcp_writes import db_role as writer_role
from tests.test_mcp_db_role import _apply, _connect, _drop

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@pytest.fixture
def mcp_role() -> Iterator[tuple[str, str]]:
    """A role made by `manage.py mcp_db_role --apply`, as production makes it."""
    role = f"juristid_mcp_t{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    try:
        _apply(role, password)
        yield role, password
    finally:
        _drop(role)


#: Named here as well as in the module, so a later edit that drops one from
#: WITHHELD_TABLES fails this file instead of silently re-granting it.
SEC08_TABLES = (
    "accounts_accountcredentialtoken",
    "accounts_recoverycode",
    "accounts_totpdevice",
    "accounts_trustedsigninsource",
    "accounts_authenticationthrottle",
    "accounts_sharedgatethrottle",
    "mcp_access_mcpauthenticator",
    "mcp_access_mcpauthorizationcode",
    "mcp_access_mcpenrolmentlink",
    "mcp_access_mcpauthorizethrottle",
    "core_cache",
)


def _existing(names: tuple[str, ...]) -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = ANY(%s)",
            [list(names)],
        )
        return {row[0] for row in cursor.fetchall()}


@pytest.mark.django_db
def test_every_sec08_table_is_withheld_and_none_is_one_the_process_needs():
    assert set(SEC08_TABLES) <= set(db_role.WITHHELD_TABLES)
    assert "django_session" in db_role.WITHHELD_TABLES
    assert not set(db_role.WITHHELD_TABLES) & set(db_role.REQUIRED_READABLE)
    # The write gateway verifies the same tokens; nothing it must read is withheld.
    assert not set(db_role.WITHHELD_TABLES) & set(writer_role.REQUIRED_READABLE)


@pytest.mark.django_db
def test_every_withheld_table_exists_after_the_migrations():
    """A renamed table would drop out of the REVOKE silently (`withheld_existing`
    skips missing names), and the new name would be readable by default."""
    assert _existing(db_role.WITHHELD_TABLES) == set(db_role.WITHHELD_TABLES)
    assert sorted(db_role.WITHHELD_TABLES) == db_role.withheld_existing(connection.cursor())


@pytest.mark.parametrize("table", SEC08_TABLES)
def test_the_role_cannot_read_a_credential_table_even_with_read_only_off(mcp_role, table):
    role, password = mcp_role
    with _connect(role, password) as conn, conn.cursor() as cursor:
        cursor.execute("SET default_transaction_read_only = off")
        with pytest.raises(pg_errors.InsufficientPrivilege):
            cursor.execute(f"SELECT * FROM public.{table} LIMIT 1")  # noqa: S608 - fixed names


def test_the_role_still_reads_what_token_verification_needs(mcp_role):
    role, password = mcp_role
    with _connect(role, password) as conn, conn.cursor() as cursor:
        for table in (*db_role.REQUIRED_READABLE, "matters_matter", "accounts_breakglassgrant"):
            cursor.execute(f"SELECT count(*) FROM public.{table}")  # noqa: S608 - fixed names
            assert cursor.fetchone() is not None
        assert db_role.privilege_problems(cursor) == []


def test_the_role_reads_a_table_a_later_migration_adds_but_not_the_withheld(mcp_role):
    """The default privilege keeps new tables readable (as matters 0053's
    `matters_nativematterreferencesequence` was); the withheld stay withheld."""
    role, password = mcp_role
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE public.mcp_sec08_future (id integer)")
    try:
        with _connect(role, password) as conn, conn.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.mcp_sec08_future")
            cursor.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname = ANY(%s) "
                "AND has_any_column_privilege(current_user, c.oid, 'SELECT')",
                [list(db_role.WITHHELD_TABLES)],
            )
            assert cursor.fetchone()[0] == 0
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE public.mcp_sec08_future")


@pytest.mark.parametrize(
    "grant",
    [
        'GRANT SELECT ON TABLE public.accounts_recoverycode TO "{role}"',
        'GRANT SELECT (id) ON TABLE public.mcp_access_mcpenrolmentlink TO "{role}"',
        'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"',
    ],
    ids=["table", "one-column", "all-tables-as-before-r103"],
)
def test_e047_sees_a_regrant_and_applying_again_withholds_it(mcp_role, grant):
    """What the pre-r103 command (or the SEC-08 rollback) leaves behind: E047
    names it, and one `--apply` of this release narrows the role again."""
    role, password = mcp_role
    with connection.cursor() as cursor:
        cursor.execute(grant.format(role=role))
    with _connect(role, password) as conn, conn.cursor() as cursor:
        problems = db_role.privilege_problems(cursor)
    assert any("which it never needs" in problem for problem in problems), problems

    output = _apply(role, None)
    assert f"{len(db_role.WITHHELD_TABLES)} table(s) withheld" in output
    with _connect(role, password) as conn, conn.cursor() as cursor:
        assert db_role.privilege_problems(cursor) == []


def test_print_sql_revokes_every_withheld_table():
    import io

    from django.core.management import call_command

    out = io.StringIO()
    call_command("mcp_db_role", "--print-sql", "--role", "juristid_mcp", stdout=out)
    text = out.getvalue()
    for table in db_role.WITHHELD_TABLES:
        assert f'REVOKE ALL ON TABLE "{table}" FROM "juristid_mcp";' in text


#: Account and MCP-access tables the `mcp` process may read, each for a reason.
#: A new `accounts_*` or `mcp_access_*` table must be put here or in
#: WITHHELD_TABLES: the default privilege would otherwise make it readable to
#: `mcp` silently, credential or not.
READABLE_BY_DESIGN = {
    "accounts_user_mcp": "token verification and owners' names, no password hash (r106 view)",
    "accounts_user_groups": "Django's m2m beside the user; no secret",
    "accounts_user_user_permissions": "Django's m2m beside the user; no secret",
    "accounts_breakglassgrant": "record visibility for the token's person",
    "accounts_disclosurepreference": "presentation state (folded blocks); no secret",
    "accounts_chartviewpreference": "presentation state (chart views); no secret",
    "accounts_personalpreference": "display preferences; no secret",
    "mcp_access_mcptoken": "token verification: digests only (REQUIRED_READABLE)",
    "mcp_access_mcpaccessgrant": "token verification (REQUIRED_READABLE)",
    "mcp_access_mcpaccessevent": "access events; no bearer material",
}


@pytest.mark.django_db
def test_every_account_and_mcp_access_table_is_classified():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') "
            r"AND (c.relname LIKE 'accounts\_%%' OR c.relname LIKE 'mcp\_access\_%%')"
        )
        tables = {row[0] for row in cursor.fetchall()}
    unclassified = tables - set(db_role.WITHHELD_TABLES) - set(READABLE_BY_DESIGN)
    assert not unclassified, (
        f"classify {sorted(unclassified)}: WITHHELD_TABLES (app/mcp_server/db_role.py) "
        "or READABLE_BY_DESIGN here, with the reason"
    )
    assert not set(READABLE_BY_DESIGN) & set(db_role.WITHHELD_TABLES)


# -- the release order (SEC-08 release procedure, r104) ---------------------------------

#: What `WITHHELD_TABLES` was in r102 and r103: the code production runs while
#: the grants are narrowed, before this release's image starts `mcp`.
PRE_FIX_WITHHELD = ("django_session",)


def _role_as_the_pre_fix_command_made_it() -> tuple[str, str]:
    """A role made by r103's `mcp_db_role --apply`: every table but django_session."""
    role = f"juristid_mcp_t{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    with connection.cursor() as cursor:
        statements = db_role.role_sql(
            role=role,
            owner=connection.settings_dict["USER"],
            database=connection.settings_dict["NAME"],
            password_verifier=db_role.scram_verifier(password),
            withheld=list(PRE_FIX_WITHHELD),
        )
        for statement in statements:
            cursor.execute(statement)
    return role, password


def test_the_running_r103_code_accepts_the_narrowed_role(mcp_role, monkeypatch):
    """Step 1 of the release: the grants are narrowed while r103 still runs `mcp`.
    r103's E047 checks only django_session as withheld; the narrowed role (what
    `apply.sql` leaves and what this release's command makes) passes it, so the
    old `mcp` keeps starting and serving (its readers: the SEC-08 harness)."""
    role, password = mcp_role
    monkeypatch.setattr(db_role, "WITHHELD_TABLES", PRE_FIX_WITHHELD)
    with _connect(role, password) as conn, conn.cursor() as cursor:
        assert db_role.privilege_problems(cursor) == []


def test_this_code_refuses_to_start_on_the_grants_r103_made():
    """The reason for the order: this release's E047 names every one of the 11
    while the role still has r103's grants, so `mcp` on the new image refuses to
    start until the grants are narrowed (fail closed, never serve with them)."""
    role, password = _role_as_the_pre_fix_command_made_it()
    try:
        with _connect(role, password) as conn, conn.cursor() as cursor:
            problems = db_role.privilege_problems(cursor)
        named = {table for table in SEC08_TABLES if any(f" {table}," in p for p in problems)}
        assert named == set(SEC08_TABLES), problems
        # Since r106 also the people table itself (the view replaces it).
        assert any(" accounts_user," in p for p in problems), problems
        # Since the call log (docs/adr/0252) also what colleagues asked ChatGPT.
        assert any(" mcp_writes_mcptoolcall," in p for p in problems), problems
        # Since Statistika «Küsi» (docs/adr/0260 §5) also what colleagues asked the data box.
        assert any(" stats_chat_question," in p for p in problems), problems
        # Since the failure list (docs/adr/0279) also that.
        assert any(" core_recordedfailure," in p for p in problems), problems
        # And the row that holds a sealed passphrase for a minute (docs/adr/0280).
        assert any(" version_update_publication," in p for p in problems), problems
        # And each person's own statistics board (docs/adr/0281).
        assert any(" reporting_boardtile," in p for p in problems), problems
        assert any(" reporting_boardsettings," in p for p in problems), problems
        # And who has seen which register warning (docs/adr/0278).
        assert any(" register_watch_registernoteseen," in p for p in problems), problems
        # And who has seen which organisation's opinion (docs/adr/0264).
        assert any(" ai_helpers_positionseen," in p for p in problems), problems
        assert len(problems) == len(SEC08_TABLES) + 9
    finally:
        _drop(role)


def test_the_narrowed_role_is_still_select_only_and_read_only_by_default(mcp_role):
    """The reader's two invariants (ADR 0185 §1, MCPSEC-03) hold after SEC-08."""
    role, password = mcp_role
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND ("
            "has_table_privilege(%(r)s, c.oid, 'INSERT') OR "
            "has_table_privilege(%(r)s, c.oid, 'UPDATE') OR "
            "has_table_privilege(%(r)s, c.oid, 'DELETE') OR "
            "has_table_privilege(%(r)s, c.oid, 'TRUNCATE') OR "
            "has_table_privilege(%(r)s, c.oid, 'REFERENCES') OR "
            "has_table_privilege(%(r)s, c.oid, 'TRIGGER'))",
            {"r": role},
        )
        assert cursor.fetchone()[0] == 0
        cursor.execute(
            "SELECT count(*) FROM information_schema.column_privileges "
            "WHERE grantee = %s AND privilege_type <> 'SELECT'",
            [role],
        )
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT rolconfig FROM pg_roles WHERE rolname = %s", [role])
        assert "default_transaction_read_only=on" in cursor.fetchone()[0]
    with _connect(role, password) as conn, conn.cursor() as cursor:
        cursor.execute("SHOW default_transaction_read_only")
        assert cursor.fetchone()[0] == "on"
        cursor.execute("SET default_transaction_read_only = off")
        with pytest.raises(pg_errors.InsufficientPrivilege):
            cursor.execute("UPDATE accounts_user SET last_login = NULL WHERE false")

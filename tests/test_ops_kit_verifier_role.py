"""The release kit's restricted verifier role, proven synthetically.

See ops/kit/README.md «Read-only, honestly».

The r108 kit ran its read-only checks as the application's own role with
``PGOPTIONS=-c default_transaction_read_only=on`` and called that read-only. A
session default is not a privilege: any script can switch it off, open
``SET TRANSACTION READ WRITE`` or open a new connection without the option.
Dropping SUPERUSER does not change that either: a NOSUPERUSER role that holds
write privileges writes as soon as the default is off. The first test proves
that correction.

The verifier the kit proposes is a role shaped like the MCP reader, created the
way an operator would (``manage.py mcp_db_role --apply --role juristid_verify
--password-stdin``): SELECT on the public tables except the withheld ones, no
privilege on any sequence, owning nothing, NOINHERIT. The four cases the brief
names are then refused by PRIVILEGE (SQLSTATE 42501), whatever the session does:
a plain write, a write in a transaction declared READ WRITE, a write from a new
connection a script opens itself, and a check that has become write-dependent
(a fresh sign-in's session row, a cache row). Creating the role in production is
the owner's decision; nothing here runs outside the test database.

Transactional tests: a role is cluster-wide and the second connection must see
it, so each role is committed under a random name and dropped afterwards.
"""

from __future__ import annotations

import io
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection
from psycopg import errors as pg_errors

from app.mcp_server import db_role

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def _apply(role: str, password: str) -> None:
    call_command(
        "mcp_db_role",
        "--apply",
        "--role",
        role,
        "--password-stdin",
        stdout=io.StringIO(),
        stdin=io.StringIO(password + "\n"),
    )


def _drop(role: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
        if cursor.fetchone():
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')


def _connect(role: str, password: str, *, options: str | None = None) -> psycopg.Connection[Any]:
    settings_dict = connection.settings_dict
    kwargs: dict[str, Any] = {}
    if options:
        kwargs["options"] = options
    return psycopg.connect(
        host=settings_dict["HOST"] or "127.0.0.1",
        port=int(settings_dict["PORT"] or 5432),
        dbname=settings_dict["NAME"],
        user=role,
        password=password,
        autocommit=True,
        **kwargs,
    )


@pytest.fixture
def verifier() -> Iterator[tuple[str, str]]:
    role = f"juristid_verify_t{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    try:
        _apply(role, password)
        yield role, password
    finally:
        _drop(role)


@pytest.fixture
def nosuper_writer() -> Iterator[tuple[str, str]]:
    """A NOSUPERUSER login with the application's write privileges, read-only by default only."""
    role = f"juristid_nosuper_t{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    with connection.cursor() as cursor:
        cursor.execute(
            f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
            f"PASSWORD '{password}'"
        )
        cursor.execute(f'ALTER ROLE "{role}" SET default_transaction_read_only = on')
        cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        cursor.execute(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"'
        )
        cursor.execute(f'GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
    try:
        yield role, password
    finally:
        _drop(role)


PROBE = "UPDATE core_nightlysteprecord SET rc = rc WHERE false"


# -- the correction: a session default is not enforcement, with or without SUPERUSER ----------


def test_dropping_superuser_alone_does_not_make_a_session_read_only(nosuper_writer):
    role, password = nosuper_writer
    with _connect(role, password) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        assert cursor.fetchone()[0] is False
        cursor.execute("SHOW default_transaction_read_only")
        assert cursor.fetchone()[0] == "on"
        with pytest.raises(pg_errors.ReadOnlySqlTransaction):
            cursor.execute(PROBE)
        # … and one line later the same session writes:
        cursor.execute("SET default_transaction_read_only = off")
        cursor.execute(PROBE)
        cursor.execute("BEGIN")
        cursor.execute("SET TRANSACTION READ WRITE")
        cursor.execute(PROBE)
        cursor.execute("ROLLBACK")
    # a new connection that simply asks for read-write gets it too
    with _connect(role, password, options="-c default_transaction_read_only=off") as conn:
        conn.execute(PROBE)


# -- the verifier's shape ------------------------------------------------------------------------


def test_the_verifier_has_the_reader_shape(verifier):
    role, password = verifier
    with _connect(role, password) as conn, conn.cursor() as cursor:
        assert db_role.privilege_problems(cursor) == []
        cursor.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind = 'S' AND ("
            "has_sequence_privilege(current_user, c.oid, 'USAGE') OR "
            "has_sequence_privilege(current_user, c.oid, 'UPDATE') OR "
            "has_sequence_privilege(current_user, c.oid, 'SELECT'))"
        )
        assert cursor.fetchone()[0] == 0, "the verifier holds a privilege on a sequence"
        cursor.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND pg_get_userbyid(c.relowner) = current_user"
        )
        assert cursor.fetchone()[0] == 0, "the verifier owns a relation"
        cursor.execute(
            "SELECT rolsuper, rolinherit, rolcreatedb, rolcreaterole FROM pg_roles "
            "WHERE rolname = current_user"
        )
        assert cursor.fetchone() == (False, False, False, False)
        cursor.execute("SELECT count(*) FROM matters_matter")
        assert cursor.fetchone() is not None


# -- the four cases ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        PROBE,
        "INSERT INTO matters_matter (id) VALUES (gen_random_uuid())",
        "DELETE FROM audit_securityauditevent",
        "SELECT nextval(pg_get_serial_sequence('core_nightlysteprecord', 'id'))",
    ],
    ids=["update", "insert", "delete", "nextval"],
)
def test_case_1_a_normal_write_is_refused_by_privilege_with_the_default_switched_off(
    verifier, statement
):
    role, password = verifier
    with _connect(role, password) as conn, conn.cursor() as cursor:
        cursor.execute("SET default_transaction_read_only = off")
        with pytest.raises(pg_errors.InsufficientPrivilege):
            cursor.execute(statement)


def test_case_2_set_transaction_read_write_does_not_help(verifier):
    role, password = verifier
    with _connect(role, password) as conn, conn.cursor() as cursor:
        cursor.execute("BEGIN")
        cursor.execute("SET TRANSACTION READ WRITE")
        cursor.execute("SHOW transaction_read_only")
        assert cursor.fetchone()[0] == "off"
        with pytest.raises(pg_errors.InsufficientPrivilege):
            cursor.execute(PROBE)
        cursor.execute("ROLLBACK")


def test_case_3_a_new_connection_a_script_opens_itself_is_still_refused(verifier):
    """A script opens its own connection asking for read-write; the role refuses it."""
    role, password = verifier
    settings_dict = connection.settings_dict
    script = (
        "import os, psycopg\n"
        "from psycopg import errors\n"
        "c = psycopg.connect(host=os.environ['H'], port=int(os.environ['P']),"
        " dbname=os.environ['D'],"
        " user=os.environ['U'], password=os.environ['W'], autocommit=True,"
        " options='-c default_transaction_read_only=off')\n"
        "try:\n"
        "    c.execute(os.environ['Q'])\n"
        "    print('WROTE')\n"
        "except errors.InsufficientPrivilege:\n"
        "    print('REFUSED-BY-PRIVILEGE')\n"
    )
    env = {
        **os.environ,
        "H": settings_dict["HOST"] or "127.0.0.1",
        "P": str(settings_dict["PORT"] or 5432),
        "D": settings_dict["NAME"],
        "U": role,
        "W": password,
        "Q": PROBE,
    }
    out = subprocess.run(  # noqa: S603 - a fixed program, the test's own interpreter
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert out.stdout.strip() == "REFUSED-BY-PRIVILEGE", out.stdout + out.stderr


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO django_session (session_key, session_data, expire_date) "
        "VALUES ('k', 'd', now())",
        "INSERT INTO core_cache (cache_key, value, expires) VALUES ('k', 'v', now())",
        "UPDATE accounts_user SET last_login = now() WHERE false",
    ],
    ids=["fresh-sign-in-session-row", "cache-row", "last-login"],
)
def test_case_4_a_check_that_became_write_dependent_fails_loudly(verifier, statement):
    """A page check that starts writing (a session, a cache row, last_login) cannot pass quietly.

    The error is a privilege refusal, not a read-only refusal: the kit's verdict tally
    then reports the check FAIL unless the release declares it SKIPPED-READONLY by name
    (kit_verdict_summary / KIT_EXPECTED_READONLY_SKIPS); a newly write-dependent check is
    never declared, so it is NOT ACCEPTED.
    """
    role, password = verifier
    with _connect(role, password) as conn, conn.cursor() as cursor:
        cursor.execute("SET default_transaction_read_only = off")
        with pytest.raises(pg_errors.InsufficientPrivilege):
            cursor.execute(statement)


# -- the residual risks the README names -------------------------------------------------------


def test_residual_temp_tables_and_large_objects_stay_possible_once_the_default_is_off(verifier):
    """TEMPORARY stays with PUBLIC and large objects need no grant: neither touches business data,
    both vanish or are owned by the verifier, and both are refused while the default is on."""
    role, password = verifier
    with _connect(role, password) as conn, conn.cursor() as cursor:
        with pytest.raises(pg_errors.ReadOnlySqlTransaction):
            cursor.execute("SELECT lo_create(0)")
        cursor.execute("SET default_transaction_read_only = off")
        cursor.execute("CREATE TEMP TABLE verifier_scratch (id integer)")
        cursor.execute("SELECT lo_create(0)")
        oid = cursor.fetchone()[0]
        cursor.execute("SELECT lo_unlink(%s)", [oid])

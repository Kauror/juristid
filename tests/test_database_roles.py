"""The least-privilege runtime role refuses what only an owner or a superuser may do (W059).

A role made by `app.core.db_roles.runtime_grants_sql`, in the test's own
transaction (rolled back with it, so nothing is left in the cluster), with the
test database's owner standing in for `juristid_owner`. Every refusal is
PostgreSQL's own privilege check — not a trigger, not Python — so it holds
for any code in a runtime process, a dependency's or an attacker's included.

The whole suite run AS that role, the migration as the migrator and the
backup/restore round trip are in devtools/db_roles_prototype.sh (KOCORP job;
evidence in _worklogs/tech-quality-r108/B/evidence/).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from django.db import DatabaseError, connection, transaction

from app.core import db_roles
from app.matters.models import EntryRevision
from app.matters.services import edit_entry
from app.mcp_server.db_role import scram_verifier
from tests.factories import EntryFactory

pytestmark = pytest.mark.django_db


def _can_create_roles() -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user"
        )
        return bool(cursor.fetchone()[0])


@pytest.fixture
def runtime_role() -> Iterator[str]:
    if not _can_create_roles():
        pytest.skip("INTEGRATION: the test database's role cannot create roles")
    name = f"tq_b_app_{secrets.token_hex(4)}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        (owner,) = cursor.fetchone()
        cursor.execute(f'CREATE ROLE "{name}" NOLOGIN')
        for statement in db_roles.runtime_grants_sql(owner=owner, runtime=name):
            cursor.execute(statement)
    yield name


def _as(role: str, sql: str) -> None:
    """Run ``sql`` as ``role`` inside a savepoint; the rollback restores the role."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{role}"')
        cursor.execute(sql)
        # Only reached when PostgreSQL allowed it: undo it with the savepoint.
        raise _Allowed


class _Allowed(Exception):
    pass


def _refused(role: str, sql: str, match: str) -> None:
    with pytest.raises(DatabaseError, match=match):
        _as(role, sql)


def test_the_append_only_tables_are_found_from_the_catalogue() -> None:
    with connection.cursor() as cursor:
        found = {guarded.table: guarded for guarded in db_roles.append_only_tables(cursor)}
    for table in ("matters_entryrevision", "audit_changeevent", "audit_securityauditevent"):
        assert found[table].refused == ("UPDATE", "DELETE"), table
    # DELETE stays the trigger's own business here (docs: migration 0028).
    assert found["legacy_import_onenotepagerevision"].refuses_update


def test_the_runtime_role_passes_its_own_check(runtime_role: str) -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{runtime_role}"')
        problems = db_roles.runtime_privilege_problems(cursor)
        cursor.execute("RESET ROLE")
    assert problems == []


def test_the_owner_fails_the_runtime_check() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_userbyid(relowner) = current_user FROM pg_class "
            "WHERE relname = 'matters_matter'"
        )
        if not cursor.fetchone()[0]:
            pytest.skip("connected as a role that owns nothing (the role-split suite run)")
        problems = db_roles.runtime_privilege_problems(cursor)
    assert any("owns" in problem for problem in problems), problems


def test_the_runtime_role_reads_and_writes_ordinary_tables(runtime_role: str) -> None:
    with pytest.raises(_Allowed):
        _as(runtime_role, "SELECT count(*) FROM matters_matter")
    with pytest.raises(_Allowed):
        _as(runtime_role, "UPDATE matters_matter SET title = title WHERE false")
    with pytest.raises(_Allowed):
        _as(runtime_role, "SELECT pg_advisory_xact_lock(1, 2)")


@pytest.mark.parametrize(
    "sql",
    [
        # What Django's delete collector sends for a Teema with no corrected
        # entry (r107): it must not fail on privileges when no row matches.
        "DELETE FROM matters_entryrevision WHERE false",
        "DELETE FROM audit_changeevent WHERE false",
        "UPDATE audit_securityauditevent SET id = id WHERE false",
    ],
)
def test_an_empty_statement_on_an_append_only_table_is_allowed(runtime_role: str, sql: str) -> None:
    with pytest.raises(_Allowed):
        _as(runtime_role, sql)


def test_the_trigger_refuses_the_runtime_role_on_a_real_revision(runtime_role: str) -> None:
    """The append-only guard is the trigger, and the runtime cannot get around it."""
    entry = EntryFactory()
    edit_entry(entry=entry, body="<p>Parandatud sissekanne.</p>")
    assert EntryRevision.objects.filter(entry=entry).exists()
    # The pk is a UUID the factory made, not input.
    where = f"WHERE entry_id = '{entry.pk}'"
    _refused(
        runtime_role,
        "DELETE FROM matters_entryrevision " + where,  # noqa: S608
        "Append-only table",
    )
    _refused(
        runtime_role,
        "UPDATE matters_entryrevision SET id = id " + where,  # noqa: S608
        "Append-only table",
    )


@pytest.mark.parametrize("sql", ["TRUNCATE audit_changeevent", "TRUNCATE matters_matter"])
def test_the_runtime_role_cannot_truncate(runtime_role: str, sql: str) -> None:
    _refused(runtime_role, sql, "permission denied")


@pytest.mark.parametrize(
    ("sql", "match"),
    [
        ("ALTER TABLE matters_entryrevision DISABLE TRIGGER ALL", "must be owner"),
        (
            "ALTER TABLE matters_entryrevision DISABLE TRIGGER matters_entryrevision_append_only",
            "must be owner",
        ),
        ("SET session_replication_role = replica", "permission denied"),
        ("ALTER TABLE matters_matter ADD COLUMN tq integer", "must be owner"),
        ("DROP TABLE audit_changeevent", "must be owner"),
        ("CREATE TABLE tq_runtime_probe (id integer)", "permission denied"),
        ("CREATE FUNCTION tq_probe() RETURNS int LANGUAGE sql AS 'SELECT 1'", "permission denied"),
        ("CREATE ROLE tq_runtime_probe_role", "permission denied"),
        ("ALTER ROLE CURRENT_USER SUPERUSER", "permission denied"),
        ("CREATE EXTENSION IF NOT EXISTS pg_stat_statements", "permission denied"),
        ("COPY (SELECT 1) TO PROGRAM 'true'", "permission denied|must be superuser"),
        ("COPY (SELECT 1) TO '/tmp/tq_probe'", "permission denied|must be superuser"),
        ("SELECT pg_read_file('postgresql.conf')", "permission denied"),
        ("SELECT rolpassword FROM pg_authid", "permission denied"),
    ],
)
def test_the_runtime_role_cannot_administer(runtime_role: str, sql: str, match: str) -> None:
    _refused(runtime_role, sql, match)


def test_a_grant_by_the_runtime_role_grants_nothing(runtime_role: str) -> None:
    """Not its tables: PostgreSQL warns «no privileges were granted» and changes no ACL."""
    with pytest.raises(_Allowed):
        _as(runtime_role, "GRANT SELECT ON matters_matter TO PUBLIC")
    with connection.cursor() as cursor:
        cursor.execute("SELECT has_table_privilege('public', 'matters_matter', 'SELECT')")
        assert cursor.fetchone()[0] is False


def test_alter_system_is_not_the_runtime_roles(runtime_role: str) -> None:
    """ALTER SYSTEM refuses any transaction block, so ask the catalogue instead."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT has_parameter_privilege(%s, 'log_statement', 'ALTER SYSTEM'), "
            "has_parameter_privilege(%s, 'session_replication_role', 'SET')",
            [runtime_role, runtime_role],
        )
        assert cursor.fetchone() == (False, False)


def test_alter_database_is_refused(runtime_role: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        (name,) = cursor.fetchone()
    _refused(runtime_role, f'ALTER DATABASE "{name}" SET jit = on', "must be owner")


def test_without_the_split_the_append_only_trigger_can_be_switched_off() -> None:
    """The risk W059 names, demonstrated: a superuser connection skips the guard.

    `session_replication_role = replica` disables every ordinary trigger for the
    session, so the append-only refusal on EntryRevision is not consulted. This is
    what production's application role (`juristid`, the cluster superuser) can do
    today; the runtime role above cannot (the parametrised refusal).
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            pytest.skip("INTEGRATION: the test database's role is not a superuser")
    with pytest.raises(_Allowed), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute("DELETE FROM matters_entryrevision WHERE false")
        raise _Allowed


def test_bootstrap_sql_carries_verifiers_never_passwords() -> None:
    password = "Correct-horse-battery-staple-1"  # noqa: S105 - a throwaway test value
    statements = db_roles.bootstrap_sql(
        database="juristid",
        previous_owner="juristid",
        verifiers={db_roles.RUNTIME_ROLE: scram_verifier(password)},
    )
    text = "\n".join(statements)
    assert password not in text
    assert "SCRAM-SHA-256$" in text
    assert 'CREATE ROLE "juristid_owner" NOLOGIN' in text
    assert 'GRANT "juristid_owner" TO "juristid_migrator" WITH INHERIT FALSE, SET TRUE' in text
    assert 'ALTER DATABASE "juristid" OWNER TO "juristid_owner"' in text
    # The runtime is never made a member of the owner.
    assert 'TO "juristid_app" WITH' not in text


def test_bootstrap_sql_refuses_an_identifier_that_needs_quoting() -> None:
    with pytest.raises(ValueError, match="not a plain PostgreSQL identifier"):
        db_roles.bootstrap_sql(database='juristid"; DROP', previous_owner=None)


def test_rollback_sql_moves_ownership_back_and_empties_the_runtime() -> None:
    statements = db_roles.rollback_sql(database="juristid", previous_owner="juristid")
    text = "\n".join(statements)
    assert 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "juristid_app"' in text
    assert 'ALTER DATABASE "juristid" OWNER TO "juristid"' in text
    assert "pg_get_userbyid(c.relowner) = 'juristid_owner'" in text

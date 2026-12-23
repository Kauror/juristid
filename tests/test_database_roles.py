"""The least-privilege runtime role refuses what only an owner or a superuser may do (W059).

A role made by `app.core.db_roles.runtime_grants_sql`, in the test's own
transaction (rolled back with it, so nothing is left in the cluster), with the
test database's owner standing in for `juristid_owner`. Every refusal is
PostgreSQL's own privilege check — not a trigger, not Python — so it holds
for any code in a runtime process, a dependency's or an attacker's included.

The whole suite run AS that role, the migration as the migrator and the
backup/restore round trip are in devtools/db_roles_prototype.sh (remote compute job;
evidence in _worklogs/tech-quality-r108/B/evidence/).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from django.db import DatabaseError, connection, transaction

from app.core import db_roles
from app.matters.entry_services import edit_entry
from app.matters.models import EntryRevision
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
    assert any("function" in problem for problem in problems), problems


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


# -- verify-B (independent review) N-1..N-4, without creating a role ------------


def test_owning_a_guard_function_is_a_problem() -> None:
    """N-1: CREATE OR REPLACE on core_reject_mutation() would neuter every trigger."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_userbyid(p.proowner) = current_user FROM pg_proc p "
            "WHERE p.proname = 'core_reject_mutation'"
        )
        if not cursor.fetchone()[0]:
            pytest.skip("connected as a role that owns no function (the role-split suite run)")
        problems = db_roles.runtime_privilege_problems(cursor)
    assert any("function core_reject_mutation" in problem for problem in problems), problems


def test_any_switched_off_trigger_is_reported_not_only_core_reject_mutation() -> None:
    """N-2: the evidence guard on submissions is not a core_reject_mutation trigger."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_userbyid(relowner) = current_user FROM pg_class "
            "WHERE relname = 'submissions_submission'"
        )
        if not cursor.fetchone()[0]:
            pytest.skip("connected as a role that owns nothing (the role-split suite run)")
        with transaction.atomic():
            cursor.execute(
                "ALTER TABLE submissions_submission "
                "DISABLE TRIGGER submissions_final_evidence_integrity"
            )
            problems = db_roles.runtime_privilege_problems(cursor)
            transaction.set_rollback(True)
    assert any(
        "submissions_submission.submissions_final_evidence_integrity" in problem
        for problem in problems
    ), problems


def test_the_grant_verification_names_foreign_owners_and_missing_privileges() -> None:
    """N-3: built-in pg_monitor stands in for a runtime with no grants and a wrong owner."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        (me,) = cursor.fetchone()
        cursor.execute(
            "SELECT bool_and(pg_get_userbyid(relowner) = current_user) FROM pg_class "
            "WHERE relnamespace = 'public'::regnamespace AND relname LIKE 'matters%'"
        )
        if not cursor.fetchone()[0]:
            pytest.skip("connected as a role that owns nothing (the role-split suite run)")
        missing = db_roles.runtime_grant_problems(cursor, owner=me, runtime="pg_monitor")
        foreign = db_roles.runtime_grant_problems(cursor, owner="pg_monitor", runtime=me)
    assert any("pg_monitor lacks its privileges" in problem for problem in missing), missing
    assert any("not owned by pg_monitor" in problem for problem in foreign), foreign


def test_a_migration_marker_on_a_privileged_login_is_refused_at_once(settings) -> None:
    """P2-01: JURISTID_PROCESS_ROLE=migrate does not exempt a login that is not the migrator.

    The test database's login is not `juristid_migrator`, so even unenforced the
    finding is the error E059: the migration process exists only after the
    split, and a migration that is not exactly the designed one must not run.
    """
    from app.core.checks import check_application_database_role

    settings.REAL_DATA_ALLOWED = True
    settings.JURISTID_PROCESS_ROLE = "migrate"
    settings.JURISTID_DB_ROLE_ENFORCE = False
    options = connection.settings_dict.setdefault("OPTIONS", {})
    options["assume_role"] = "juristid_owner"
    try:
        messages = check_application_database_role(databases=["default"])
    finally:
        options.pop("assume_role", None)
    assert [(type(m).__name__, m.id) for m in messages] == [("Error", "juristid.E059")]
    assert "migration process" in messages[0].msg
    assert "designed juristid_migrator" in messages[0].msg


# -- C3: the migration ledger is read-only, and the grant check is exact ------------------


def test_the_runtime_reads_the_migration_ledger_but_cannot_write_it(runtime_role: str) -> None:
    """A runtime that could write django_migrations could mark a migration applied or not."""
    with pytest.raises(_Allowed):
        _as(runtime_role, "SELECT count(*) FROM django_migrations")
    for sql in (
        "INSERT INTO django_migrations (app, name, applied) VALUES ('x', 'y', now())",
        "UPDATE django_migrations SET name = name WHERE false",
        "DELETE FROM django_migrations WHERE false",
    ):
        _refused(runtime_role, sql, "permission denied")


def _owns_every_public_relation() -> str | None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        (me,) = cursor.fetchone()
        cursor.execute(
            "SELECT bool_and(pg_get_userbyid(c.relowner) = current_user) FROM pg_class c "
            "LEFT JOIN pg_depend d ON d.objid = c.oid AND d.deptype = 'e' "
            "WHERE c.relnamespace = 'public'::regnamespace "
            "AND c.relkind IN ('r','p','v','m','S') AND d.objid IS NULL"
        )
        return me if cursor.fetchone()[0] else None


def test_the_grants_pass_their_own_exact_verification(runtime_role: str) -> None:
    owner = _owns_every_public_relation()
    if owner is None:
        pytest.skip("connected as a role that owns nothing (the role-split suite run)")
    with connection.cursor() as cursor:
        assert db_roles.runtime_grant_problems(cursor, owner=owner, runtime=runtime_role) == []


def test_the_grant_verification_is_exact_not_any(runtime_role: str) -> None:
    """The old check passed a table on ANY one of the four privileges; one missing is a gap.

    And one privilege too many (TRUNCATE, a writable ledger) is reported as well.
    """
    owner = _owns_every_public_relation()
    if owner is None:
        pytest.skip("connected as a role that owns nothing (the role-split suite run)")
    with connection.cursor() as cursor:
        cursor.execute(f'REVOKE DELETE ON matters_matter FROM "{runtime_role}"')
        cursor.execute(f'GRANT TRUNCATE ON matters_entry TO "{runtime_role}"')
        cursor.execute(f'GRANT INSERT ON django_migrations TO "{runtime_role}"')
        problems = db_roles.runtime_grant_problems(cursor, owner=owner, runtime=runtime_role)
    joined = " | ".join(problems)
    assert "matters_matter (DELETE)" in joined, problems
    assert "matters_entry (TRUNCATE)" in joined, problems
    assert "django_migrations (INSERT)" in joined, problems
    assert any("holds more than its privileges" in problem for problem in problems)


def test_a_writable_ledger_fails_the_runtime_check(runtime_role: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(f'GRANT INSERT ON django_migrations TO "{runtime_role}"')
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{runtime_role}"')
        problems = db_roles.runtime_privilege_problems(cursor)
        cursor.execute("RESET ROLE")
    assert any("may write django_migrations" in problem for problem in problems), problems


def test_the_expected_privileges_are_the_declared_ones() -> None:
    assert db_roles.expected_runtime_privileges("matters_matter", "r") == frozenset(
        db_roles.RUNTIME_TABLE_PRIVILEGES
    )
    assert db_roles.expected_runtime_privileges("django_migrations", "r") == {"SELECT"}
    assert db_roles.expected_runtime_privileges("any_seq", "S") == frozenset(
        db_roles.RUNTIME_SEQUENCE_PRIVILEGES
    )


# -- C3: the startup privilege check, report then enforce ---------------------------------


def _w059_for(settings, *, enforce: bool, assume_role: str = "") -> list:
    from app.core.checks import check_application_database_role

    settings.REAL_DATA_ALLOWED = True
    settings.JURISTID_PROCESS_ROLE = ""
    settings.JURISTID_DB_ROLE_ENFORCE = enforce
    options = connection.settings_dict.setdefault("OPTIONS", {})
    if assume_role:
        options["assume_role"] = assume_role
    try:
        return check_application_database_role(databases=["default"])
    finally:
        options.pop("assume_role", None)


def test_the_startup_check_reports_until_enforced_then_refuses(settings) -> None:
    """Stage 0..3: a warning web prints and serves; stage 4: an error that stops it."""
    with connection.cursor() as cursor:
        problems = db_roles.runtime_privilege_problems(cursor)
    if not problems:
        pytest.skip("connected as a least-privilege runtime role (the role-split suite run)")
    reported = _w059_for(settings, enforce=False)
    assert [(type(m).__name__, m.id) for m in reported] == [("Warning", "juristid.W059")]
    refused = _w059_for(settings, enforce=True)
    assert [(type(m).__name__, m.id) for m in refused] == [("Error", "juristid.E059")]
    assert refused[0].msg == reported[0].msg


def test_set_role_into_the_runtime_is_not_the_runtime(settings, runtime_role: str) -> None:
    """P2-01: the runtime is a login, not a SET ROLE from somebody else's session.

    The real-login positive and negative controls are in
    tests/test_db_role_identity.py.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{runtime_role}"')
        try:
            messages = _w059_for(settings, enforce=True)
        finally:
            cursor.execute("RESET ROLE")
    assert [(type(m).__name__, m.id) for m in messages] == [("Error", "juristid.E059")]
    assert f"acts as {runtime_role} after SET ROLE" in messages[0].msg


def test_postgres_assume_role_alone_exempts_no_runtime_process(settings) -> None:
    """P2-01: a web or worker process with POSTGRES_ASSUME_ROLE is a finding, not a migration."""
    messages = _w059_for(settings, enforce=False, assume_role="juristid_owner")
    assert [m.id for m in messages] == ["juristid.W059"]
    assert "a runtime process has POSTGRES_ASSUME_ROLE=juristid_owner" in messages[0].msg
    enforced = _w059_for(settings, enforce=True, assume_role="juristid_owner")
    assert [(type(m).__name__, m.id) for m in enforced] == [("Error", "juristid.E059")]

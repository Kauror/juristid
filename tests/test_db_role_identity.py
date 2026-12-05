"""The database identities, judged from REAL logins (PR #792 review, P2-01).

`tests/test_database_roles.py` exercises the checks through `SET ROLE` inside
the suite's own superuser session. Here every identity is a real login with its
own password, against a database of its own whose roles were made by the very
SQL the cutover runs (`db_roles.bootstrap_sql`, `runtime_grants_sql`):

* positive controls: the runtime is exactly `juristid_app` (session and current
  user) with exactly its grants; the migration process logs in as
  `juristid_migrator` and acts as `juristid_owner` after SET ROLE, both in
  exactly their designed attributes and membership; the bootstrap superuser is
  the known pre-cutover state, not drift;
* negative controls 1-7 of the review: web given the migrator's credentials; a
  runtime process with POSTGRES_ASSUME_ROLE; the verifier / MCP reader used as
  the runtime; a missing business privilege; a migrator with an unexpected
  attribute or membership; sequence modification beyond scope; an
  unauthorised process claiming the migration path;
* the same verdicts from `manage.py database_roles --check/--status` in a
  separate process configured only by its environment, and from
  `scripts/migrate-guard.sh` around a real command.

The designed role names are cluster-wide. The module takes an advisory lock,
skips when they already exist (a cluster that is not a test cluster's), and
drops them again.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

from app.core import db_roles
from app.mcp_server.db_role import scram_verifier

psycopg = pytest.importorskip("psycopg")

ROOT = Path(settings.BASE_DIR)
GUARD = ROOT / "scripts" / "migrate-guard.sh"
SH = shutil.which("sh") or shutil.which("bash")
LOCK = 79_200_792
OWNER, MIGRATOR, RUNTIME, BACKUP = (
    db_roles.OWNER_ROLE,
    db_roles.MIGRATOR_ROLE,
    db_roles.RUNTIME_ROLE,
    db_roles.BACKUP_ROLE,
)
VERIFIER = "juristid_verify"
ALL_ROLES = (OWNER, MIGRATOR, RUNTIME, BACKUP, VERIFIER)


@dataclass
class Cluster:
    host: str
    port: str
    database: str
    superuser: str
    superuser_password: str = field(repr=False)
    passwords: dict[str, str] = field(repr=False)

    def connect(self, user: str, *, assume: str = "", dbname: str | None = None) -> Any:
        password = self.superuser_password if user == self.superuser else self.passwords[user]
        conn = psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=dbname or self.database,
            user=user,
            password=password,
            autocommit=True,
        )
        if assume:
            conn.execute(f'SET ROLE "{assume}"')
        return conn

    def admin(self, sql: str) -> None:
        with self.connect(self.superuser) as conn:
            conn.execute(sql)  # type: ignore[arg-type]

    def env(self, user: str, **extra: str) -> dict[str, str]:
        clean = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("POSTGRES_")
            and key not in ("JURISTID_PROCESS_ROLE", "JURISTID_DB_ROLE_ENFORCE")
        }
        return {
            **clean,
            "DJANGO_SETTINGS_MODULE": "config.test_settings",
            "POSTGRES_HOST": self.host,
            "POSTGRES_PORT": self.port,
            "POSTGRES_DB": self.database,
            "POSTGRES_USER": user,
            "POSTGRES_PASSWORD": self.passwords.get(user, self.superuser_password),
            **extra,
        }


def _superuser_settings() -> dict[str, str]:
    db = settings.DATABASES["default"]
    return {
        "host": str(db["HOST"] or "127.0.0.1"),
        "port": str(db["PORT"] or "5432"),
        "user": str(db["USER"]),
        "password": str(db["PASSWORD"] or ""),
        "dbname": str(db["NAME"]).removeprefix("test_"),
    }


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    conf = _superuser_settings()
    try:
        admin = psycopg.connect(
            host=conf["host"],
            port=conf["port"],
            dbname="postgres",
            user=conf["user"],
            password=conf["password"],
            autocommit=True,
        )
    except psycopg.Error as error:
        pytest.skip(f"INTEGRATION: no PostgreSQL to log in to ({type(error).__name__})")
    with admin:
        (superuser,) = admin.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if not superuser:
            pytest.skip("INTEGRATION: the test login cannot create roles and databases")
        admin.execute("SELECT pg_advisory_lock(%s)", [LOCK])
        try:
            existing = admin.execute(
                "SELECT string_agg(rolname, ', ') FROM pg_roles WHERE rolname = ANY(%s)",
                [list(ALL_ROLES)],
            ).fetchone()[0]
            if existing:
                pytest.skip(
                    f"INTEGRATION: this cluster already has the designed roles ({existing})"
                )
            database = f"tq_roles_{secrets.token_hex(4)}"
            admin.execute(f'CREATE DATABASE "{database}"')
            passwords = {role: secrets.token_urlsafe(24) for role in ALL_ROLES if role != OWNER}
            c = Cluster(
                conf["host"], conf["port"], database, conf["user"], conf["password"], passwords
            )
            try:
                with c.connect(c.superuser) as conn:
                    # A business table, a sequence and the migration ledger, created by
                    # the bootstrap superuser as on production before stage 1.
                    conn.execute(
                        "CREATE TABLE matters_matter (id bigserial PRIMARY KEY, title text)"
                    )
                    conn.execute(
                        "CREATE TABLE django_migrations (id bigserial PRIMARY KEY, app text, "
                        "name text, applied timestamptz)"
                    )
                    verifiers = {
                        role: scram_verifier(passwords[role])
                        for role in (MIGRATOR, RUNTIME, BACKUP)
                    }
                    for statement in db_roles.bootstrap_sql(
                        database=database, previous_owner=c.superuser, verifiers=verifiers
                    ):
                        conn.execute(statement)  # type: ignore[arg-type]
                    for statement in db_roles.runtime_grants_sql():
                        conn.execute(statement)  # type: ignore[arg-type]
                    # The verifier: a reader's shape (SELECT only), a login of its own.
                    conn.execute(
                        f"CREATE ROLE {VERIFIER} LOGIN NOINHERIT PASSWORD "
                        f"'{scram_verifier(passwords[VERIFIER])}'"
                    )
                    conn.execute(f'GRANT CONNECT ON DATABASE "{database}" TO {VERIFIER}')
                    conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {VERIFIER}")
                yield c
            finally:
                admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
                for role in ALL_ROLES:
                    admin.execute(f'DROP ROLE IF EXISTS "{role}"')
        finally:
            admin.execute("SELECT pg_advisory_unlock(%s)", [LOCK])


def _state(c: Cluster, user: str, *, assume: str = "", process: str = "web") -> db_roles.RoleState:
    with c.connect(user, assume=assume) as conn, conn.cursor() as cursor:
        return db_roles.role_state(cursor, process_role=process, assume_role=assume)


def _problems(state: db_roles.RoleState) -> str:
    return " | ".join(state.problems)


# -- positive controls -------------------------------------------------------------------


def test_the_runtime_login_is_exactly_the_runtime(cluster: Cluster) -> None:
    state = _state(cluster, RUNTIME)
    assert state.state == db_roles.STATE_SPLIT, _problems(state)
    assert (state.session_user, state.current_user) == (RUNTIME, RUNTIME)
    assert state.problems == ()


def test_the_runtime_holds_its_required_grants_and_uses_them(cluster: Cluster) -> None:
    with cluster.connect(RUNTIME) as conn:
        conn.execute("INSERT INTO matters_matter (title) VALUES ('x')")
        conn.execute("UPDATE matters_matter SET title = 'y'")
        conn.execute("DELETE FROM matters_matter")
        assert conn.execute("SELECT count(*) FROM django_migrations").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO django_migrations (app, name) VALUES ('x', 'y')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(f"SET ROLE {OWNER}")


def test_the_migration_logs_in_as_the_migrator_and_acts_as_the_owner(cluster: Cluster) -> None:
    state = _state(cluster, MIGRATOR, assume=OWNER, process="migrate")
    assert state.state == db_roles.STATE_MIGRATION, _problems(state)
    assert (state.session_user, state.current_user) == (MIGRATOR, OWNER)


def test_the_migrator_gets_the_owners_privileges_only_after_set_role(cluster: Cluster) -> None:
    with cluster.connect(MIGRATOR) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM matters_matter")
        conn.execute(f"SET ROLE {OWNER}")
        conn.execute("SELECT count(*) FROM matters_matter")


def test_the_bootstrap_superuser_is_the_known_pre_cutover_state(cluster: Cluster) -> None:
    state = _state(cluster, cluster.superuser)
    assert state.state == db_roles.STATE_PRE_CUTOVER
    assert not state.drifted


# -- negative controls 1-7 ---------------------------------------------------------------


def test_neg_1_web_given_the_migrators_credentials_is_drift(cluster: Cluster) -> None:
    state = _state(cluster, MIGRATOR)
    assert state.state == db_roles.STATE_DRIFT
    assert f"the session logs in as {MIGRATOR}, designed {RUNTIME}" in _problems(state)


def test_neg_2_a_runtime_process_with_assume_role_is_drift(cluster: Cluster) -> None:
    # The migrator's whole file in a runtime process: it does SET ROLE to the owner.
    state = _state(cluster, MIGRATOR, assume=OWNER, process="web")
    assert state.state == db_roles.STATE_DRIFT
    assert "a runtime process has POSTGRES_ASSUME_ROLE=juristid_owner" in _problems(state)
    # ... and a worker, and a process that names no role at all.
    for process in ("worker", ""):
        assert _state(cluster, MIGRATOR, assume=OWNER, process=process).drifted
    # The runtime login with the variable set (its SET ROLE would fail): still drift.
    with cluster.connect(RUNTIME) as conn, conn.cursor() as cursor:
        state = db_roles.role_state(cursor, process_role="web", assume_role=OWNER)
    assert state.state == db_roles.STATE_DRIFT


def test_neg_3_the_verifier_as_the_runtime_is_drift(cluster: Cluster) -> None:
    state = _state(cluster, VERIFIER)
    assert state.state == db_roles.STATE_DRIFT
    assert f"the session logs in as {VERIFIER}, designed {RUNTIME}" in _problems(state)


def test_neg_4_a_missing_business_privilege_is_drift(cluster: Cluster) -> None:
    cluster.admin(f"REVOKE DELETE ON matters_matter FROM {RUNTIME}")
    try:
        state = _state(cluster, RUNTIME)
        assert state.state == db_roles.STATE_DRIFT
        assert "matters_matter (DELETE)" in _problems(state)
    finally:
        cluster.admin(f"GRANT DELETE ON matters_matter TO {RUNTIME}")
    assert _state(cluster, RUNTIME).state == db_roles.STATE_SPLIT


@pytest.mark.parametrize(
    ("break_sql", "repair_sql", "expected"),
    [
        (f"ALTER ROLE {MIGRATOR} CREATEDB", f"ALTER ROLE {MIGRATOR} NOCREATEDB", "has CREATEDB"),
        (
            f"ALTER ROLE {MIGRATOR} CREATEROLE",
            f"ALTER ROLE {MIGRATOR} NOCREATEROLE",
            "has CREATEROLE",
        ),
        (f"ALTER ROLE {MIGRATOR} INHERIT", f"ALTER ROLE {MIGRATOR} NOINHERIT", "is INHERIT"),
        (
            f"ALTER ROLE {MIGRATOR} CONNECTION LIMIT 20",
            f"ALTER ROLE {MIGRATOR} CONNECTION LIMIT 4",
            "CONNECTION LIMIT 20",
        ),
        (
            f"GRANT pg_read_all_data TO {MIGRATOR}",
            f"REVOKE pg_read_all_data FROM {MIGRATOR}",
            "memberships are [",
        ),
        (
            f"GRANT {OWNER} TO {MIGRATOR} WITH INHERIT TRUE",
            f"GRANT {OWNER} TO {MIGRATOR} WITH INHERIT FALSE",
            "inherit on",
        ),
        (
            f"GRANT {OWNER} TO {MIGRATOR} WITH ADMIN TRUE",
            f"REVOKE ADMIN OPTION FOR {OWNER} FROM {MIGRATOR}",
            "admin on",
        ),
        (f"ALTER ROLE {OWNER} LOGIN", f"ALTER ROLE {OWNER} NOLOGIN", "can log in"),
    ],
    ids=[
        "createdb",
        "createrole",
        "inherit",
        "connlimit",
        "extra-membership",
        "inherit-membership",
        "admin-membership",
        "owner-login",
    ],
)
def test_neg_5_a_migrator_out_of_its_shape_is_refused(
    cluster: Cluster, break_sql: str, repair_sql: str, expected: str
) -> None:
    cluster.admin(break_sql)
    try:
        state = _state(cluster, MIGRATOR, assume=OWNER, process="migrate")
        assert state.state == db_roles.STATE_MIGRATION_DRIFT
        assert expected in _problems(state)
    finally:
        cluster.admin(repair_sql)
    assert _state(cluster, MIGRATOR, assume=OWNER, process="migrate").state == (
        db_roles.STATE_MIGRATION
    )


@pytest.mark.parametrize("privilege", ["UPDATE", "USAGE, SELECT, UPDATE"])
def test_neg_6_sequence_modification_beyond_scope_is_drift(
    cluster: Cluster, privilege: str
) -> None:
    cluster.admin(f"GRANT {privilege} ON SEQUENCE matters_matter_id_seq TO {RUNTIME}")
    try:
        state = _state(cluster, RUNTIME)
        assert state.state == db_roles.STATE_DRIFT
        assert "matters_matter_id_seq (UPDATE)" in _problems(state)
    finally:
        cluster.admin(f"REVOKE UPDATE ON SEQUENCE matters_matter_id_seq FROM {RUNTIME}")


@pytest.mark.parametrize(
    ("login", "assume", "expected"),
    [
        ("superuser", "", "logs in as {superuser}, designed juristid_migrator"),
        ("superuser", OWNER, "logs in as {superuser}, designed juristid_migrator"),
        (RUNTIME, "", "logs in as juristid_app, designed juristid_migrator"),
        (VERIFIER, "", "logs in as juristid_verify, designed juristid_migrator"),
        (MIGRATOR, "", "has no POSTGRES_ASSUME_ROLE"),
    ],
    ids=["superuser", "superuser-set-role", "runtime", "verifier", "migrator-without-set-role"],
)
def test_neg_7_an_unauthorised_migration_process_is_refused(
    cluster: Cluster, login: str, assume: str, expected: str
) -> None:
    user = cluster.superuser if login == "superuser" else login
    state = _state(cluster, user, assume=assume, process="migrate")
    assert state.state == db_roles.STATE_MIGRATION_DRIFT
    assert expected.format(superuser=cluster.superuser) in _problems(state)


# -- the same verdicts from separate processes, configured by environment only ------------


def _manage(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this interpreter, the repository's manage.py
        [sys.executable, "manage.py", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def test_the_command_confirms_the_runtime(cluster: Cluster) -> None:
    result = _manage(cluster.env(RUNTIME, JURISTID_PROCESS_ROLE="web"), "database_roles", "--check")
    assert result.returncode == 0, result.stderr
    assert f"STATE split login={RUNTIME} acting={RUNTIME} process=web" in result.stdout
    assert cluster.passwords[RUNTIME] not in result.stdout + result.stderr


def test_the_command_confirms_the_migration_process(cluster: Cluster) -> None:
    env = cluster.env(MIGRATOR, JURISTID_PROCESS_ROLE="migrate", POSTGRES_ASSUME_ROLE=OWNER)
    result = _manage(env, "database_roles", "--check")
    assert result.returncode == 0, result.stderr
    assert f"STATE migration login={MIGRATOR} acting={OWNER} process=migrate" in result.stdout


def test_the_command_refuses_the_migrators_file_in_web(cluster: Cluster) -> None:
    env = cluster.env(MIGRATOR, JURISTID_PROCESS_ROLE="web", POSTGRES_ASSUME_ROLE=OWNER)
    result = _manage(env, "database_roles", "--status")
    assert result.returncode == 1
    assert "STATE drift" in result.stdout
    assert "a runtime process has POSTGRES_ASSUME_ROLE" in result.stdout


def test_status_is_quiet_before_the_split_and_check_is_not(cluster: Cluster) -> None:
    env = cluster.env(cluster.superuser, JURISTID_PROCESS_ROLE="web")
    status = _manage(env, "database_roles", "--status")
    assert status.returncode == 0, status.stderr
    assert f"STATE pre-cutover login={cluster.superuser}" in status.stdout
    check = _manage(env, "database_roles", "--check")
    assert check.returncode != 0


# -- the migrate service's guard around a real command -----------------------------------


def _python_shim(tmp_path: Path) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "python"
    shim.write_text(
        f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    shim.chmod(0o755)
    return bin_dir.as_posix()


def _guard(c: Cluster, tmp_path: Path, user: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = c.env(user, JURISTID_PROCESS_ROLE="migrate", POSTGRES_ASSUME_ROLE=OWNER, **extra)
    env["PATH"] = f"{_python_shim(tmp_path)}{os.pathsep}{env.get('PATH', '')}"
    return subprocess.run(  # noqa: S603 - the repository's own script, fixed arguments
        [SH, GUARD.as_posix(), "echo", "RAN"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


needs_sh = pytest.mark.skipif(SH is None, reason="a POSIX shell is needed")


@needs_sh
def test_the_guard_runs_the_command_for_the_confirmed_migrator(cluster: Cluster, tmp_path) -> None:
    result = _guard(cluster, tmp_path, MIGRATOR)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "RAN"
    assert cluster.passwords[MIGRATOR] not in result.stdout + result.stderr


@needs_sh
def test_the_guard_stops_a_migrator_the_database_does_not_confirm(
    cluster: Cluster, tmp_path
) -> None:
    cluster.admin(f"ALTER ROLE {MIGRATOR} CREATEDB")
    try:
        result = _guard(cluster, tmp_path, MIGRATOR)
    finally:
        cluster.admin(f"ALTER ROLE {MIGRATOR} NOCREATEDB")
    assert result.returncode == 2
    assert "RAN" not in result.stdout
    assert f"role {MIGRATOR} has CREATEDB" in result.stderr
    assert "does not confirm the designed migration identity" in result.stderr

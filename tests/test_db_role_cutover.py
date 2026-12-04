"""The database-role cutover's deployment side (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md).

What changes on the host when the roles are split, held here without Docker:

* `scripts/migrate-guard.sh`, the `migrate` service's entrypoint, refuses to run
  anything unless the migrator's env file supplied POSTGRES_ASSUME_ROLE and a
  login that is neither the runtime role, the bootstrap superuser nor the owner;
* the release plan (`scripts/deploy/lib.sh` `deployment_plan`) is today's plan
  until `juristid-migrate.env` exists, and the migrator's plan after;
* the administrative commands written for a superuser `web` (`mcp_db_role` and
  `mcp_writer_db_role --apply`) refuse by name on a non-superuser connection and
  refuse the runtime role as the grantor, instead of failing half-way;
* the env-file templates say what they must and hold no real value.

The Docker half (Compose resolving the files, the `db` hash unchanged) is the CI
compose job's; the PostgreSQL half (the roles themselves, the rollbacks) is
`tests/test_database_roles.py` and `devtools/db_roles_prototype.sh`.
"""

from __future__ import annotations

import io
import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection

from app.core import db_roles

ROOT = Path(settings.BASE_DIR)
GUARD = ROOT / "scripts" / "migrate-guard.sh"
LIB = ROOT / "scripts" / "deploy" / "lib.sh"
DEPLOY = ROOT / "deploy" / "unraid-main"
SH = shutil.which("sh") or shutil.which("bash")
BASH = shutil.which("bash")
TARGET = "b" * 40
COMPOSE = "docker compose -p juristid-main -f deploy/unraid-main/compose.yml"

needs_sh = pytest.mark.skipif(SH is None or BASH is None, reason="a POSIX shell is needed")


# -- the migrate service's guard -------------------------------------------------------


def _guard(env: dict[str, str], *command: str) -> subprocess.CompletedProcess[str]:
    clean = {key: value for key, value in os.environ.items() if not key.startswith("POSTGRES_")}
    return subprocess.run(  # noqa: S603 - the repository's own script, fixed arguments
        [SH, GUARD.as_posix(), *command],
        env={**clean, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@needs_sh
@pytest.mark.parametrize(
    "env",
    [
        {},
        {"POSTGRES_USER": "juristid_migrator"},
        {"POSTGRES_USER": "juristid_migrator", "POSTGRES_ASSUME_ROLE": ""},
    ],
    ids=["nothing", "no-assume-role", "empty-assume-role"],
)
def test_the_guard_refuses_without_the_migrators_env_file(env):
    result = _guard(env, "echo", "RAN")
    assert result.returncode == 2
    assert "RAN" not in result.stdout
    assert "STOP: POSTGRES_ASSUME_ROLE is not set" in result.stderr
    assert "run --rm web python manage.py migrate" in result.stderr


@needs_sh
@pytest.mark.parametrize("login", ["", "juristid", "juristid_app", "juristid_owner"])
def test_the_guard_refuses_any_login_but_the_migrator(login):
    result = _guard(
        {"POSTGRES_USER": login, "POSTGRES_ASSUME_ROLE": "juristid_owner"}, "echo", "RAN"
    )
    assert result.returncode == 2, result.stdout
    assert "RAN" not in result.stdout
    assert "must be the migrator login" in result.stderr


@needs_sh
def test_the_guard_runs_the_command_as_the_migrator_and_prints_no_value():
    secret = secrets.token_urlsafe(16)
    result = _guard(
        {
            "POSTGRES_USER": "juristid_migrator",
            "POSTGRES_PASSWORD": secret,
            "POSTGRES_ASSUME_ROLE": "juristid_owner",
        },
        "echo",
        "RAN",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "RAN"
    assert secret not in result.stdout + result.stderr


@needs_sh
def test_the_guard_refuses_an_empty_command():
    result = _guard(
        {"POSTGRES_USER": "juristid_migrator", "POSTGRES_ASSUME_ROLE": "juristid_owner"}
    )
    assert result.returncode == 2
    assert "nothing to run" in result.stderr


# -- the release plan ------------------------------------------------------------------------


def _bash(script: str) -> str:
    result = subprocess.run(  # noqa: S603 - a fixed interpreter and a generated literal
        [BASH, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _plan(*extra: str) -> list[str]:
    args = " ".join(f'"{value}"' for value in extra)
    out = _bash(
        f'. "{LIB.as_posix()}"\n'
        "deployment_plan juristid-main deploy/unraid-main/compose.yml /srv/repo "
        f'"{TARGET}" {args}\n'
    )
    return [line.strip() for line in out.splitlines() if line.strip()]


def _commands(lines: list[str]) -> list[str]:
    return [line for line in lines if not line.startswith("#")]


@needs_sh
@pytest.mark.parametrize(
    "extra",
    [(), ("absent", "absent"), ("absent", "absent", "single")],
    ids=["five-arguments", "six-arguments", "single"],
)
def test_before_the_split_the_plan_is_exactly_todays(extra):
    """Stage 0: nothing on the host says the roles are split, so nothing moves."""
    lines = _commands(_plan(*extra))
    migrations = [line for line in lines if line.endswith("manage.py migrate")]
    assert migrations == [f"{COMPOSE} run --rm web python manage.py migrate"]
    assert not any("run --rm migrate" in line for line in lines)
    assert not any("--apply-runtime-grants" in line for line in lines)


@needs_sh
def test_after_the_split_the_migrator_migrates_and_reasserts_the_runtime_grants():
    lines = _commands(_plan("absent", "absent", "split"))
    migrate = lines.index(f"{COMPOSE} run --rm migrate python manage.py migrate")
    grants = lines.index(
        f"{COMPOSE} run --rm migrate python manage.py database_roles --apply-runtime-grants"
    )
    backup = next(i for i, line in enumerate(lines) if "juristid-backup.sh" in line)
    up = lines.index(f"{COMPOSE} up -d --no-build")
    assert backup < migrate < grants < up
    assert not any(line.endswith("run --rm web python manage.py migrate") for line in lines)
    # The read-only plan still asks web: SELECT on django_migrations is the runtime's.
    assert f"{COMPOSE} run --rm web python manage.py migration_plan" in lines


@needs_sh
def test_the_switch_is_the_migrators_env_file(tmp_path):
    lib = LIB.as_posix()
    assert _bash(f'. "{lib}"; migrate_env_state "{tmp_path.as_posix()}"').strip() == "single"
    (tmp_path / "juristid-migrate.env").write_text("POSTGRES_USER=x\n", encoding="utf-8")
    assert _bash(f'. "{lib}"; migrate_env_state "{tmp_path.as_posix()}"').strip() == "split"


def test_the_preflight_passes_the_state_and_checks_names_only() -> None:
    preflight = (ROOT / "scripts" / "deploy" / "juristid-deploy-preflight.sh").read_text(
        encoding="utf-8"
    )
    assert '"$migrate_state"' in preflight
    assert "migrate_env_state" in preflight
    # Names, never values: the check is a grep for KEY=.+, nothing is sourced or echoed.
    assert 'source "$migrate_env"' not in preflight and '. "$migrate_env"' not in preflight
    for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_ASSUME_ROLE"):
        assert key in preflight


# -- the env-file templates -----------------------------------------------------------------


def _keys(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key] = value
    return values


def test_the_migrator_template_names_the_migrator_and_the_owner():
    keys = _keys(DEPLOY / "juristid-migrate.env.example")
    assert keys["POSTGRES_USER"] == db_roles.MIGRATOR_ROLE
    assert keys["POSTGRES_ASSUME_ROLE"] == db_roles.OWNER_ROLE
    assert keys["POSTGRES_PASSWORD"].startswith("<")
    assert set(keys) == {"POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_ASSUME_ROLE"}


def test_the_db_init_template_holds_the_superusers_password_only():
    """No user name: the first-boot guard is compose.yml's literal `juristid`, not a file."""
    keys = _keys(DEPLOY / "juristid-db-init.env.example")
    assert set(keys) == {"POSTGRES_PASSWORD"}
    assert keys["POSTGRES_PASSWORD"].startswith("<")


# -- administrative commands after the split ---------------------------------------------


@pytest.mark.parametrize("command", ["mcp_db_role", "mcp_writer_db_role"])
@pytest.mark.parametrize("owner", [db_roles.RUNTIME_ROLE, db_roles.MIGRATOR_ROLE])
def test_print_sql_refuses_a_login_that_owns_nothing_as_the_owner(command, owner):
    with pytest.raises(CommandError, match=f"Pass --owner {db_roles.OWNER_ROLE}"):
        call_command(command, "--print-sql", "--owner", owner, stdout=io.StringIO())


@pytest.mark.parametrize("command", ["mcp_db_role", "mcp_writer_db_role"])
def test_print_sql_with_the_owner_role_prints_grants_as_the_owner(command):
    out = io.StringIO()
    call_command(command, "--print-sql", "--owner", db_roles.OWNER_ROLE, stdout=out)
    assert f'"{db_roles.OWNER_ROLE}"' in out.getvalue() or db_roles.OWNER_ROLE in out.getvalue()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.parametrize("command", ["mcp_db_role", "mcp_writer_db_role"])
def test_apply_on_a_non_superuser_connection_refuses_by_name_and_changes_nothing(command):
    """What `exec -T web … --apply` does once web connects as juristid_app."""
    role = f"juristid_nosuper_t{secrets.token_hex(4)}"
    target = f"juristid_target_t{secrets.token_hex(4)}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            pytest.skip("INTEGRATION: the test database's role is not a superuser")
        cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER')
    try:
        with connection.cursor() as cursor:
            cursor.execute(f'SET ROLE "{role}"')
        with pytest.raises(CommandError) as refused:
            call_command(
                command,
                "--apply",
                "--role",
                target,
                "--owner",
                db_roles.OWNER_ROLE,
                stdout=io.StringIO(),
            )
        message = str(refused.value)
        assert "not a superuser" in message and "Nothing was changed" in message
        assert "--print-sql" in message and "\\password" in message
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [target])
            assert cursor.fetchone() is None
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")
            cursor.execute(f'DROP ROLE IF EXISTS "{role}"')


@pytest.mark.django_db
def test_apply_refusal_is_silent_for_a_superuser():
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            pytest.skip("the test database login is not a superuser here")
        assert db_roles.apply_refusal(cursor, command="mcp_db_role") is None


@pytest.mark.parametrize("command", ["mcp_db_role", "mcp_writer_db_role"])
def test_print_sql_with_a_password_prints_only_its_verifier(command):
    """After the split the MCP passwords are set through psql: never in clear text."""
    password = secrets.token_urlsafe(24)
    out = io.StringIO()
    call_command(
        command,
        "--print-sql",
        "--owner",
        db_roles.OWNER_ROLE,
        "--password-stdin",
        stdout=out,
        stdin=io.StringIO(password + "\n"),
    )
    printed = out.getvalue()
    assert password not in printed
    assert "SCRAM-SHA-256$" in printed
    assert "only as its SCRAM-SHA-256 verifier" in printed


@pytest.mark.parametrize("command", ["mcp_db_role", "mcp_writer_db_role"])
@pytest.mark.parametrize("bad", ["short", "replace-me-with-something-long"])
def test_print_sql_refuses_a_short_or_placeholder_password(command, bad):
    """--print-sql used to refuse any password; it now takes one, under the --apply rules."""
    with pytest.raises(CommandError, match="Nothing was changed"):
        call_command(
            command,
            "--print-sql",
            "--owner",
            db_roles.OWNER_ROLE,
            "--password-stdin",
            stdout=io.StringIO(),
            stdin=io.StringIO(bad + "\n"),
        )

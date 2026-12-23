"""The database-role cutover's deployment side (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md).

What changes on the host when the roles are split, held here without Docker:

* `scripts/migrate-guard.sh`, the `migrate` service's entrypoint, refuses to run
  anything unless the process is the migrate service (JURISTID_PROCESS_ROLE=migrate),
  the login is exactly juristid_migrator, POSTGRES_ASSUME_ROLE exactly
  juristid_owner, and the database confirms that identity (`database_roles
  --check`; the real-login half is tests/test_db_role_identity.py);
* the release plan (`scripts/deploy/lib.sh` `deployment_plan`) is today's plan
  while the database is the superuser's and no migrator file exists, the
  migrator's plan when both say split, and a STOP when they disagree;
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


MIGRATION_ENV = {
    "JURISTID_PROCESS_ROLE": "migrate",
    "POSTGRES_USER": "juristid_migrator",
    "POSTGRES_ASSUME_ROLE": "juristid_owner",
}


def _fake_python(tmp_path: Path, *, exit_code: int) -> str:
    """A `python` that stands in for `manage.py database_roles --check`: the guard's
    own logic is tested here, the database's answer in tests/test_db_role_identity.py."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "python"
    fake.write_text(
        f'#!/bin/sh\necho "CHECKED $*"\necho "PROBLEM fake verdict" >&2\nexit {exit_code}\n',
        encoding="utf-8",
        newline="\n",
    )
    fake.chmod(0o755)
    return bin_dir.as_posix()


def _guard(
    env: dict[str, str], *command: str, path: str | None = None
) -> subprocess.CompletedProcess[str]:
    clean = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("POSTGRES_") and key != "JURISTID_PROCESS_ROLE"
    }
    if path:
        clean["PATH"] = f"{path}{os.pathsep}{clean.get('PATH', '')}"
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
        {"JURISTID_PROCESS_ROLE": "migrate"},
        {"JURISTID_PROCESS_ROLE": "migrate", "POSTGRES_USER": "juristid_migrator"},
        {
            "JURISTID_PROCESS_ROLE": "migrate",
            "POSTGRES_USER": "juristid_migrator",
            "POSTGRES_ASSUME_ROLE": "",
        },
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
@pytest.mark.parametrize(
    "login",
    ["", "juristid", "juristid_app", "juristid_owner", "juristid_migrator2", "Juristid_migrator"],
)
def test_the_guard_accepts_the_migrator_login_by_exact_name_only(login, tmp_path):
    result = _guard(
        {**MIGRATION_ENV, "POSTGRES_USER": login},
        "echo",
        "RAN",
        path=_fake_python(tmp_path, exit_code=0),
    )
    assert result.returncode == 2, result.stdout
    assert "RAN" not in result.stdout and "CHECKED" not in result.stdout
    assert "POSTGRES_USER must be exactly juristid_migrator" in result.stderr


@needs_sh
@pytest.mark.parametrize("assume", ["juristid", "juristid_app", "juristid_owner2", "postgres"])
def test_the_guard_accepts_the_owner_by_exact_name_only(assume, tmp_path):
    result = _guard(
        {**MIGRATION_ENV, "POSTGRES_ASSUME_ROLE": assume},
        "echo",
        "RAN",
        path=_fake_python(tmp_path, exit_code=0),
    )
    assert result.returncode == 2
    assert "POSTGRES_ASSUME_ROLE must be exactly juristid_owner" in result.stderr


@needs_sh
@pytest.mark.parametrize("process_role", ["", "web", "worker", "mcp", "migrate "])
def test_the_guard_belongs_to_the_migrate_service_only(process_role, tmp_path):
    """Negative control 7: an unauthorised process cannot use the migration path."""
    result = _guard(
        {**MIGRATION_ENV, "JURISTID_PROCESS_ROLE": process_role},
        "echo",
        "RAN",
        path=_fake_python(tmp_path, exit_code=0),
    )
    assert result.returncode == 2
    assert "RAN" not in result.stdout
    assert "JURISTID_PROCESS_ROLE is not 'migrate'" in result.stderr


@needs_sh
def test_the_guard_runs_the_command_only_after_the_database_confirms(tmp_path):
    secret = secrets.token_urlsafe(16)
    result = _guard(
        {**MIGRATION_ENV, "POSTGRES_PASSWORD": secret},
        "echo",
        "RAN",
        path=_fake_python(tmp_path, exit_code=0),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "RAN"
    assert secret not in result.stdout + result.stderr


@needs_sh
def test_the_guard_stops_when_the_database_does_not_confirm(tmp_path):
    result = _guard(MIGRATION_ENV, "echo", "RAN", path=_fake_python(tmp_path, exit_code=1))
    assert result.returncode == 2
    assert "RAN" not in result.stdout
    assert "CHECKED manage.py database_roles --check" in result.stderr
    assert "  PROBLEM fake verdict" in result.stderr
    assert "does not confirm the designed migration identity" in result.stderr


@needs_sh
def test_the_guard_refuses_an_empty_command(tmp_path):
    result = _guard(MIGRATION_ENV, path=_fake_python(tmp_path, exit_code=0))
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
@pytest.mark.parametrize(
    ("owner", "env", "expected"),
    [
        ("juristid", None, "single"),
        (
            "juristid_owner",
            "POSTGRES_USER=juristid_migrator\nPOSTGRES_PASSWORD=x\nPOSTGRES_ASSUME_ROLE=juristid_owner\n",
            "split",
        ),
        ("juristid_owner", None, "inconsistent:the database is owned by juristid_owner"),
        (
            "juristid",
            "POSTGRES_USER=juristid_migrator\nPOSTGRES_PASSWORD=x\nPOSTGRES_ASSUME_ROLE=juristid_owner\n",
            "inconsistent:juristid-migrate.env exists but the database is still owned by juristid",
        ),
        (
            "juristid_owner",
            "POSTGRES_USER=juristid_migrator\nPOSTGRES_PASSWORD=x\n",
            "inconsistent:juristid-migrate.env is incomplete",
        ),
        (
            "juristid_owner",
            "POSTGRES_USER=juristid_app\nPOSTGRES_PASSWORD=x\nPOSTGRES_ASSUME_ROLE=juristid_owner\n",
            "inconsistent:juristid-migrate.env is incomplete",
        ),
        (
            "juristid_owner",
            "POSTGRES_USER=juristid_migrator\nPOSTGRES_PASSWORD=\nPOSTGRES_ASSUME_ROLE=juristid_owner\n",
            "inconsistent:juristid-migrate.env is incomplete",
        ),
        ("", None, "inconsistent:the database owner could not be read"),
        ("postgres", None, "inconsistent:the database owner could not be read"),
    ],
    ids=[
        "stage-0",
        "split",
        "owner-without-file",
        "stale-file",
        "no-assume-role",
        "wrong-login",
        "empty-password",
        "owner-unreadable",
        "foreign-owner",
    ],
)
def test_the_cutover_state_needs_the_database_and_the_file_to_agree(tmp_path, owner, env, expected):
    """P2-03: the file's presence alone never decides the migration path."""
    if env is not None:
        (tmp_path / "juristid-migrate.env").write_text(env, encoding="utf-8", newline="\n")
    out = _bash(f'. "{LIB.as_posix()}"; db_role_cutover_state "{tmp_path.as_posix()}" "{owner}"')
    assert out.strip().startswith(expected), out
    assert "=x" not in out


@needs_sh
def test_an_inconsistent_state_plans_no_migration_at_all():
    lines = _plan("absent", "absent", "inconsistent:the database owner could not be read")
    stops = [line for line in lines if line.startswith("# STOP: no migration path is safe here")]
    assert stops, lines
    assert not any(line.endswith("manage.py migrate") for line in _commands(lines))


def test_the_preflight_passes_the_state_and_checks_names_only() -> None:
    preflight = (ROOT / "scripts" / "deploy" / "juristid-deploy-preflight.sh").read_text(
        encoding="utf-8"
    )
    assert '"$migrate_state"' in preflight
    assert "db_role_cutover_state" in preflight
    assert "database_owner_now" in preflight
    # The process marker and the bootstrap password never belong in the runtime file.
    for key in ("JURISTID_PROCESS_ROLE", "POSTGRES_ASSUME_ROLE", "JURISTID_DB_BOOTSTRAP_PASSWORD"):
        assert key in preflight
    # Names, never values: the migrator file is grepped (lib.sh db_role_cutover_state),
    # nothing is sourced or echoed.
    assert 'source "$migrate_env"' not in preflight and '. "$migrate_env"' not in preflight
    lib = LIB.read_text(encoding="utf-8")
    state = lib[lib.index("db_role_cutover_state() {") :]
    state = state[: state.index("\n}\n")]
    for line in ("POSTGRES_USER=juristid_migrator", "POSTGRES_ASSUME_ROLE=juristid_owner"):
        assert line in state
    assert "^POSTGRES_PASSWORD=.+" in state
    assert "source " not in state and 'echo "$(' not in state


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


def test_the_db_init_template_holds_the_bootstrap_only_password():
    """P2-02: a key no other file names, so the runtime's juristid.env cannot initialise a
    cluster; no user name: the first-boot guard is compose.yml's literal `juristid`."""
    keys = _keys(DEPLOY / "juristid-db-init.env.example")
    assert set(keys) == {"JURISTID_DB_BOOTSTRAP_PASSWORD"}
    assert keys["JURISTID_DB_BOOTSTRAP_PASSWORD"].startswith("<")
    for other in (".env.example", "juristid-migrate.env.example"):
        assert "JURISTID_DB_BOOTSTRAP_PASSWORD" not in _keys(DEPLOY / other)


def test_db_takes_its_password_from_the_bootstrap_only_variable():
    import yaml

    compose = yaml.safe_load((DEPLOY / "compose.yml").read_text(encoding="utf-8"))
    db = compose["services"]["db"]
    assert db["environment"]["POSTGRES_PASSWORD"] == "${JURISTID_DB_BOOTSTRAP_PASSWORD:-}"  # noqa: S105
    assert "env_file" not in db
    roles = {
        name: (service.get("environment") or {}).get("JURISTID_PROCESS_ROLE")
        for name, service in compose["services"].items()
        if "juristid-main-web" in str(service.get("image", ""))
    }
    assert roles["web"] == "web"
    assert roles["migrate"] == "migrate"
    workers = ("intake-reader", "searchindex", "intake-sweeper", "notifications", "file-scanner")
    for worker in workers:
        assert roles[worker] == "worker", worker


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

"""The release kit's declared state agrees with the code it declares (ops/kit, OPS-05).

`ops/kit/expected-state/r108.state` replaces the r104 kit's frozen pins («12
withheld», «168|180») with values derived from the code. These tests hold the
declaration to the code: a change to either MCP role's tables, writes or
sequences, or a migration that adds a public table, fails here, in the same
change, and not on deployment night. The shell gates themselves are tested by
`ops/kit/tests/run-tests.sh` and `e2e-kit.sh` (the CI quality job).
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest
from django.db import connection

from app.mcp_server import db_role as reader
from app.mcp_writes import db_role as writer

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATE = ROOT / "ops" / "kit" / "expected-state" / "r108.state"


def _declared() -> dict[str, str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is needed to read the declaration as the kit does")
    script = (
        'set -e; source "$1"; '
        'for v in $(compgen -v KIT_); do printf "%s\\0%s\\0" "$v" "${!v}"; done'
    )
    out = subprocess.run(  # noqa: S603 - the repository's own file, read by bash as the kit does
        [bash, "-c", script, "bash", STATE.as_posix()],
        capture_output=True,
        check=True,
    ).stdout.decode()
    parts = out.split("\0")[:-1]
    return dict(zip(parts[::2], parts[1::2], strict=True))


@pytest.fixture(scope="module")
def declared() -> dict[str, str]:
    return _declared()


def _words(value: str) -> set[str]:
    return set(value.split())


def test_the_role_names_are_the_code_defaults(declared):
    assert declared["KIT_READER_ROLE"] == reader.DEFAULT_ROLE
    assert declared["KIT_WRITER_ROLE"] == writer.DEFAULT_ROLE


def test_the_reader_withholds_exactly_what_the_code_withholds(declared):
    assert _words(declared["KIT_READER_WITHHELD"]) == set(reader.WITHHELD_TABLES)


def test_the_writer_reads_exactly_its_readable_list(declared):
    assert _words(declared["KIT_WRITER_READABLE"]) == set(writer.READABLE)


def test_the_writer_writes_exactly_the_gateway_writes(declared):
    code = {f"{table}:{priv}" for table, privs in writer.WRITE_ALLOWLIST.items() for priv in privs}
    assert _words(declared["KIT_WRITER_WRITES"]) == code


def test_neither_role_is_declared_any_sequence_privilege_and_both_revoke_them(declared):
    assert declared["KIT_READER_SEQUENCE_PRIVS"] == ""
    assert declared["KIT_WRITER_SEQUENCE_PRIVS"] == ""
    reader_sql = "\n".join(
        reader.role_sql(role="juristid_mcp", owner="juristid", database="juristid")
    )
    writer_sql = "\n".join(
        writer.role_sql(role="juristid_mcp_writer", owner="juristid", database="juristid")
    )
    for sql in (reader_sql, writer_sql):
        assert "REVOKE ALL ON ALL SEQUENCES IN SCHEMA public" in sql


@pytest.mark.django_db
def test_the_declared_table_counts_are_the_migrated_schema(declared):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname, c.relkind FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm')"
        )
        rows = cursor.fetchall()
    tables = {name for name, kind in rows if kind in ("r", "p")}
    views = {name for name, kind in rows if kind in ("v", "m")}
    assert len(tables) == int(declared["KIT_PUBLIC_TABLES"])
    assert set(reader.WITHHELD_TABLES) <= tables
    assert len(tables) - len(reader.WITHHELD_TABLES) == int(declared["KIT_READER_READABLE_TABLES"])
    assert views == _words(declared["KIT_READER_VIEWS"])
    readable = int(declared["KIT_READER_READABLE_TABLES"]) + len(views)
    assert declared["KIT_READER_RELATIONS"] == f"{readable}|{len(rows)}"


def test_the_timing_table_leaves_every_step_its_margin(declared):
    backup = int(declared["KIT_BACKUP_AT"])
    quiet_from = int(declared["KIT_QUIET_FROM"])
    assert quiet_from < backup < int(declared["KIT_CYCLE_AT"]) < int(declared["KIT_QUIET_UNTIL"])
    d1, d2, accept = (
        int(declared[k]) for k in ("KIT_D1_MINUTES", "KIT_D2_MINUTES", "KIT_ACCEPT_MINUTES")
    )
    latest_d1 = backup - int(declared["KIT_END_MARGIN"]) - 2 * (d1 + d2 + accept)
    assert latest_d1 >= 18 * 60, "d1 must still be able to start in the evening"

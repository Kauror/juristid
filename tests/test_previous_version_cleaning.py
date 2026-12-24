"""The previous version's tests can clean up on a newer database (docs/adr/0273)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.management.color import no_style
from django.db import IntegrityError, NotSupportedError, ProgrammingError, connection
from django.db.backends.postgresql.operations import DatabaseOperations

from scripts.ci.previous_version import newer_tables

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.django_db
def test_a_table_the_previous_version_does_not_know_is_emptied_too(monkeypatch):
    monkeypatch.setattr(DatabaseOperations, "sql_flush", DatabaseOperations.sql_flush)

    def clean() -> None:
        for statement in connection.ops.sql_flush(no_style(), ["older"]):
            cursor.execute(statement)

    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE older (id int PRIMARY KEY)")
        cursor.execute("CREATE TEMP TABLE newer (older_id int REFERENCES older)")
        cursor.execute("INSERT INTO older VALUES (1)")
        cursor.execute("INSERT INTO newer VALUES (1)")
        cursor.execute("SAVEPOINT before")
        with pytest.raises(NotSupportedError, match="cannot truncate a table"):
            clean()
        cursor.execute("ROLLBACK TO before")
        newer_tables.pytest_configure()
        clean()
        cursor.execute("SELECT (SELECT count(*) FROM older) + (SELECT count(*) FROM newer)")
        assert cursor.fetchone() == (0,)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ("ALTER TABLE older ADD COLUMN newer_fact text NOT NULL", IntegrityError),
        ("ALTER TABLE older RENAME COLUMN fact TO renamed", ProgrammingError),
        ("ALTER TABLE older ADD CHECK (fact <> 'as before')", IntegrityError),
    ],
)
def test_what_the_previous_version_cannot_write_still_fails(monkeypatch, change, refusal):
    """The plugin touches the cleaning alone: a real incompatibility stays a failed test."""
    monkeypatch.setattr(DatabaseOperations, "sql_flush", DatabaseOperations.sql_flush)
    newer_tables.pytest_configure()
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE older (id int PRIMARY KEY, fact text)")
        cursor.execute("INSERT INTO older (id, fact) VALUES (1, 'as before')")
        for statement in connection.ops.sql_flush(no_style(), ["older"]):
            cursor.execute(statement)
        cursor.execute(change)
        with pytest.raises(refusal):
            cursor.execute("INSERT INTO older (id, fact) VALUES (1, 'as before')")


def test_the_plugin_replaces_one_function(monkeypatch):
    before = dict(vars(DatabaseOperations))
    monkeypatch.setattr(DatabaseOperations, "sql_flush", DatabaseOperations.sql_flush)
    newer_tables.pytest_configure()
    after = dict(vars(DatabaseOperations))
    assert {name for name in after if after[name] is not before.get(name)} == {"sql_flush"}
    hooks = [name for name in vars(newer_tables) if name.startswith("pytest_")]
    assert hooks == ["pytest_configure"]


def test_pytest_can_load_it_the_way_the_workflow_does():
    """`-p` loads a plugin before anything of Django, where an import in the wrong order fails."""
    path = str(ROOT / "scripts" / "ci" / "previous_version")
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-p", "newer_tables", "--collect-only", "-q", __file__],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr

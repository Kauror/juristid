"""The previous version's tests can clean up on a newer database (docs/adr/0273)."""

from __future__ import annotations

import pytest
from django.core.management.color import no_style
from django.db import NotSupportedError, connection
from django.db.backends.postgresql.operations import DatabaseOperations

from scripts.ci.previous_version import newer_tables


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

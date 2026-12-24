"""A pytest plugin for the previous version's tests on the new version's database.

A test that commits empties its tables afterwards, with one TRUNCATE of every table its version
knows. PostgreSQL refuses that when a newer table refers to one of them, so every later test
failed for a reason the application never meets: it empties no table. With CASCADE the newer tables
are emptied too. Only the cleaning between tests is changed; what the previous version itself reads
and writes is not (.github/workflows/previous-on-new-schema.yml, docs/adr/0273).
"""

from __future__ import annotations

from typing import Any

import pytest


@pytest.hookimpl(trylast=True)
def pytest_configure() -> None:
    # Imported here: `-p` loads this file before Django can be imported in its own order.
    from django.db.backends.postgresql.operations import DatabaseOperations

    as_django_does = DatabaseOperations.sql_flush

    def with_the_newer_tables(self: Any, *args: Any, **options: Any) -> Any:
        return as_django_does(self, *args, **{**options, "allow_cascade": True})

    DatabaseOperations.sql_flush = with_the_newer_tables  # type: ignore[method-assign]

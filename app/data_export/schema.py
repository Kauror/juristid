"""Which shape of the tables an export was made from."""

from __future__ import annotations

from django.db import connection
from django.db.migrations.loader import MigrationLoader

#: Raised when a reader of the old folder would misread the new one.
FORMAT_VERSION = 1


def applied_migrations() -> dict[str, list[str]]:
    """The newest applied migration of every app."""
    loader = MigrationLoader(connection)
    newest: dict[str, list[str]] = {}
    for app, name in loader.graph.leaf_nodes():
        if (app, name) in loader.applied_migrations:
            newest.setdefault(app, []).append(name)
    return {app: sorted(names) for app, names in sorted(newest.items())}

"""`legacy_import.0035_lovable_night_derivation`: additive, reversible, and safe
under a code-only rollback to r102 (r103 PK-06, audit R99 PERF-03).

The release migrates while r102 still serves, and the documented rollback after
an additive release is code-only (deploy/unraid-main/RECOVERY.md). So:

* the migration is one `CreateModel` — the release gate's classifier
  (`app.core.deployment.consequential_operations`) finds nothing consequential;
* the new table holds **no foreign key**: r102 deletes stored readings
  (`lovable_sync.prune_snapshots`, retention) and runs exactly as before while
  rows here name those readings — a database reference without ``ON DELETE``
  would make r102's delete fail at commit;
* backwards to ``0034`` drops the table and only the table: its rows are derived
  (`lovable_review.persist_night_derivations`) and the next night stores them
  again; forwards again it comes back empty.

Runs through the real executor inside the test transaction (PostgreSQL DDL is
transactional), as `tests/test_entry_url_migration_reversal.py` does.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader

from app.core.deployment import consequential_operations
from app.legacy_import import lovable_review, lovable_sync
from app.legacy_import.lovable_review_models import LovableNightDerivation
from app.legacy_import.lovable_sync_models import (
    LovableSyncDecision,
    LovableSyncRun,
    LovableSyncSnapshot,
    SyncMode,
)
from tests.lovable_observability_support import Pilot, control, night_at

pytestmark = pytest.mark.django_db

BEFORE = ("legacy_import", "0034_lovable_parity_report")
ADDED = ("legacy_import", "0035_lovable_night_derivation")
TABLE = LovableNightDerivation._meta.db_table


def _leaf() -> tuple[str, str]:
    (leaf,) = MigrationExecutor(connection).loader.graph.leaf_nodes("legacy_import")
    return leaf


def migrate_to(target: tuple[str, str]) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate([target])


def _table_exists() -> bool:
    return TABLE in connection.introspection.table_names()


def _rows_of(table: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 - a model's own table
        return int(cursor.fetchone()[0])


@pytest.fixture
def restore_schema():
    yield
    migrate_to(_leaf())


@pytest.fixture
def nights():
    """Three stored nights and their derived comparisons."""
    control(SyncMode.COMPARE)
    pilot = Pilot()
    pilot.add(501)
    pilot.night(night_at(0))
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1))
    pilot.night(night_at(2))
    assert LovableNightDerivation.objects.count() == 3
    return pilot


def test_0035_is_one_new_table_and_nothing_else():
    loader = MigrationLoader(None, ignore_no_migrations=True)
    migration = loader.disk_migrations[ADDED]
    assert migration.dependencies == [BEFORE]
    assert [(type(op).__name__, op.name) for op in migration.operations] == [
        ("CreateModel", "LovableNightDerivation")
    ]
    before = loader.project_state(BEFORE)
    assert consequential_operations(migration, state=before) == {}


def test_the_new_table_references_no_other_table():
    """No foreign key at all: nothing r102 deletes can be refused because of it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE contype = 'f' AND conrelid = %s::regclass",
            [TABLE],
        )
        assert cursor.fetchall() == []


def test_r102s_retention_deletes_a_reading_the_table_still_names(nights):
    """r102's own `prune_snapshots` (unchanged in this release) with rows present."""
    named = set(LovableNightDerivation.objects.values_list("snapshot_id", flat=True))
    deleted = lovable_sync.prune_snapshots(now=night_at(2) + dt.timedelta(days=40))
    assert deleted >= 1
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # what a commit would check
    gone = named - set(LovableSyncSnapshot.objects.values_list("pk", flat=True))
    assert gone  # rows now name readings that are gone ...
    # ... and are never read: the next night's step (this release) removes them.
    assert lovable_review.persist_night_derivations(now=night_at(3)).pruned >= len(gone)


def test_r102_deletes_a_whole_run_with_its_reading_and_decisions(nights):
    run = LovableSyncRun.objects.order_by("started_at").first()
    assert run is not None
    LovableSyncRun.objects.filter(pk=run.pk).delete()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert not LovableSyncSnapshot.objects.filter(run_id=run.pk).exists()
    assert not LovableSyncDecision.objects.filter(run_id=run.pk).exists()


@pytest.mark.historical_migration
def test_reversing_0035_drops_only_the_derived_table(nights, restore_schema):
    snapshots = _rows_of(LovableSyncSnapshot._meta.db_table)
    runs = _rows_of(LovableSyncRun._meta.db_table)
    decisions = _rows_of(LovableSyncDecision._meta.db_table)

    migrate_to(BEFORE)

    assert not _table_exists()
    assert _rows_of(LovableSyncSnapshot._meta.db_table) == snapshots
    assert _rows_of(LovableSyncRun._meta.db_table) == runs
    assert _rows_of(LovableSyncDecision._meta.db_table) == decisions


@pytest.mark.historical_migration
def test_forwards_again_the_table_is_empty_and_the_next_night_fills_it(nights, restore_schema):
    migrate_to(BEFORE)
    migrate_to(ADDED)
    assert _table_exists()
    assert LovableNightDerivation.objects.count() == 0

    result = lovable_review.persist_night_derivations(now=night_at(2) + dt.timedelta(hours=1))
    assert result.written == 3

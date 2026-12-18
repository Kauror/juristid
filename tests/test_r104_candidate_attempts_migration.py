"""`register_watch/0012`: forward, back, and r103's writes against the new schema (INTB-14).

* **Additive.** Three AddFields; the counter has a database default, the stamps are
  nullable; the release tooling classifies it additive (no consequential operation).
* **Code-only rollback to r103.** After 0012, an INSERT and the updates exactly as r103's
  code issues them (naming only r103's columns) still work; the row reads 0 attempts and
  no retry, so r104 code asks about it as a fresh candidate.
* **Reversal.** 0012 reverses cleanly (the columns go, rows stay) and applies again.

Synthetic rows only; the schema moves inside the test's transaction.
"""

from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from app.core import deployment
from app.register_watch.models import TopicCandidate

pytestmark = pytest.mark.django_db

BEFORE = ("register_watch", "0011_government_agenda_discovery_revisions")
AFTER = ("register_watch", "0012_candidate_ai_attempts")
NEW_COLUMNS = {"ai_attempts", "ai_retry_at", "ai_retry_by_id"}


def _migrate_to(target: tuple[str, str]) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate([target])


@pytest.fixture
def back_at_the_end():
    yield
    _migrate_to(AFTER)


def _columns() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'register_watch_topiccandidate'"
        )
        return {row[0] for row in cursor.fetchall()}


def _r103_insert(title: str) -> uuid.UUID:
    """A candidate as r103's sweep inserts it: none of 0012's columns named."""
    pk = uuid.uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO register_watch_topiccandidate (id, created_at, updated_at, title,"
            " match_key, status, strength, reason, related_matter_id, matter_id, listed_at,"
            " reopened_at, decided_by_id, decided_at)"
            " VALUES (%s, now(), now(), %s, %s, 'NEW', '', '', NULL, NULL, now(), NULL, NULL,"
            " NULL)",
            [pk, title, title.lower()],
        )
    return pk


def test_the_migration_is_additive_only():
    executor = MigrationExecutor(connection)
    migration = executor.loader.get_migration(*AFTER)
    assert {type(op).__name__ for op in migration.operations} == {"AddField"}
    assert deployment.consequential_operations(migration) == {}


def test_r103_writes_still_work_against_the_new_schema():
    assert NEW_COLUMNS <= _columns()
    pk = _r103_insert("Äriseadustiku muutmise seaduse eelnõu")
    with connection.cursor() as cursor:
        # r103's verdict write and its decision write, as its code issues them.
        cursor.execute(
            "UPDATE register_watch_topiccandidate SET strength = 'STRONG', reason = 'x',"
            " updated_at = now() WHERE id = %s",
            [pk],
        )
        cursor.execute(
            "UPDATE register_watch_topiccandidate SET status = 'DISMISSED', decided_at = now()"
            " WHERE id = %s",
            [pk],
        )
    row = TopicCandidate.objects.get(pk=pk)
    assert (row.ai_attempts, row.ai_retry_at, row.ai_retry_by_id) == (0, None, None)
    assert (row.strength, row.status) == ("STRONG", "DISMISSED")


@pytest.mark.historical_migration
def test_the_migration_reverses_keeps_rows_and_applies_again(back_at_the_end):
    pk = _r103_insert("Tulumaksuseaduse muutmise seaduse eelnõu")
    TopicCandidate.objects.filter(pk=pk).update(ai_attempts=3)

    _migrate_to(BEFORE)
    assert not (NEW_COLUMNS & _columns())
    with connection.cursor() as cursor:
        cursor.execute("SELECT title FROM register_watch_topiccandidate WHERE id = %s", [pk])
        assert cursor.fetchone() == ("Tulumaksuseaduse muutmise seaduse eelnõu",)
    other = _r103_insert("Kaubamärgiseaduse muutmise seaduse eelnõu")

    _migrate_to(AFTER)
    assert NEW_COLUMNS <= _columns()
    assert TopicCandidate.objects.get(pk=pk).ai_attempts == 0  # re-added with its default
    assert TopicCandidate.objects.get(pk=other).ai_attempts == 0

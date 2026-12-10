"""Drop `search_by_version`: an exact duplicate of another index (audit A-28, 10.12.2026).

It is (document_version_id), the same as the foreign key's own index
`search_searchdocument_document_version_id_cb5b926f`, which stays and keeps
the refresh's delete-by-version lookup off a scan.

Proved on a freshly migrated PostgreSQL 18 catalogue (`pg_index`): the same
access method, key columns in the same order, operator classes, collations,
sort options, no expression, no predicate, no INCLUDE column, both valid. The
index that stays answers every lookup this one did. Unique constraints are
never touched here.

**Concurrently, and so not atomic.** ``DROP INDEX`` takes an ACCESS EXCLUSIVE
lock on the table; short, but it queues behind any running query and blocks
everything behind it while it waits. ``DROP INDEX CONCURRENTLY`` does not block
reads or writes, and cannot run in a transaction, hence ``atomic = False``.
Inside a transaction (the test suite) it is dropped plainly
(`app.core.index_operations`). Reversible: the reverse builds it again,
concurrently. No row changes.
"""

from django.db import migrations

from app.core.index_operations import RemoveIndexConcurrentlyWhenPossible


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("search", "0014_overview_deadline_and_victory_sources"),
    ]

    operations = [
        RemoveIndexConcurrentlyWhenPossible(model_name="searchdocument", name="search_by_version"),
    ]

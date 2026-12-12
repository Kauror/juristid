"""Drop `documents_fragment_order`: an exact duplicate of another index (audit A-28, 10.12.2026).

It is (derivative_id, ordinal), the same as the UNIQUE constraint
`documents_unique_fragment_ordinal`, whose own index stays and keeps both the
ordering lookups and the uniqueness. Only the non-unique copy goes.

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
        ("documents", "0015_extraction_attempt_budget"),
    ]

    operations = [
        RemoveIndexConcurrentlyWhenPossible(model_name="documenttextfragment", name="documents_fragment_order"),
    ]

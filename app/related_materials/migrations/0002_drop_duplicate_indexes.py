"""Drop `related_relation_by_second`: an exact duplicate of another index (audit A-28, 10.12.2026).

It is (matter_b_id), the same as the foreign key's own index
`related_materials_matterrelation_matter_b_id_0e6e38d3`, which stays.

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
        ("related_materials", "0001_initial"),
    ]

    operations = [
        RemoveIndexConcurrentlyWhenPossible(model_name="matterrelation", name="related_relation_by_second"),
    ]

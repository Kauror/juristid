"""Drop four named indexes: an exact duplicate of another index (audit A-28, 10.12.2026).

Each is the same as the field's own index, which stays (with its `_like`
pattern-ops companion where the column is text):

* `legacy_page_role` = `legacy_import_legacysourcepage_page_role_bc0ea8a9`
* `legacy_source_matter` = `legacy_import_mattersourcereference_matter_id_a27cbd94`
* `opinion_item_sha` = `legacy_import_opinionarchiveitem_sha256_7a8c5c80`
* `opinion_link_matter` = `legacy_import_opinionarchivematterlink_matter_id_65012892`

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
        ("legacy_import", "0035_lovable_night_derivation"),
    ]

    operations = [
        RemoveIndexConcurrentlyWhenPossible(model_name="legacysourcepage", name="legacy_page_role"),
        RemoveIndexConcurrentlyWhenPossible(model_name="mattersourcereference", name="legacy_source_matter"),
        RemoveIndexConcurrentlyWhenPossible(model_name="opinionarchiveitem", name="opinion_item_sha"),
        RemoveIndexConcurrentlyWhenPossible(model_name="opinionarchivematterlink", name="opinion_link_matter"),
    ]

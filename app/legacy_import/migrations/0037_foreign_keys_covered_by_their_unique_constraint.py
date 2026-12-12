"""Two foreign keys stop keeping an index their unique constraint already is (audit A-28).

`excelpilotimport.matter` and `lovablesyncretirement.matter` each have a UNIQUE
constraint on exactly `matter_id` (`legacy_import_pilot_one_per_matter`,
`lovable_sync_retired_once`). PostgreSQL implements that constraint as a unique
index on `matter_id`, so the foreign key's automatic non-unique index on the
same column (`..._matter_id_796159e2`, `..._matter_id_551ed9a1`) was the same
index twice, proved on the catalogue like 0036. `db_index=False` drops only that
copy: the constraint, its index and the foreign key itself are unchanged, and
the column is not altered. The release gate still flags it
(`app.core.deployment`), for the lock below, so the kit records a decision.

**Locks.** Django applies a `db_index` change on a foreign key by dropping and
re-adding the FK constraint around the index (`sqlmigrate` shows it): ACCESS
EXCLUSIVE on each of the two small tables, and SHARE ROW EXCLUSIVE on
`matters_matter` while the re-added constraint is validated, which blocks
writes to Teemad (not reads) for that moment. Both tables hold a few dozen rows
at most (one per pilot Teema, one per retired Lovable Teema), so validation is
a few milliseconds; run it outside the nightly window like any release. Atomic:
a failure leaves both constraints as they were. Reversible: the reverse creates
the index again.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("legacy_import", "0036_drop_duplicate_indexes"),
        ("matters", "0055_entry_revision_occurred_at"),
    ]

    operations = [
        migrations.AlterField(
            model_name="excelpilotimport",
            name="matter",
            field=models.ForeignKey(
                db_index=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="pilot_imports",
                to="matters.matter",
                verbose_name="teema",
            ),
        ),
        migrations.AlterField(
            model_name="lovablesyncretirement",
            name="matter",
            field=models.ForeignKey(
                db_index=False,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="lovable_sync_retirements",
                to="matters.matter",
            ),
        ),
    ]

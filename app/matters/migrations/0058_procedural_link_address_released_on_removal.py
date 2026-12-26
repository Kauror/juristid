"""A removed `Menetluse link` no longer holds its address.

`matters_procedural_link_one_row_per_address` counted removed rows too, so
another link on the same Matter could not be corrected onto an address that had
been taken off it. The rule is now about **live** rows, `removed_at IS NULL`,
as 0038 did for `Ülevaade / uudis` (owner, 2026-12-26; docs/adr/0089).

**A relaxation, and nothing is rewritten.** Every set of rows that satisfied the
old rule satisfies the new one, so building the index cannot fail on existing
data, and no row is read into Python, backfilled or changed.

**One short transaction.** Dropping the constraint takes the table's exclusive
lock until the commit, and the index is built inside it, so the address is never
unguarded. The table holds a few links per Matter: the build is one small scan.

**The release before this one runs against the changed schema.** It goes on
refusing the correction itself, and reads and corrects these rows as before. One
imprecision after a code-only rollback: adding an address that is already live
and was also removed earlier may end in an error page instead of «already
there»; the save is undone whole and no row changes.

**Reversible, and reversing it can fail on data.** Once a link has been
corrected onto a removed address, the old rule meets two rows with one address
on one Matter and refuses; nothing is changed then.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("matters", "0057_matter_aliases"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="matterprocedurallink",
            name="matters_procedural_link_one_row_per_address",
        ),
        migrations.AddConstraint(
            model_name="matterprocedurallink",
            constraint=models.UniqueConstraint(
                condition=models.Q(("removed_at__isnull", True)),
                fields=("matter", "url"),
                name="matters_procedural_link_one_row_per_address",
            ),
        ),
    ]

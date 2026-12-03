from django.db import migrations, models


class Migration(migrations.Migration):
    """`EntryRevision.occurred_at`: the business date a correction replaced (QA-04, R4-01).

    Additive and nullable. Every existing revision reads ``NULL`` — «the date was
    not changed, or was not recorded» — and none is rewritten, which the table's
    append-only trigger (0004) would refuse anyway; adding a column fires no row
    trigger. The release still serving between `migrate` and the swap, and the
    image a code-only rollback returns to, insert revisions without naming the
    column and get ``NULL``. Reversing drops the column and with it only the
    earlier dates of corrections made under this release (the corrected date
    itself stays on `Entry.occurred_at`).
    """

    dependencies = [
        ("matters", "0054_response_answer_kind_and_day"),
    ]

    operations = [
        migrations.AddField(
            model_name="entryrevision",
            name="occurred_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="varasem kuupäev"),
        ),
    ]

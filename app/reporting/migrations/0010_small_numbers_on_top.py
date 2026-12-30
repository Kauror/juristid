"""Single numbers become small tiles in a row on top of the board (docs/adr/0281 §18).

The blocks are named here as they were on the day: the migration does not follow the code.
"""

from django.db import migrations, models

NUMBERS = [
    "MATTERS_TOTAL",
    "ACTIVE_FULL_MATTERS",
    "MATTERS_UNCLASSIFIED_POLICY_AREA",
    "NEW_NATIVE_FULL_MATTERS",
    "SUBMISSIONS_SENT",
    "ENTRY_COUNT",
    "ACTIVE_WITHOUT_NEXT_ACTION",
    "OVERDUE_DO_DEADLINE",
]


def make_small(apps, schema_editor):
    tiles = apps.get_model("reporting", "BoardTile").objects.filter(width=1)
    tiles.filter(kind="OWN").update(width=0)
    tiles.filter(kind="BLOCK", key__in=NUMBERS).update(width=0)


def make_a_third(apps, schema_editor):
    apps.get_model("reporting", "BoardTile").objects.filter(width=0).update(width=1)


class Migration(migrations.Migration):

    dependencies = [
        ("reporting", "0009_the_board_starts_with_ones_own_figures"),
    ]

    operations = [
        migrations.AddField(
            model_name="boardsettings",
            name="row_size",
            field=models.PositiveSmallIntegerField(
                db_default=4, default=4, verbose_name="arve reas"
            ),
        ),
        migrations.RemoveConstraint(model_name="boardtile", name="reporting_boardtile_width"),
        migrations.AddConstraint(
            model_name="boardtile",
            constraint=models.CheckConstraint(
                condition=models.Q(("width__in", [0, 1, 2, 3])), name="reporting_boardtile_width"
            ),
        ),
        migrations.RunPython(make_small, make_a_third),
    ]

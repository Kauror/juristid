"""`RECREATE` and `WITHDRAWN` join the inventory decision's kinds (docs/adr/0213 §17).

The decisions are append-only, so taking one back is a later decision. Choices
only: no column, constraint or row changes.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("legacy_import", "0041_baseline_archive_is_written_once"),
    ]

    operations = [
        migrations.AlterField(
            model_name="lovableinventorydecision",
            name="decision",
            field=models.CharField(
                choices=[
                    ("LINK", "Sama teema kui see eelnõude töölaua teema"),
                    ("NOT_SAME", "Ei ole sama teema"),
                    ("EXCLUDE", "Jäta inventuurist välja"),
                    ("RECREATE", "Loo teema uuesti"),
                    ("WITHDRAWN", "Otsus tagasi võetud"),
                ],
                max_length=16,
            ),
        ),
    ]

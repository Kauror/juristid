"""A run keeps the list of the topics it left out (docs/adr/0213 §18).

One nullable column. An earlier run keeps NULL: it made no list.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("legacy_import", "0041_baseline_archive_is_written_once"),
    ]

    operations = [
        migrations.AddField(
            model_name="lovablesyncrun",
            name="left_out",
            field=models.JSONField(blank=True, null=True),
        ),
    ]

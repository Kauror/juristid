"""The one settings row: nobody may ask, 30 a day, 30 € a month (docs/adr/0260 §2). Additive.

Reversed by nothing: the row goes with the table when 0001 is reversed.
"""

from decimal import Decimal

from django.db import migrations


def create(apps, schema_editor):
    settings_row = apps.get_model("stats_chat", "ChatSettings")
    if not settings_row.objects.exists():
        settings_row.objects.create(
            audience="NOBODY", daily_limit=30, monthly_cap_eur=Decimal("30.00")
        )


class Migration(migrations.Migration):
    dependencies = [("stats_chat", "0001_initial")]

    operations = [migrations.RunPython(create, migrations.RunPython.noop)]

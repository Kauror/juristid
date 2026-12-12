"""One switch per helper, all three off (docs/adr/0255 §1). Additive.

Reversed by nothing: the rows go with the table when 0001 is reversed. Deleting them
here would leave deferred foreign-key checks pending on the table in the same
transaction, and 0001's reverse could not then alter it.
"""

from django.db import migrations

HELPERS = ("VALDKOND", "KODA_SAID", "BILL_CHANGES")


def create(apps, schema_editor):
    switch = apps.get_model("ai_helpers", "HelperSwitch")
    for helper in HELPERS:
        switch.objects.get_or_create(helper=helper, defaults={"enabled": False})


class Migration(migrations.Migration):
    dependencies = [("ai_helpers", "0001_initial")]

    operations = [migrations.RunPython(create, migrations.RunPython.noop)]

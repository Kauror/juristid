"""One switch per helper, all three off (docs/adr/0255 §1). Additive; reversed by deleting them."""

from django.db import migrations

HELPERS = ("VALDKOND", "KODA_SAID", "BILL_CHANGES")


def create(apps, schema_editor):
    switch = apps.get_model("ai_helpers", "HelperSwitch")
    for helper in HELPERS:
        switch.objects.get_or_create(helper=helper, defaults={"enabled": False})


def remove(apps, schema_editor):
    apps.get_model("ai_helpers", "HelperSwitch").objects.filter(helper__in=HELPERS).delete()


class Migration(migrations.Migration):
    dependencies = [("ai_helpers", "0001_initial")]

    operations = [migrations.RunPython(create, remove)]

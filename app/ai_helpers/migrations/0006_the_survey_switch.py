"""The survey helper's switch, off (docs/adr/0255 §3.4). Additive; reversed by deleting it."""

from django.db import migrations


def create(apps, schema_editor):
    apps.get_model("ai_helpers", "HelperSwitch").objects.get_or_create(
        helper="SURVEY_MATCH", defaults={"enabled": False}
    )


def remove(apps, schema_editor):
    apps.get_model("ai_helpers", "HelperSwitch").objects.filter(helper="SURVEY_MATCH").delete()


class Migration(migrations.Migration):
    dependencies = [("ai_helpers", "0005_survey_match")]

    operations = [migrations.RunPython(create, remove)]

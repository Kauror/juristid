"""The survey helper's switch, off (docs/adr/0255 §3.4). Additive; reversed by deleting it.

The reverse then checks the deferred foreign keys at once: 0005's reverse alters the
switch table next, which PostgreSQL refuses while checks are pending on it in the
same transaction (a whole-run migrate in one transaction, as tests do).
"""

from django.db import migrations


def create(apps, schema_editor):
    apps.get_model("ai_helpers", "HelperSwitch").objects.get_or_create(
        helper="SURVEY_MATCH", defaults={"enabled": False}
    )


def remove(apps, schema_editor):
    apps.get_model("ai_helpers", "HelperSwitch").objects.filter(helper="SURVEY_MATCH").delete()
    schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [("ai_helpers", "0005_survey_match")]

    operations = [migrations.RunPython(create, remove)]

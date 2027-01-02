"""The opinion-facts cache also follows the import records (docs/adr/0285).

`matter_facts` leaves out the closed archive Teemad made from OneNote pages, and
those are marked by their import record, so a write to that table must move the
cache's version like a write to any other table it reads (`reporting/0006`).
One statement-level trigger; no column and no row changes.
"""

from django.db import migrations

TABLE = "legacy_import_evidencepilotrecord"


class Migration(migrations.Migration):
    dependencies = [
        ("reporting", "0011_ai_areas_beside_the_title_ones"),
        ("legacy_import", "0043_run_left_out_topics"),
    ]

    operations = [
        migrations.RunSQL(
            sql=(
                f"CREATE TRIGGER {TABLE}_facts_changed "
                f"AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {TABLE} "
                "FOR EACH STATEMENT EXECUTE FUNCTION reporting_facts_changed();"
            ),
            reverse_sql=f"DROP TRIGGER IF EXISTS {TABLE}_facts_changed ON {TABLE};",
        ),
    ]

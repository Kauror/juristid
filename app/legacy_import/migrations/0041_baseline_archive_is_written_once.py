"""An archived baseline is never rewritten, in the database too.

UPDATE is refused on `legacy_import_lovablesyncbaselinearchive`. DELETE stays allowed:
a Teema's permanent deletion removes its archive with it. Deleting a `LovableSyncRun`
that an archive names (``observed_run``, SET NULL) is refused as well; the run ledger
is kept and nothing deletes from it. No row and no column changes; the reverse drops
the trigger.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("legacy_import", "0040_lovable_field_error"),
        ("core", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER legacy_import_lovablesyncbaselinearchive_no_update "
                "BEFORE UPDATE ON legacy_import_lovablesyncbaselinearchive "
                "FOR EACH ROW EXECUTE FUNCTION core_reject_mutation();"
            ),
            reverse_sql=(
                "DROP TRIGGER IF EXISTS legacy_import_lovablesyncbaselinearchive_no_update "
                "ON legacy_import_lovablesyncbaselinearchive;"
            ),
        ),
    ]

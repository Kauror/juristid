"""The settings' change history refuses UPDATE and DELETE in the database too.

Only `stats_chat_chatsettingschange`. The questions (`stats_chat_question`) are not
touched: they are deleted after their retention. No row and no column changes; the
reverse drops the trigger.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("stats_chat", "0002_the_settings_row"),
        ("core", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER stats_chat_chatsettingschange_append_only "
                "BEFORE UPDATE OR DELETE ON stats_chat_chatsettingschange "
                "FOR EACH ROW EXECUTE FUNCTION core_reject_mutation();"
            ),
            reverse_sql=(
                "DROP TRIGGER IF EXISTS stats_chat_chatsettingschange_append_only "
                "ON stats_chat_chatsettingschange;"
            ),
        ),
    ]

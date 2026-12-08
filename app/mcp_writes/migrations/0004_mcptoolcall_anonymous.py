"""The call log marks the calls of the no-sign-in endpoint (docs/adr/0253). One column, no data."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("mcp_writes", "0003_mcptoolcall")]

    operations = [
        migrations.AddField(
            model_name="mcptoolcall",
            name="anonymous",
            field=models.BooleanField(default=False, verbose_name="anonüümne"),
        ),
    ]

"""Remembered Statistika chart views: one row per person and block (docs/adr/0262).

Additive: a new table nothing existing reads, so the release still serving is
unaffected and reversing the migration drops only presentation preferences.
"""

import app.core.ids
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0008_user_view_for_mcp'),
    ]

    operations = [
        migrations.CreateModel(
            name='ChartViewPreference',
            fields=[
                ('id', models.UUIDField(default=app.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('key', models.CharField(max_length=80, verbose_name='ploki tunnus')),
                ('view', models.CharField(max_length=20, verbose_name='vaade')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='chart_view_preferences', to=settings.AUTH_USER_MODEL, verbose_name='kasutaja')),
            ],
            options={
                'verbose_name': 'Statistika ploki vaade',
                'verbose_name_plural': 'Statistika plokkide vaated',
                'constraints': [models.UniqueConstraint(fields=('user', 'key'), name='accounts_chartviewpref_user_key')],
            },
        ),
    ]

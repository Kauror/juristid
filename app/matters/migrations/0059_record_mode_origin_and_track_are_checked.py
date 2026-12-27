"""A Teema holds only a record mode, origin and Menetlusliik the application knows.

The same `__in` rule the newer tables carry (`workflow/0009`), from the list the field
offers. No row and no column changes. A row that already breaks a rule stops this
migration before anything of it is kept: count such rows first, and let a person decide
what each was meant to say. The release still serving writes only the listed values, so
it runs on either schema. The reverse drops the rules.

A new choice later: `makemigrations` replaces the rule
(`tests/test_vocabularies_checked_by_the_database.py` says when that was forgotten).
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("matters", "0058_procedural_link_address_released_on_removal"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='matter',
            constraint=models.CheckConstraint(condition=models.Q(('record_mode__in', ['FULL', 'ARCHIVE'])), name='matters_record_mode_vocabulary'),
        ),
        migrations.AddConstraint(
            model_name='matter',
            constraint=models.CheckConstraint(condition=models.Q(('origin__in', ['NATIVE', 'LEGACY_IMPORT', 'LEGACY_ONENOTE', 'PROMOTED_LEGACY', 'OTHER'])), name='matters_origin_vocabulary'),
        ),
        migrations.AddConstraint(
            model_name='matter',
            constraint=models.CheckConstraint(condition=models.Q(('track__in', ['', 'DOMESTIC', 'EU_INITIATIVE', 'NATIONAL_TRANSPOSITION', 'STRATEGY', 'KODA_INITIATIVE', 'IMPLEMENTATION', 'OTHER'])), name='matters_track_vocabulary'),
        ),
    ]

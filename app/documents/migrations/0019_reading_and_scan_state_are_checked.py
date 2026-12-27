"""A stored version and a checked file hold only a state the application knows.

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
        ("documents", "0018_file_scan"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='documentversion',
            constraint=models.CheckConstraint(condition=models.Q(('extraction_state__in', ['PENDING', 'PROCESSING', 'DONE', 'FAILED', 'NOT_APPLICABLE', 'INTAKE_READ'])), name='documents_extraction_state_vocabulary'),
        ),
        migrations.AddConstraint(
            model_name='filescan',
            constraint=models.CheckConstraint(condition=models.Q(('state__in', ['WAITING', 'CLEAN', 'FOUND', 'UNCHECKED'])), name='documents_filescan_state_vocabulary'),
        ),
    ]

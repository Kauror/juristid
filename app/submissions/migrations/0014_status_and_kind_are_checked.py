"""An opinion holds only a status and a kind the application knows.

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
        ("submissions", "0013_deleted_opinion_label"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='submission',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['DRAFT', 'SENT', 'WITHDRAWN', 'SUPERSEDED', 'IN_ERROR'])), name='submissions_status_vocabulary'),
        ),
        migrations.AddConstraint(
            model_name='submission',
            constraint=models.CheckConstraint(condition=models.Q(('kind__in', ['FORMAL_OPINION', 'SUPPLEMENTARY_OPINION', 'PARLIAMENTARY_SUBMISSION', 'JOINT_LETTER', 'INFORMAL_WRITTEN_RESPONSE', 'KODA_PROPOSAL', 'NO_OBJECTION_RESPONSE', 'OTHER'])), name='submissions_kind_vocabulary'),
        ),
    ]

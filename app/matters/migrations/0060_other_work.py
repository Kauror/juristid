"""A Teema or a «Muud tööd» page: one column and the rule that a page has no number (docs/adr/0290).

Every row there is stays a Teema. The column has a database default, so the release
still serving keeps inserting Teemad without knowing it. The reverse drops both, and
after it a page reads as an unnumbered Teema: delete the pages first.
"""

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("matters", "0059_record_mode_origin_and_track_are_checked"),
        ("organisations", "0002_recompute_organisation_keys"),
        ("taxonomy", "0008_lawyer_reviewed_legal_instruments"),
        ("workflow", "0017_r4_source_step_kind"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="matter",
            name="is_other_work",
            field=models.BooleanField(
                db_default=False, default=False, verbose_name="muu töö"
            ),
        ),
        migrations.AddConstraint(
            model_name="matter",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("is_other_work", False),
                    models.Q(
                        ("native_reference_number__isnull", True),
                        ("native_reference_year__isnull", True),
                        ("reference_number__isnull", True),
                        ("reference_year__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="matters_other_work_unnumbered",
            ),
        ),
    ]

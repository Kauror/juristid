"""The years, rows and files of a «Muud tööd» page (docs/adr/0290)."""

import app.core.ids
import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("documents", "0019_reading_and_scan_state_are_checked"),
        ("matters", "0060_other_work"),
    ]

    operations = [
        migrations.CreateModel(
            name="OtherWorkRow",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=app.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "happened_on",
                    models.DateField(blank=True, null=True, verbose_name="kuupäev"),
                ),
                ("text", models.TextField(blank=True, verbose_name="mida tehti")),
                (
                    "url",
                    models.URLField(blank=True, max_length=1000, verbose_name="link"),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="other_work_rows",
                        to="matters.matter",
                    ),
                ),
            ],
            options={
                "verbose_name": "muu töö rida",
                "verbose_name_plural": "muu töö read",
                "ordering": [
                    models.OrderBy(
                        models.F("happened_on"), descending=True, nulls_last=True
                    ),
                    "-created_at",
                    "-id",
                ],
            },
        ),
        migrations.CreateModel(
            name="OtherWorkFile",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=app.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "document",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="other_work_file",
                        to="documents.document",
                    ),
                ),
                (
                    "row",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="files",
                        to="other_work.otherworkrow",
                    ),
                ),
            ],
            options={
                "verbose_name": "muu töö fail",
                "verbose_name_plural": "muu töö failid",
                "ordering": ["created_at", "id"],
            },
        ),
        migrations.CreateModel(
            name="OtherWorkYear",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=app.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("label", models.CharField(max_length=20, verbose_name="aasta")),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="other_work_years",
                        to="matters.matter",
                    ),
                ),
            ],
            options={
                "verbose_name": "muu töö aasta",
                "verbose_name_plural": "muu töö aastad",
                "ordering": ["-label"],
            },
        ),
        migrations.AddField(
            model_name="otherworkrow",
            name="year",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="rows",
                to="other_work.otherworkyear",
                verbose_name="aasta",
            ),
        ),
        migrations.AddConstraint(
            model_name="otherworkyear",
            constraint=models.UniqueConstraint(
                models.F("matter"),
                django.db.models.functions.text.Lower("label"),
                name="other_work_one_year_per_label",
            ),
        ),
        migrations.AddConstraint(
            model_name="otherworkyear",
            constraint=models.CheckConstraint(
                condition=models.Q(("label", ""), _negated=True),
                name="other_work_year_label_required",
            ),
        ),
    ]

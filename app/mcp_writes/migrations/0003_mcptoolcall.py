"""The MCP call log (docs/adr/0252): one row per tool call, for the operator's usage page.

Additive: one new table, no other table touched. Written by the write gateway (INSERT only,
granted by `manage.py mcp_writer_db_role --apply`) and deleted by `web` after the retention.
"""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("mcp_writes", "0002_trusted_approval_and_budgets"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="McpToolCall",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("tool", models.CharField(max_length=64, verbose_name="tööriist")),
                ("outcome", models.CharField(max_length=32, verbose_name="tulemus")),
                (
                    "result_count",
                    models.IntegerField(blank=True, null=True, verbose_name="tulemuste arv"),
                ),
                ("duration_ms", models.IntegerField(default=0, verbose_name="kestus (ms)")),
                (
                    "arguments",
                    models.JSONField(blank=True, default=dict, verbose_name="argumendid"),
                ),
                ("anonymous", models.BooleanField(default=False, verbose_name="anonüümne")),
                (
                    "correlation_id",
                    models.UUIDField(blank=True, null=True, verbose_name="päringu tunnus"),
                ),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="kasutaja",
                    ),
                ),
            ],
            options={
                "verbose_name": "MCP tööriista kutse",
                "verbose_name_plural": "MCP tööriistade kutsed",
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(fields=["tool", "-created_at"], name="mcp_toolcall_tool_idx")
                ],
            },
        ),
    ]

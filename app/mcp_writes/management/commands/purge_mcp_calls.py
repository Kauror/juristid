"""Delete MCP call-log rows older than the retention (docs/adr/0252): `manage.py purge_mcp_calls`.

Run by `web`'s role, never by the gateway (which deletes nothing). `--dry-run` only counts.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from app.mcp_writes import call_log
from app.mcp_writes.models import McpToolCall


class Command(BaseCommand):
    help = "Delete MCP tool-call log rows older than the retention (90 days)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Count, delete nothing.")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["dry_run"]:
            cutoff = timezone.now() - dt.timedelta(days=call_log.RETENTION_DAYS)
            n = McpToolCall.objects.filter(created_at__lt=cutoff).count()
            self.stdout.write(
                f"Would delete {n} MCP call row(s) older than {call_log.RETENTION_DAYS} days."
            )
            return
        n = call_log.purge_expired()
        self.stdout.write(f"Deleted {n} MCP call row(s) older than {call_log.RETENTION_DAYS} days.")

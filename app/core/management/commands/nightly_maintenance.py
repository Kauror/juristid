"""The nightly cycle's ``maintenance`` step (audit A-05): `manage.py nightly_maintenance`.

Two deletions that each had no schedule of their own:

* **MCP call log** (docs/adr/0252): rows older than `call_log.RETENTION_DAYS` (90). Until now they
  went only when somebody opened Haldus → «MCP päringud», so the retention depended on a page
  visit and a GET deleted data. The page now only reads.
* **Expired sign-in sessions**: Django's `clearsessions`, which removes only sessions whose
  ``expire_date`` has passed. A live session is never touched.

Each part runs on its own: one that fails does not stop the other, and the step is FAILED if
either failed (exit 1), never reported as success. ``--outcome-json`` ends with one machine line
of counts for `app.core.nightly_outcome`; no row content is ever printed. Running it twice
deletes nothing the second time. ``--dry-run`` counts only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

logger = logging.getLogger(__name__)

OUTCOME_PREFIX = "OUTCOME-JSON "
OK = "ok"
FAILED = "failed"


def purge_mcp_calls(*, dry_run: bool = False, now: dt.datetime | None = None) -> int:
    from app.mcp_writes import call_log
    from app.mcp_writes.models import McpToolCall

    if dry_run:
        cutoff = (now or timezone.now()) - dt.timedelta(days=call_log.RETENTION_DAYS)
        return McpToolCall.objects.filter(created_at__lt=cutoff).count()
    return call_log.purge_expired(now=now)


def clear_expired_sessions(*, dry_run: bool = False, now: dt.datetime | None = None) -> int:
    """`clearsessions` for the database backend, counted (Django's own command says nothing)."""
    from django.contrib.sessions.models import Session

    expired = Session.objects.filter(expire_date__lt=now or timezone.now())
    if dry_run:
        return expired.count()
    deleted, _ = expired.delete()
    return int(deleted)


PARTS = (("mcp_calls", purge_mcp_calls), ("sessions", clear_expired_sessions))


def run(*, dry_run: bool = False, now: dt.datetime | None = None) -> dict[str, Any]:
    """Both parts, each on its own; the counts and which part failed (by name, never a message)."""
    counts: dict[str, Any] = {"dry_run": dry_run, "failed": []}
    for name, part in PARTS:
        try:
            counts[f"{name}_deleted"] = part(dry_run=dry_run, now=now)
        except Exception as exc:  # recorded by name and type; the step is FAILED, never silent
            logger.error("nightly maintenance: %s failed: %s", name, type(exc).__name__)
            counts[f"{name}_deleted"] = 0
            counts["failed"].append(name)
    counts["status"] = FAILED if counts["failed"] else OK
    return counts


class Command(BaseCommand):
    help = "Delete MCP call-log rows past their retention and expired sessions (nightly)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Count, delete nothing.")
        parser.add_argument(
            "--outcome-json",
            action="store_true",
            help="end with one OUTCOME-JSON line for the nightly cycle",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        counts = run(dry_run=options["dry_run"])
        verb = "Would delete" if options["dry_run"] else "Deleted"
        self.stdout.write(
            f"{verb} {counts['mcp_calls_deleted']} MCP call row(s) past retention and "
            f"{counts['sessions_deleted']} expired session(s)."
        )
        if counts["failed"]:
            self.stderr.write("FAILED: " + ", ".join(counts["failed"]))
        if options["outcome_json"]:
            self.stdout.write(OUTCOME_PREFIX + json.dumps(counts, sort_keys=True))
        if counts["failed"]:
            raise SystemExit(1)

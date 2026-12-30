"""The nightly cycle's ``maintenance`` step (audit A-05): `manage.py nightly_maintenance`.

Deletions that each had no schedule of their own, and one record:

* **MCP call log** (docs/adr/0252): rows older than `call_log.RETENTION_DAYS` (90). Until now they
  went only when somebody opened Haldus → «MCP päringud», so the retention depended on a page
  visit and a GET deleted data. The page now only reads.
* **Expired sign-in sessions**: Django's `clearsessions`, which removes only sessions whose
  ``expire_date`` has passed. A live session is never touched.
* **Failure list** (docs/adr/0279): rows older than `failures.RETENTION_DAYS` (90).
* **Old connection state** (KO 26.12.2026): an AI client's one-time links and codes, the tokens
  of a connection that has ended, and its counters, 90 days out of use. The grants and the
  access events stay (`app.mcp_writes.retention`).
* **Old sign-in state** (the same decision): one-time links and counters of failed attempts,
  90 days out of use. A lockout still in force stays (`app.accounts.cleanup`).
* **Pictures on comments** (docs/adr/0263 §5): of a comment closed more than 180 days ago. The
  comment and its text stay (`app.feedback` registers this part itself).
* **Used one-time marks of saved forms** (docs/adr/0135): older than 90 days. A mark only stops the
  same drawn form from being saved twice (`app.matters.save_marks`).
* **Lovable comparison** (13.12.2026): one full stored-reading comparison
  (`manage.py lovable_parity --record`) after the night's synchronisation, so Haldus →
  «Lovable'i võrdlus» always has one from the last night. Read-only towards Lovable and the
  Teemad; it adds one report row (``lovable_parity_recorded``). Its findings are shown on
  that Haldus row, not here; this step fails only if the comparison could not be made, and
  says «skipped» when no reading is stored to compare.

* **New koda.ee news** (docs/adr/0283 §10): articles that carry a Teema's own file become
  suggestions on «Ootab otsust» (``koda_news_suggested``). Off unless `KODA_NEWS_CHECK`; its app
  registers it (`app.core.extensions`). Stops by itself after three minutes. Deletes nothing;
  a dry run reads nothing.
* **New koda.ee overviews** (docs/adr/0283 §13): the same for the «Hetkel käsil» pages, by the
  file or by likeness (``koda_overviews_suggested``), under the same switch.

Each part runs on its own: one that fails does not stop the other, and the step is FAILED if
either failed (exit 1), never reported as success. A part that could not read somebody else's
server is named under ``unread`` instead; `app.core.nightly_outcome` counts the nights.
``--outcome-json`` ends with one machine line of counts for `app.core.nightly_outcome`; no row
content is ever printed. Running it twice
deletes nothing the second time. ``--dry-run`` counts only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from app.core import extensions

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


def record_lovable_parity(*, dry_run: bool = False, now: dt.datetime | None = None) -> int | None:
    """One recorded full comparison of the newest stored reading; 0 when dry, None without one."""
    from app.legacy_import.management.commands.lovable_parity import NoReading, snapshot_report

    try:
        snapshot_report(record=not dry_run, now=now)
    except NoReading:
        return None
    return 0 if dry_run else 1


def purge_failures(*, dry_run: bool = False, now: dt.datetime | None = None) -> int:
    from app.core import failures

    return failures.purge_expired(now=now, dry_run=dry_run)


def purge_connections(*, dry_run: bool = False, now: dt.datetime | None = None) -> int:
    from app.mcp_writes import retention

    return retention.purge_connections(now=now, dry_run=dry_run)


def purge_sign_ins(*, dry_run: bool = False, now: dt.datetime | None = None) -> int:
    from app.accounts import cleanup

    return cleanup.purge_expired(now=now, dry_run=dry_run)


def purge_save_marks(*, dry_run: bool = False, now: dt.datetime | None = None) -> int:
    from app.matters import save_marks

    return save_marks.purge_expired(now=now, dry_run=dry_run)


PARTS = (
    ("mcp_calls_deleted", purge_mcp_calls),
    ("sessions_deleted", clear_expired_sessions),
    ("failures_deleted", purge_failures),
    ("connections_deleted", purge_connections),
    ("sign_ins_deleted", purge_sign_ins),
    ("save_marks_deleted", purge_save_marks),
    ("lovable_parity_recorded", record_lovable_parity),
)


def run(*, dry_run: bool = False, now: dt.datetime | None = None) -> dict[str, Any]:
    """Every part, each on its own; the counts and which part failed, had nothing to work on or
    could not read its source (by name, never a message)."""
    counts: dict[str, Any] = {"dry_run": dry_run, "failed": [], "skipped": [], "unread": []}
    for key, part in (*PARTS, *extensions.nightly_parts()):
        name = key.rsplit("_", 1)[0]
        try:
            done = part(dry_run=dry_run, now=now)
            counts[key] = done or 0
            if done is None:
                counts["skipped"].append(name)
        except extensions.OutsideUnavailable:
            logger.warning("nightly maintenance: %s could not read its source", name)
            counts[key] = 0
            counts["unread"].append(name)
        except Exception as exc:  # recorded by name and type; the step is FAILED, never silent
            logger.error("nightly maintenance: %s failed: %s", name, type(exc).__name__)
            counts[key] = 0
            counts["failed"].append(name)
    counts["status"] = FAILED if counts["failed"] else OK
    return counts


class Command(BaseCommand):
    help = (
        "Delete log rows, old connection and sign-in state, pictures of closed comments and "
        "used save marks past their retention, and expired sessions (nightly)."
    )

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
            f"{verb} {counts.get('mcp_calls_deleted', 0)} MCP call row(s) and "
            f"{counts.get('failures_deleted', 0)} failure row(s) past retention and "
            f"{counts.get('sessions_deleted', 0)} expired session(s), "
            f"{counts.get('connections_deleted', 0)} old connection row(s) and "
            f"{counts.get('sign_ins_deleted', 0)} old sign-in row(s), "
            f"{counts.get('pictures_deleted', 0)} picture(s) of closed comments and "
            f"{counts.get('save_marks_deleted', 0)} used save mark(s); recorded "
            f"{counts.get('lovable_parity_recorded', 0)} Lovable comparison(s); suggested "
            f"{counts.get('koda_news_suggested', 0)} koda.ee article(s) and "
            f"{counts.get('koda_overviews_suggested', 0)} overview(s)."
        )
        if counts["skipped"]:
            self.stdout.write("Skipped, nothing to work on: " + ", ".join(counts["skipped"]))
        if counts["unread"]:
            self.stderr.write("UNREAD: " + ", ".join(counts["unread"]))
        if counts["failed"]:
            self.stderr.write("FAILED: " + ", ".join(counts["failed"]))
        if options["outcome_json"]:
            self.stdout.write(OUTCOME_PREFIX + json.dumps(counts, sort_keys=True))
        if counts["failed"]:
            raise SystemExit(1)

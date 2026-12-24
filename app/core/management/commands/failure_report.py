"""The kinds of failure met for the first time after a moment (docs/adr/0279). Reads only.

    python manage.py failure_report --since 2026-12-24T05:00:00+00:00

For `scripts/deploy/juristid-monitor.sh`, which sends one message a day when there are any.
Three lines: ``until=`` (what the next call passes as ``--since``), ``kinds=`` (how many) and
``text=`` (the first few by the names Haldus → Vead shows them under). A line carries a
reason, a page, a button and a count: never a Teema, a person, an address or an error's own
message. Without ``--since``, or with one that cannot be read, the last 24 hours.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from app.core import failures
from app.core.models import FailureReason
from app.haldus.failures_views import page_label, press_label

NAMED = 5


def _since(raw: str, now: dt.datetime) -> dt.datetime:
    try:
        since = parse_datetime(raw.strip())
    except ValueError:
        since = None
    if since is None or timezone.is_naive(since) or since > now:
        return now - dt.timedelta(hours=24)
    return since


def describe(kind: dict[str, Any]) -> str:
    where = f"{page_label(kind['page']) or '-'}, {press_label(kind['route'], kind['method'])}"
    return f"{FailureReason(kind['reason']).label} ({where}) {kind['times']}x"


class Command(BaseCommand):
    help = "Name the kinds of failure first met after --since (for the host's monitor)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--since", default="", help="an ISO time with its zone")

    def handle(self, *args: Any, **options: Any) -> None:
        now = timezone.now()
        found = failures.new_kinds(_since(options["since"], now), now)
        text = "; ".join(describe(kind) for kind in found[:NAMED])
        if len(found) > NAMED:
            text += f"; +{len(found) - NAMED}"
        self.stdout.write(f"until={now.isoformat()}")
        self.stdout.write(f"kinds={len(found)}")
        self.stdout.write(f"text={text}")

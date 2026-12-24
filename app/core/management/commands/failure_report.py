"""What the daily message says about the failures (docs/adr/0279).

    python manage.py failure_report [--mark]

For `scripts/deploy/juristid-monitor.sh`, once a day. Four lines: ``new=`` (how many kinds
were met for the first time) and ``new_text=`` (the first few, by the names Haldus → Vead
shows them under), then ``again=`` and ``again_text=`` for the known kinds that came back
after a week or happened often since the last message (`failures.untold`). A line carries a
reason, a page, a button and a count: never a Teema, a person, an address or an error's own
message.

``--mark`` remembers what was told, so the next call does not say it again. Without it the
command only reads.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from app.core import failures
from app.core.models import FailureReason
from app.haldus.failures_views import page_label, press_label

NAMED = 5


def describe(kinds: list[dict[str, Any]]) -> str:
    named = [
        f"{FailureReason(kind['reason']).label} ({page_label(kind['page']) or '-'}, "
        f"{press_label(kind['route'], kind['method'])}) {kind['times']}x"
        for kind in kinds[:NAMED]
    ]
    if len(kinds) > NAMED:
        named.append(f"+{len(kinds) - NAMED}")
    return "; ".join(named)


class Command(BaseCommand):
    help = "Name the new, returning and frequent kinds of failure (for the host's monitor)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--mark", action="store_true", help="remember what was told")

    def handle(self, *args: Any, **options: Any) -> None:
        # One transaction with the writing: an answer that could not be given is not marked.
        with transaction.atomic():
            new, again = failures.untold(mark=options["mark"])
            self.stdout.write(f"new={len(new)}\nnew_text={describe(new)}")
            self.stdout.write(f"again={len(again)}\nagain_text={describe(again)}")
            self.stdout.flush()

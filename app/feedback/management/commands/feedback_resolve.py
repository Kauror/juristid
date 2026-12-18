"""Close (or reopen) page comments after the fix is live.

    manage.py feedback_resolve TS-0042 TS-0043 --status FIXED --note "r165, PR #995"

Run by the operator or by Claude on the host after a release (docs/adr/0263).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.feedback import services
from app.feedback.models import FeedbackStatus, PageComment


def _number(code: str) -> int:
    text = code.strip().upper().removeprefix("TS-")
    if not text.isdigit():
        raise CommandError(f"Not a comment number: {code}")
    return int(text)


class Command(BaseCommand):
    help = "Set the status of page comments (Tagasiside) by number."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("comments", nargs="+", help="TS-0042 or 42")
        parser.add_argument("--status", choices=FeedbackStatus.values, default=FeedbackStatus.FIXED)
        parser.add_argument("--note", default="")

    def handle(self, *args: Any, **options: Any) -> None:
        for code in options["comments"]:
            comment = PageComment.objects.filter(number=_number(code)).first()
            if comment is None:
                raise CommandError(f"No comment {code}")
            services.set_status(comment, None, options["status"], options["note"])
            self.stdout.write(f"{comment.code} → {comment.status}")

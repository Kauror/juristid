"""Write the page comments to a folder: one JSON file and the screenshots beside it.

    manage.py feedback_export --out /tmp/tagasiside [--status open|closed|all]

For the operator on the host and for Claude, who fixes what the comments say
(docs/adr/0263). Read-only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from app.feedback import services
from app.feedback.models import FeedbackStatus, PageComment


class Command(BaseCommand):
    help = "Write page comments (Tagasiside) to a folder as JSON plus PNG screenshots."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--out", required=True, help="Folder to write into (created).")
        parser.add_argument("--status", choices=("open", "closed", "all"), default="open")

    def handle(self, *args: Any, **options: Any) -> None:
        out = Path(options["out"])
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise CommandError(f"Cannot create {out}: {error}") from error
        queryset = PageComment.objects.select_related("author", "resolved_by", "matter")
        if options["status"] == "open":
            queryset = queryset.filter(status=FeedbackStatus.OPEN)
        elif options["status"] == "closed":
            queryset = queryset.exclude(status=FeedbackStatus.OPEN)
        rows = []
        pictures = 0
        for comment in queryset.order_by("number"):
            row = services.as_dict(comment)
            if comment.screenshot:
                name = f"{comment.code}.png"
                (out / name).write_bytes(bytes(comment.screenshot))
                row["screenshot_file"] = name
                pictures += 1
            rows.append(row)
        (out / "tagasiside.json").write_text(
            json.dumps(
                {"exported_at": timezone.now().isoformat(), "comments": rows},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self.stdout.write(f"{len(rows)} comments, {pictures} screenshots → {out}")

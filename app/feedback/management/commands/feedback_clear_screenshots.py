"""Drop the screenshots of comments closed more than 180 days ago (docs/adr/0263)."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from app.feedback import services


class Command(BaseCommand):
    help = "Clear screenshots of page comments closed more than 180 days ago."

    def handle(self, *args: Any, **options: Any) -> None:
        cleared = services.clear_old_screenshots()
        self.stdout.write(f"{cleared} screenshots cleared")

"""Store what the host monitor read from the update watch (docs/adr/0256).

    curl … | docker exec -i juristid-main-web python manage.py record_update_watch \
        --unraid 7.2.2 --docker 28.5.1

Standard input is the GitHub issue list the monitor fetched (`MONITOR_UPDATE_WATCH_URL`),
possibly empty when GitHub did not answer: that is stored too, as «unreadable». The application
itself fetches nothing. Exit 0 whenever a reading was stored.
"""

from __future__ import annotations

import sys
from typing import Any

from django.core.management.base import BaseCommand

from app.software_updates import reading


class Command(BaseCommand):
    help = "Store the update watch's issue (stdin) and the host's versions for Haldus."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--unraid", default="", help="the host's Unraid version")
        parser.add_argument("--docker", default="", help="the host's Docker Engine version")

    def handle(self, *args: Any, **options: Any) -> None:
        raw = sys.stdin.buffer.read(reading.MAX_BYTES + 1)
        stored = reading.record(raw, {"unraid": options["unraid"], "docker": options["docker"]})
        if stored.readable:
            self.stdout.write(
                f"recorded: watch {stored.watch_date}, {stored.security} security, "
                f"{stored.updates} updates{'; ' + stored.problem if stored.problem else ''}"
            )
        else:
            self.stdout.write(self.style.WARNING(f"recorded as unreadable: {stored.problem}"))

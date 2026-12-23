"""Say whether this database is a test copy, or mark it as one (docs/adr/0271 §7).

manage.py instance_mark                 # prints `test` or `none`
manage.py instance_mark --set-test      # the last step of restoring live data to a test server
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from app.core import instance_mark


class Command(BaseCommand):
    help = "Show or set the mark that says this database is a test copy."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--set-test",
            action="store_true",
            help="Mark it. Refused unless JURISTID_INSTANCE_ROLE=test.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["set_test"]:
            created = instance_mark.mark_test()
            self.stdout.write("marked as a test copy" if created else "already a test copy")
            return
        self.stdout.write("test" if instance_mark.is_marked_test() else "none")

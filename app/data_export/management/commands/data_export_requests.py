"""The server's side of Haldus → Eksport (docs/adr/0268 §10).

    manage.py data_export_requests poll          # delete what is old, then DUE or NOTHING
    manage.py data_export_requests run-next      # make the export somebody waits for
    manage.py data_export_requests interrupted   # the container is gone: nothing runs

Called by `scripts/deploy/juristid-export.sh --requested`, never by hand: `run-next`
cannot see the host's locks from inside a container.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.core.errors import DomainError
from app.data_export import requests
from app.data_export.exporter import GIB, NotEnoughSpace


class Command(BaseCommand):
    help = "Make the export asked for on Haldus → Eksport, and delete old ones."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("action", choices=["poll", "run-next", "interrupted"])
        parser.add_argument("--reserve-gb", type=int, default=20)
        parser.add_argument("--zip-mb", type=int, default=1000)

    def handle(self, *args: Any, **options: Any) -> None:
        if options["action"] == "poll":
            requests.tidy()
            self.stdout.write("DUE" if requests.due() else "NOTHING")
            return
        if options["action"] == "interrupted":
            requests.interrupted()
            return
        if options["reserve_gb"] < 0 or options["zip_mb"] < 1:
            raise CommandError("--reserve-gb is at least 0 and --zip-mb at least 1.")
        try:
            item = requests.run_next(
                reserve_bytes=options["reserve_gb"] * GIB,
                zip_bytes=options["zip_mb"] * 1_000_000,
                say=self.stdout.write,
            )
        except (DomainError, NotEnoughSpace) as error:
            raise CommandError(str(error)) from error
        if item is None:
            self.stdout.write("Nothing was asked for.")
        else:
            self.stdout.write("Complete." if item.complete else "Finished, but something differs.")

"""The server's side of Haldus → Versiooni uuendamine (docs/adr/0275).

    manage.py version_update report < report.json     # what runs and what is offered
    manage.py version_update due [--waiting BUSY]     # NOTHING, or ID SEQUENCE FINGERPRINT
    manage.py version_update start ID                 # refused when it is not waiting any more
    manage.py version_update result ID STATE [--reason CODE] [--at 2027-01-24T14:38:00+02:00]

Exit status 3 is the app's own no; anything else but 0 means it was not reached.

Called by the updater on the host, never by hand. None of it can write a request, or change
who asked for what: a trigger on the table refuses that.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.core.errors import DomainError
from app.version_update import reports, requests
from app.version_update.models import Reason, State

REFUSED = 3
LARGEST = 1_000_000


class Command(BaseCommand):
    help = "What the updater offers, which request is due, and what came of it."

    def add_arguments(self, parser: Any) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        sub.add_parser("report")
        sub.add_parser("due").add_argument(
            "--waiting", choices=[Reason.BUSY, Reason.NO_CONTACT], default=""
        )
        sub.add_parser("start").add_argument("id", type=uuid.UUID)
        result = sub.add_parser("result")
        result.add_argument("id", type=uuid.UUID)
        ends = [s for s in State.values if s not in (State.PENDING, State.STARTED, State.CANCELLED)]
        result.add_argument("state", choices=ends)
        result.add_argument("--reason", choices=Reason.values, default="")
        result.add_argument("--at", type=dt.datetime.fromisoformat)

    def handle(self, *args: Any, **options: Any) -> None:
        action = options["action"]
        try:
            if action == "report":
                reports.receive(json.loads(sys.stdin.read(LARGEST)))
            elif action == "due":
                item = requests.due(waiting=options["waiting"])
                self.stdout.write(
                    f"{item.pk} {item.sequence} {item.fingerprint}" if item else "NOTHING"
                )
            elif action == "start":
                if not requests.start(options["id"]):
                    raise CommandError("It is not waiting any more.", returncode=REFUSED)
            else:
                requests.result(
                    options["id"], options["state"], reason=options["reason"], at=options["at"]
                )
        except (DomainError, ValueError) as error:
            raise CommandError(str(error), returncode=REFUSED) from error

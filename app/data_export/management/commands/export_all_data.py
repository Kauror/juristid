"""Everything Juristid holds, in a folder that works without Juristid.

    manage.py export_all_data --out /eksport --by <administrator's address> --reason "<why>"

Makes `juristid-eksport-<date>-<time>` under `--out`: a page, a JSON file and the
files of every Teema, lists for Excel, every table as JSON Lines, and the check
of all of it against the database (docs/data-export.md, docs/adr/0268).

Restricted content is included. So the command asks who is exporting, refuses
anybody who does not administer accounts, and leaves an audit row before the
first byte and another at the end. The database is only read, apart from those
two rows. On the server it is started by scripts/deploy/juristid-export.sh, which
keeps it away from releases and the night's jobs. Exit 1 when the check found
anything Juristid holds missing.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.accounts.enums import Capability
from app.accounts.models import User
from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.authorization import has_capability
from app.data_export.exporter import GIB, Export, NotEnoughSpace


class Command(BaseCommand):
    help = "Write every Teema, file and table to a folder that can be used without Juristid."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--out", required=True, help="An existing folder to export into.")
        parser.add_argument("--by", required=True, help="The administrator's sign-in address.")
        parser.add_argument("--reason", required=True, help="Why. Kept in the security audit.")
        parser.add_argument(
            "--reserve-gb",
            type=int,
            default=20,
            help="Stop rather than leave less than this free on the disk (default 20).",
        )

        parser.add_argument(
            "--zip-mb",
            type=int,
            default=0,
            help="Hand over ZIP files of about this size instead of the folder (needs twice "
            "the space while it runs).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        reason = options["reason"].strip()
        if not reason:
            raise CommandError("--reason is empty. Nothing was exported.")
        parent = Path(options["out"])
        if not parent.is_dir():
            raise CommandError(f"{parent} is not a folder. Nothing was exported.")
        if options["reserve_gb"] < 0:
            raise CommandError("--reserve-gb cannot be negative. Nothing was exported.")
        if options["zip_mb"] < 0:
            raise CommandError("--zip-mb cannot be negative. Nothing was exported.")
        actor = User.objects.filter(upn__iexact=options["by"].strip(), is_active=True).first()
        if actor is None or not has_capability(actor, Capability.MANAGE_ACCOUNTS.value):
            record_security_event(
                event_type=SecurityEventType.ACCESS_REFUSED,
                actor=actor,
                succeeded=False,
                detail={"export": "all_data"},
            )
            raise CommandError(
                "Only an active account that administers accounts may export everything. "
                "Nothing was exported."
            )

        export = Export(
            parent,
            reserve_bytes=options["reserve_gb"] * GIB,
            say=self.stdout.write,
            zip_bytes=options["zip_mb"] * 1_000_000,
        )
        self._record(actor, reason, state="started")
        # Owner only, folders and files alike: the export is as confidential as
        # its most confidential page.
        previous = os.umask(0o077)
        try:
            report = export.run()
        except NotEnoughSpace as error:
            self._record(actor, reason, state="stopped", succeeded=False)
            self._name_leftovers(export)
            raise CommandError(f"Not enough free space: {error}.") from error
        except FileExistsError as error:
            self._record(actor, reason, state="stopped", succeeded=False)
            raise CommandError(f"{export.final} already exists. Try again in a minute.") from error
        except BaseException:
            self._record(actor, reason, state="stopped", succeeded=False)
            self._name_leftovers(export)
            raise
        finally:
            os.umask(previous)

        self._record(
            actor,
            reason,
            state="finished",
            succeeded=report.complete,
            teemad=len(export.teemad),
            files=export.files.count,
            missing=export.missing.count,
        )
        for item in report.as_rows():
            if item["pohiline"]:
                self.stdout.write(
                    f"{item['mis']}: {item['andmebaasis']} in the database, "
                    f"{item['ekspordis']} in the export"
                )
        self.stdout.write(f"Files that could not be included: {export.missing.count}")
        self.stdout.write(str(export.final))
        if not report.complete:
            for problem in report.problems[:20]:
                self.stderr.write(problem)
            raise CommandError(
                f"{len(report.problems)} difference(s) from the database, listed in kontroll.json."
            )
        self.stdout.write(self.style.SUCCESS("Complete."))

    def _name_leftovers(self, export: Export) -> None:
        for folder in export.leftovers():
            self.stderr.write(f"Unfinished and confidential, delete it: {folder}")

    def _record(self, actor: Any, reason: str, *, succeeded: bool = True, **detail: Any) -> None:
        record_security_event(
            event_type=SecurityEventType.EXPORT_GENERATED,
            actor=actor,
            succeeded=succeeded,
            detail={"export": "all_data", "reason": reason, **detail},
        )

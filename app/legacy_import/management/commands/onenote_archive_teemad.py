"""Closed archive Teemad for OneNote pages no Teema has (docs/adr/0285).

::

    onenote_archive_teemad create --list FILE
    onenote_archive_teemad create --list FILE --apply --journal NEWFILE
        --expect-package-sha256 … --expect-plan-sha256 …
        --backup-set sets/YYYYMMDDTHHMMSSZ --operator-intent onenote-archive-teemad
    onenote_archive_teemad undo --journal FILE --expect-count N [--allow-files]
    onenote_archive_teemad undo --journal FILE --expect-count N [--allow-files] --apply
        --backup-set sets/YYYYMMDDTHHMMSSZ --operator-intent onenote-archive-teemad-undo

Without ``--apply`` both make every change and roll it back. The answer is counts
and digests as JSON; no title is printed. The list::

    {"format": "juristid.onenote-archive-teemad/1", "expected_count": 1,
     "teemad": [{"title": "…", "pages": ["GUID", …], "year": 2019, "date": "2019-05-31"}]}

A finished subject that has no OneNote page names a key instead of ``pages``:
``"source": "folders/12"``, small letters, once in all lists.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from app.core.errors import DomainError
from app.legacy_import import onenote_archive_teemad as archive
from app.legacy_import.lovable_sync import SyncRefused


class Command(BaseCommand):
    help = "Create, or take back, closed archive Teemad for OneNote pages no Teema has."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("mode", choices=["create", "undo"])
        parser.add_argument("--list", default="", help="create: the reviewed list (JSON).")
        parser.add_argument(
            "--journal", default="", help="create --apply: the new journal; undo: that journal."
        )
        parser.add_argument("--apply", action="store_true", help="Write; else rehearse.")
        parser.add_argument("--expect-package-sha256", default="")
        parser.add_argument("--expect-plan-sha256", default="")
        parser.add_argument("--expect-count", type=int, default=0, help="undo: how many Teemad.")
        parser.add_argument(
            "--allow-files", action="store_true", help="undo: delete the pages' files too."
        )
        parser.add_argument("--backup-set", default="")
        parser.add_argument("--operator-intent", default="")

    def handle(self, *args: Any, **options: Any) -> None:
        needed = "list" if options["mode"] == "create" else "journal"
        if not options[needed]:
            raise CommandError(f"{options['mode']} needs --{needed} FILE.")
        gates = {
            "apply": options["apply"],
            "operator_intent": options["operator_intent"],
            "backup_set": options["backup_set"],
        }
        try:
            if options["mode"] == "create":
                done = archive.create(
                    archive.load_list(options["list"]),
                    expect_package_sha256=options["expect_package_sha256"],
                    expect_plan_sha256=options["expect_plan_sha256"],
                    journal=options["journal"],
                    **gates,
                )
            else:
                done = archive.undo(
                    archive.load_journal(options["journal"]),
                    allow_files=options["allow_files"],
                    expect_count=options["expect_count"],
                    **gates,
                )
        except (archive.ArchiveTeemadError, SyncRefused) as error:
            raise CommandError(f"{error.code}: {error}") from error
        except DomainError as error:
            raise CommandError(f"REFUSED: {error}") from error
        self.stdout.write(json.dumps(asdict(done), indent=2, sort_keys=True))

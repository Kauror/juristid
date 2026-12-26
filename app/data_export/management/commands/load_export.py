"""Load an export into an empty Juristid.

    manage.py load_export --from <the unpacked «juristid» folder>

For a new installation, or to prove that an export holds everything
(docs/data-export.md). The database must be migrated and hold no Teema, no file
and no account, so it cannot be aimed at a register in use. Accounts come back
as names, switched off and without a password. Exit 1 when anything differs from the export.
A file the export itself lacks, or that has no place in the store, is named.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.data_export.load import CannotLoad, Load


class Command(BaseCommand):
    help = "Load an export into an empty database and compare the two."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--from", required=True, dest="source", help="The unpacked folder.")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            result = Load(Path(options["source"]), say=self.stdout.write).run()
        except CannotLoad as error:
            raise CommandError(f"Nothing was loaded: {error}.") from error
        self.stdout.write(
            f"{result.tables} tables, {result.rows} rows and {result.files} files loaded"
        )
        if result.problems:
            for problem in result.problems[:20]:
                self.stderr.write(problem)
            raise CommandError(f"{len(result.problems)} difference(s) from the export.")
        self.stdout.write(self.style.SUCCESS("Everything is as in the export."))
        if result.absent:
            self.stdout.write(
                f"{len(result.absent)} file(s) the export lists are not in this Juristid:"
            )
            for line in result.absent:
                self.stdout.write(f"  {line}")
        self.stdout.write(
            "Next: `rebuild_search_index`, `rebuild_document_derivatives`, "
            "and an administrator account (docs/data-export.md)."
        )

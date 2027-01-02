"""Fill a «Muud tööd» page from a folder and a list, or take a batch back.

    manage.py other_work_import FOLDER --list LIST.csv --title "…" --batch NAME --report OUT.csv
    manage.py other_work_import --undo --batch NAME --report OUT.csv

Both only look, until `--apply`. The list's columns are in `app/other_work/importing.py`.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from app.accounts.models import User
from app.core.errors import DomainError
from app.other_work import importing


class Command(BaseCommand):
    help = "Import rows and files onto a «Muud tööd» page (docs/adr/0290). Dry run without --apply."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("folder", nargs="?", type=Path)
        parser.add_argument("--list", dest="listing", type=Path)
        parser.add_argument("--title", default="")
        parser.add_argument("--owner", default="", help="The Vastutaja's e-mail, for a new page.")
        parser.add_argument("--batch", required=True)
        parser.add_argument("--report", type=Path)
        parser.add_argument("--undo", action="store_true")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            self._undo(options) if options["undo"] else self._import(options)
        except DomainError as error:
            raise CommandError(str(error)) from error
        if not options["apply"]:
            self.stdout.write("Dry run: nothing was written.")

    def _import(self, options: dict[str, Any]) -> None:
        folder, listing = options["folder"], options["listing"]
        if folder is None or not folder.is_dir() or listing is None or not listing.is_file():
            raise CommandError("Name the folder and --list, a CSV.")
        owner = None
        if options["owner"]:
            owner = User.objects.filter(email__iexact=options["owner"], is_active=True).first()
            if owner is None:
                raise CommandError("No active person has that e-mail.")
        plan = importing.plan_import(
            folder=folder, listing=listing, title=options["title"], batch=options["batch"]
        )
        self._report(
            options["report"],
            (
                "rida",
                "aasta",
                "kuupäev",
                "tegevus",
                "fail",
                "suurus",
                "sha256",
                "tulemus",
                "märkus",
            ),
            (
                (x.number, x.year, x.day, x.text, x.file, x.size, x.sha256, x.outcome, x.note)
                for x in plan.lines
            ),
        )
        files = sum(len(row.files) for row in plan.rows)
        self.stdout.write(
            f"Page: {'the one there is' if plan.work else 'a new one'}. "
            f"New years: {', '.join(plan.new_years) or 'none'}. "
            f"Rows: {len(plan.rows)}. Files: {files}. Wrong lines: {len(plan.refused)}. "
            f"Files in the folder that no line names: {len(plan.unlisted)}."
        )
        for line in plan.refused:
            self.stdout.write(f"  line {line.number}: {line.note}")
        for name in plan.unlisted:
            self.stdout.write(f"  not in the list: {name}")
        if options["apply"]:
            work = importing.apply_import(plan, folder=folder, owner=owner)
            self.stdout.write(f"Written: {work.pk}")

    def _undo(self, options: dict[str, Any]) -> None:
        batch = options["batch"]
        lines = importing.undo_import(batch) if options["apply"] else importing.plan_undo(batch)
        self._report(
            options["report"],
            ("aasta", "kuupäev", "tegevus", "failid", "tulemus", "märkus"),
            (
                (
                    x.row.year.label if x.row.year else "",
                    x.row.happened_on,
                    x.row.text,
                    " | ".join(x.files),
                    x.outcome,
                    x.note,
                )
                for x in lines
            ),
        )
        going = [x for x in lines if x.outcome == importing.REMOVED]
        self.stdout.write(
            f"Rows off the page: {len(going)}, with {sum(len(x.files) for x in going)} files. "
            f"Kept: {len(lines) - len(going)}."
        )

    def _report(self, path: Path | None, heading: tuple[str, ...], rows: Any) -> None:
        if path is None:
            return
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(heading)
            writer.writerows(rows)

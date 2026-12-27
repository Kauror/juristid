"""Mark proposals a person must answer one by one (docs/adr/0283 §4).

The file is ``{proposal id: second reading's verdict}``, the verdict YES, PARTLY, NO or ""
when the second reading could not tell. A proposal already answered is left alone.
"""

from __future__ import annotations

import json
from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.ai_helpers import ledger
from app.core.request_params import uuid_or_none


class Command(BaseCommand):
    help = "Märgib ettepanekud, millele tuleb vastata eraldi (docs/adr/0283)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("file", type=Path)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        listed = json.loads(options["file"].read_text("utf-8"))
        if not isinstance(listed, dict) or not all(
            uuid_or_none(key) and isinstance(verdict, str) for key, verdict in listed.items()
        ):
            raise CommandError("Fail peab olema {ettepaneku id: teise lugemise vastus}.")
        with transaction.atomic():
            done = ledger.flag(listed)
            if options["dry_run"]:
                transaction.set_rollback(True)
        self.stdout.write(f"failis={len(listed)} märgitud={done} proov={options['dry_run']}")

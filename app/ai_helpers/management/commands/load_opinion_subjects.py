"""Load the subject words prepared for older opinions (docs/adr/0255, amendment 27.12.2026).

The file is ``{"model": "...", "opinions": [{"id", "subjects": [{"subject", "passage"}]}]}``.
Every passage is looked for again in the opinion's present text. An opinion that has its words
already is left alone, as is one that may not be read («Piiratud», withdrawn, no file). The
whole file's form is checked first; one bad row loads nothing. Prints numbers only.
"""

from __future__ import annotations

import json
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.ai_helpers import koda_said, subjects
from app.core.request_params import uuid_or_none

#: Written in one transaction: each opinion's search row is written again, and a colleague
#: saving that opinion waits no longer than this many take. A stopped run is run again.
AT_ONCE = 50


def _rows(listed: Any) -> dict[Any, list[Any]]:
    if not isinstance(listed, list):
        raise CommandError("«opinions» peab olema loend.")
    found: dict[Any, list[Any]] = {}
    for number, row in enumerate(listed, 1):
        pk = uuid_or_none(str(row.get("id"))) if isinstance(row, dict) else None
        if pk is None or not isinstance(row.get("subjects"), list):
            raise CommandError(f"Rida {number}: vaja on väljad «id» ja «subjects».")
        if pk in found:
            raise CommandError(f"Rida {number}: sama arvamus on failis kaks korda.")
        found[pk] = row["subjects"]
    return found


class Command(BaseCommand):
    help = "Laeb varasemate arvamuste teemasõnad (docs/adr/0255)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("file", type=Path)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        listed = json.loads(options["file"].read_text("utf-8"))
        model = str(listed.get("model") or "").strip() if isinstance(listed, dict) else ""
        if not model or len(model) > 80:
            raise CommandError("Failis peab olema «model» ja «opinions».")
        wanted = _rows(listed.get("opinions"))
        count: Counter[str] = Counter()
        for start in range(0, len(wanted), AT_ONCE):
            some = list(wanted)[start : start + AT_ONCE]
            with transaction.atomic():
                for submission in subjects.readable(some):
                    count["loetavad"] += 1
                    text = koda_said.scrub(koda_said.opinion_text(submission))
                    kept = subjects.checked(wanted[submission.pk], text)
                    count["valja_jaetud_sonad"] += len(wanted[submission.pk]) - len(kept)
                    if subjects.store(submission, kept, model=model):
                        count["lisatud"] += 1
                        count["sonu"] += len(kept)
                if options["dry_run"]:
                    transaction.set_rollback(True)
        self.stdout.write(
            f"failis={len(wanted)} loetavad={count['loetavad']} lisatud={count['lisatud']} "
            f"sonu={count['sonu']} valja_jaetud_sonad={count['valja_jaetud_sonad']} "
            f"proov={options['dry_run']}"
        )

"""Give the stored subject words their other forms (docs/adr/0255, amendment 27.12.2026).

The file is ``{"forms": {"miinimumpalk": ["miinimumpalga"]}}``: a list of words, no opinion in
it. A subject that has forms already is left alone, and a form that is not the same words in
another case is left out. ``--remove`` takes all forms out again. Prints numbers only.
"""

from __future__ import annotations

import json
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.ai_helpers import subjects
from app.submissions.models import OpinionSubjects

#: As in `load_opinion_subjects`: a colleague saving an opinion waits for this many at most.
AT_ONCE = 50


def _listed(path: Path) -> dict[str, list[str]]:
    listed = json.loads(path.read_text("utf-8"))
    forms = listed.get("forms") if isinstance(listed, dict) else None
    if not isinstance(forms, dict) or not all(
        isinstance(some, list) and all(isinstance(form, str) for form in some)
        for some in forms.values()
    ):
        raise CommandError("Failis peab olema «forms»: sõna ja selle vormide loend.")
    return {subject.casefold(): some for subject, some in forms.items()}


class Command(BaseCommand):
    help = "Lisab salvestatud teemasõnadele teised vormid (docs/adr/0255)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("file", type=Path, nargs="?")
        parser.add_argument("--remove", action="store_true")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        if (options["file"] is None) != options["remove"]:
            raise CommandError("Anna fail või --remove.")
        listed = {} if options["remove"] else _listed(options["file"])
        count: Counter[str] = Counter()
        pks = list(OpinionSubjects.objects.order_by("pk").values_list("pk", flat=True))
        for start in range(0, len(pks), AT_ONCE):
            with transaction.atomic():
                some = OpinionSubjects.objects.select_for_update().filter(
                    pk__in=pks[start : start + AT_ONCE]
                )
                for held in some:
                    self._one(held, listed, options["remove"], count)
                if options["dry_run"]:
                    transaction.set_rollback(True)
        self.stdout.write(
            f"arvamusi={len(pks)} muudetud={count['muudetud']} sonu={count['sonu']} "
            f"vormidega={count['vormidega']} vorme={count['vorme']} "
            f"valja_jaetud_vormid={count['valja']} proov={options['dry_run']}"
        )

    def _one(
        self, held: OpinionSubjects, listed: dict[str, list[str]], remove: bool, count: Counter[str]
    ) -> None:
        rows = []
        for row in held.passages:
            count["sonu"] += 1
            if remove:
                row = {name: value for name, value in row.items() if name != "forms"}
            elif not row.get("forms"):
                said = listed.get(row["subject"].casefold(), [])
                forms = subjects.forms_of(row["subject"], said)
                count["valja"] += len(said) - len(forms)
                if forms:
                    row = {**row, "forms": forms}
            count["vormidega"] += bool(row.get("forms"))
            count["vorme"] += len(row.get("forms", []))
            rows.append(row)
        if rows != held.passages:
            count["muudetud"] += 1
            held.passages = rows
            held.words = subjects.words_of(rows)
            held.save(update_fields=["passages", "words", "updated_at"])

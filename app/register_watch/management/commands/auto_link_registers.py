"""Show, or write, the `Menetluse link`s an exact tähis match gives (ADR 0244).

    manage.py auto_link_registers [--teema 2026_190 ...] [--apply]

A dry run unless ``--apply`` is given: it lists what would be added, from what
the nightly watch has already stored. It opens no register and calls no model.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.matters.models import Matter
from app.register_watch import auto_links, watch


class Command(BaseCommand):
    help = "Näitab (või lisab) täpse tähise vastega menetluse lingid."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--teema", action="append", default=[], help="YYYY_N; may repeat")
        parser.add_argument("--apply", action="store_true", help="write them; default is a dry run")

    def handle(self, *args: Any, **options: Any) -> None:
        matters: Iterable[Matter] = watch.watched_matters()
        if options["teema"]:
            refs = []
            for ref in options["teema"]:
                year, _, number = ref.partition("_")
                if not (year.isdigit() and number.isdigit()):
                    raise CommandError(f"not a Teema reference: {ref}")
                refs.append((int(year), int(number)))
            chosen = [m for m in matters if (m.reference_year, m.reference_number) in refs]
            if len(chosen) != len(refs):
                raise CommandError("not every Teema is open and searchable")
            matters = chosen
        found = auto_links.proposals(matters)
        for one in found:
            self.stdout.write(str(one))
        if not options["apply"]:
            self.stdout.write(f"Kuivjooks: {len(found)} linki lisataks, midagi ei kirjutatud.")
            return
        self.stdout.write(f"Lisatud {auto_links.apply(found)} linki.")

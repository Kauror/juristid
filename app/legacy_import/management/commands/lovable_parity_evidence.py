"""Read-only evidence for the parity decisions of 30.11.2026 (J-15, ADR 0238 «r104»).

    manage.py lovable_parity_evidence            # run every query, print the rows
    manage.py lovable_parity_evidence --only no_one
    manage.py lovable_parity_evidence --sql      # print the psql script instead (read-only)

Who each Lovable owner name is by the independent rules (a pinned alias and its stated
evidence, the accounts), beside the synchronisation's own pairing shown as **not** evidence; and
how many Teemad name «Vastutaja puudub» as their owner. Reads the database only, inside a
read-only transaction: never Lovable, never a write. The rows name people and Teemad: they are
for the technical administrator's terminal, not for a report or a ticket.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand
from django.db import connection, transaction

from app.legacy_import.parity import evidence


class Command(BaseCommand):
    help = "Read-only J-15 parity evidence: owner names and «Vastutaja puudub» prevalence."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--only", choices=sorted(evidence.QUERIES), action="append")
        parser.add_argument(
            "--sql", action="store_true", help="Print the psql script instead of running it."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["sql"]:
            self.stdout.write(evidence.script(), ending="")
            return
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
            for name in options["only"] or list(evidence.QUERIES):
                rows = evidence.run(name)
                self.stdout.write(f"== {name}: {len(rows)} row(s)")
                for row in rows:
                    self.stdout.write("  " + " | ".join(f"{k}={v}" for k, v in row.items()))
            transaction.set_rollback(True)

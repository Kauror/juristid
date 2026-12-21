"""Apply the corrections of the 20.12.2026 data audit (owner decision 21.12).

    python manage.py audit_corrections --list FILE --actor EMAIL --dry-run
    python manage.py audit_corrections --list FILE --actor EMAIL

The list is a JSON file on the host, never in the repository: see
`app.legacy_import.audit_corrections`. ``--dry-run`` runs the real services and
rolls back. Without it, one refused row writes nothing.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Q

from app.core.errors import DomainError


class Command(BaseCommand):
    help = "Andmeauditi 20.12 parandused: ekslikud arvamused, kuupäevad, saajad."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--list", required=True)
        parser.add_argument("--actor", required=True)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        from django.contrib.auth import get_user_model

        from app.legacy_import.audit_corrections import apply, load_list

        if not options["dry_run"] and not settings.REAL_DATA_ALLOWED:
            raise CommandError("REAL_DATA_ALLOWED is off in this environment.")
        given = options["actor"].strip()
        actor = (
            get_user_model().objects.filter(Q(upn__iexact=given) | Q(email__iexact=given)).first()
        )
        if actor is None:
            raise CommandError(f"Kasutajat {given} ei ole.")
        try:
            data = load_list(options["list"])
            report = apply(data, actor=actor, write=not options["dry_run"])
        except DomainError as error:
            raise CommandError(str(error)) from error
        prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
        self.stdout.write(prefix + report.as_text())
        if report.refused and not options["dry_run"]:
            raise CommandError("Midagi ei salvestatud: mõni rida keelduti.")

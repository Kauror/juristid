"""Dry-run (default) or remove reviewed duplicate copies of files (KO 10.12.2026).

    python manage.py remove_duplicate_copies --ids FILE                 # check + digest
    python manage.py remove_duplicate_copies --ids FILE --apply --actor UPN --expect-sha256 DIGEST

FILE holds one Document id per line: loose `LEGACY_MATERIAL` copies whose bytes
another live document on the same Teema holds (the files review of 10.12).
Each removal is `remove_duplicate_copy` — soft, nothing destroyed. The dry run
runs every check and rolls back; `--apply` needs the dry run's digest of the
sorted ids, and one refusal writes nothing.
"""

from __future__ import annotations

import hashlib
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from app.core.errors import DomainError
from app.documents.management.commands.remove_signature_images import _requested_by
from app.documents.models import Document
from app.documents.services import remove_duplicate_copy


class Command(BaseCommand):
    help = "Dry-run (default) or remove reviewed duplicate copies of files."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--ids", required=True, help="File: one Document id per line.")
        parser.add_argument("--apply", action="store_true", help="Write; without it, a dry run.")
        parser.add_argument("--actor", default="", help="With --apply: the user (UPN) recorded.")
        parser.add_argument("--expect-sha256", default="", help="With --apply: the digest.")

    def handle(self, *args: Any, **options: Any) -> None:
        with open(options["ids"], encoding="utf-8-sig") as handle:
            ids = [line.strip() for line in handle if line.strip() and not line.startswith("#")]
        if len(ids) != len(set(ids)):
            raise CommandError("Nimekirjas on sama fail mitu korda.")
        digest = hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()
        self.stdout.write(f"nimekirjas                   {len(ids)}")
        self.stdout.write(f"nimekirja sha256             {digest}")
        if options["apply"] and options["expect_sha256"] != digest:
            raise CommandError("--expect-sha256 ei vasta nimekirjale; vaata proovijooks üle.")
        actor = _requested_by(options["actor"]) if options["apply"] else None
        refused: list[str] = []
        removed = 0
        teemad: set[Any] = set()
        with transaction.atomic():
            sid = transaction.savepoint()
            for pk in ids:
                document = Document.objects.filter(pk=pk).first()
                if document is None:
                    refused.append(f"{pk}: faili ei ole")
                    continue
                if document.is_removed:
                    refused.append(f"{pk}: juba eemaldatud")
                    continue
                try:
                    with transaction.atomic():
                        remove_duplicate_copy(document=document, actor=actor)
                except DomainError as error:
                    refused.append(f"{pk}: {error}")
                    continue
                removed += 1
                teemad.add(document.matter_id)
            if options["apply"] and not refused:
                transaction.savepoint_commit(sid)
            else:
                transaction.savepoint_rollback(sid)
        self.stdout.write(f"eemaldatavad                 {removed}")
        self.stdout.write(f"teemasid                     {len(teemad)}")
        self.stdout.write(f"keeldutud                    {len(refused)}")
        for line in refused:
            self.stdout.write(f"  {line}")
        if not options["apply"]:
            self.stdout.write("PROOVIJOOKS, midagi ei muudetud")
        elif refused:
            raise CommandError("Midagi ei eemaldatud: nimekirjas on keeldutud faile.")
        else:
            self.stdout.write("eemaldatud")
